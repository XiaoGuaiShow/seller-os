"""随版本发布的技能。只允许手动更新与上一版原件一致的副本。"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from threading import Lock

from app.core import skill_paths
from app.core.errors import ServiceError
from app.services import skill_repo, snapshot, studio_audit

_BASELINE = json.loads(Path(__file__).with_name("skill_bundle_baseline.json").read_text("utf-8"))
_lock = Lock()


def _hash(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "-"


def _version(data: bytes | None) -> str:
    match = re.search(rb"(?m)^version:\s*([^\r\n]+)", data or b"")
    return match[1].decode("utf-8", "replace").strip(" '\"") if match else "未标版本"


def _regular_tree(root: Path, name: str) -> Path:
    path = root / name
    if path.resolve() != path or not path.is_dir():
        raise ServiceError(409, "技能目录缺失或为链接，已跳过")
    if any(f.is_symlink() or not (f.is_dir() or f.is_file()) for f in path.rglob("*")):
        raise ServiceError(409, "包含链接或特殊文件，请手动核对")
    return path


def _compare(name: str):
    if name not in _BASELINE:
        raise ServiceError(404, "未找到内置技能")
    original = _BASELINE[name]
    dest = _regular_tree(skill_repo._resolved_skills_root(), name)
    src = _regular_tree(skill_paths.BUNDLED_SKILLS, name)
    changes, hashes, conflicts = [], [], []
    for rel, previous in original.items():
        old, new = dest / rel, src / rel
        if not new.is_file() or (old.exists() and not old.is_file()):
            raise ServiceError(409, "技能文件结构发生变化，请手动核对")
        before = old.read_bytes() if old.exists() else None
        after = new.read_bytes()
        if rel == "SKILL.md":
            current, bundled = _version(before), _version(after)
        local, target = _hash(before), _hash(after)
        hashes.append((rel, local, target))
        if local == target:
            continue
        if local != previous:
            conflicts.append(rel)
        diff = "二进制文件或大文件，仅显示路径"
        if len(before or b"") + len(after) < 512_000 and b"\0" not in ((before or b"") + after):
            lines = difflib.unified_diff((before or b"").decode("utf-8", "replace").splitlines(),
                                         after.decode("utf-8", "replace").splitlines(),
                                         fromfile="当前/" + rel, tofile="内置/" + rel, lineterm="")
            diff = "\n".join(lines)
        changes.append({"path": rel, "diff": diff})
    digest = _hash(json.dumps([name, hashes]).encode())
    return {"name": name, "current": current, "bundled": bundled, "digest": digest,
            "changes": changes, "conflicts": conflicts, "blocked": ""}


def previews() -> list[dict]:
    results = []
    for name in _BASELINE:
        try:
            results.append(_compare(name))
        except (ServiceError, OSError, RuntimeError):
            results.append({"name": name, "blocked": "目录缺失、含链接或不可读取，已保留现状",
                            "changes": [], "conflicts": []})
    return results


def upgrade(name: str, digest: str, user: str) -> dict:
    with _lock:
        info = _compare(name)
        if info["digest"] != digest or info["conflicts"] or not info["changes"]:
            raise ServiceError(409, "预览已过期、有本地编辑或已是当前版本，请刷新")
        dest = skill_repo._safe_skill_dir(name)
        src = skill_paths.BUNDLED_SKILLS / name
        backup = snapshot.create_snapshot(name, label="更新内置技能前 " + info["current"])
        # 同卷暂存。只替换已比对的文件，用户自行增加的文件原样保留。
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".upgrade-") as directory:
            staging = Path(directory)
            files = [c["path"] for c in info["changes"]]
            for rel in files:
                (staging / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, staging / rel)
            if _compare(name)["digest"] != digest:
                raise ServiceError(409, "预览后内容有变化，已停止更新")
            done = []
            try:
                for rel in files:
                    old = dest / rel
                    if old.is_symlink() or _hash(old.read_bytes()) != _BASELINE[name][rel]:
                        raise ServiceError(409, "检测到并发编辑，请重新预览")
                    saved = staging / ".previous" / rel
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(old, saved)
                    (staging / rel).replace(old)
                    done.append(rel)
            except Exception:
                for rel in reversed(done):
                    (staging / ".previous" / rel).replace(dest / rel)
                raise
        studio_audit.record("bundle.update", actor=user, skill_name=name,
                            details={"snapshot_id": backup.id, "digest": digest, "files": files})
        return {"snapshot_id": backup.id}
