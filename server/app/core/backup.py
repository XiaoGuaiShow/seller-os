"""备份 / 校验 / 恢复。

**为什么现在必须做**：这个产品是自托管的，用户的数据全在他自己那台机器上，而
仓库里此前**一处备份逻辑都没有**——磁盘坏了或者换电脑，数据就没了。凭据静态加密
上线之后紧迫性又高了一档：``data/.master.key`` 成了单点，用户换机器时只拷
``data/`` 却漏掉这个**隐藏文件**，所有密钥就再也解不开。

四个设计取舍
------------
1. **用 SQLite 官方在线备份 API**（``conn.backup()``）而不是复制文件。WAL 模式下
   直接 cp 出来的 .sqlite3 可能缺最近的事务（数据在 -wal 里），而在线备份产出的
   是一致快照，且不用停服。备份包里也因此不需要 ``-wal`` / ``-shm``。
2. **分层**。data 目录实测 429MB，其中 terminal_history 一个就 45MB，还有大量
   生成的图片。默认只收"丢了就再也拿不回来"的那部分（各数据库 + 配置 + 技能）；
   体量大又可再生的（图片、日志）要显式 ``include_media`` 才带上。
3. **密钥要么带、要么不带，但绝不明文带**。给了备份口令就把主密钥用
   PBKDF2-HMAC-SHA256 派生的密钥加密后放进包里（能完整恢复）；没给口令就不放
   主密钥，manifest 里明确标注，恢复时告诉用户"密钥要重填"。
   另外：老装机 hub_settings 里可能还是**明文**凭据，进包前统一加密一遍，
   这样没有主密钥的包里就不存在任何可用的凭据。
4. **恢复只用新目录**。先校验，再在同一文件系统内完整展开，最后一次切换目录。
   已有数据和写入日志都保留在原处。默认只做预演。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

logger = logging.getLogger("seller_os.core.backup")

MANIFEST = "manifest.json"
FORMAT_VERSION = 1

# 备份里不收的东西：-wal/-shm 由在线备份消化掉；日志、缓存、临时文件丢了无所谓。
_DATABASES = (".sqlite3", ".sqlite", ".db")
_SIDECARS = tuple(ext + suffix for ext in _DATABASES for suffix in ("-wal", "-shm", "-journal"))
_SKIP_SUFFIXES = _SIDECARS + (".log", ".tmp")
_SEALED_KEY = "secrets/master.key.enc"
# 体量大且可再生 —— 只有 include_media 才带。
_MEDIA_DIRS = {"imagegen-jobs", "image_workspace", "listing_images",
               "listing_copy_images", "logs"}
# **任何情况下都不收**，include_media 也不行。备份包默认就落在 data/backups，
# 把它算进 media 的后果是：开了 include_media 之后，每个新备份都会把此前所有
# 备份装进去（体积指数级滚雪球），还会把**正在写的那个包自己**的半成品读进去
# —— 压缩流已经开着，文件就在磁盘上长。
_NEVER_BACKED_UP_DIRS = {"backups"}

_PBKDF2_ROUNDS = 240_000


# ── 口令派生 ────────────────────────────────────────────────────────────

def _derive(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, _PBKDF2_ROUNDS, 32)


def _seal(passphrase: str, plaintext: bytes) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, nonce = os.urandom(16), os.urandom(12)
    blob = AESGCM(_derive(passphrase, salt)).encrypt(nonce, plaintext, None)
    return base64.urlsafe_b64encode(salt + nonce + blob).decode("ascii")


def _unseal(passphrase: str, payload: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = base64.urlsafe_b64decode(payload)
    salt, nonce, blob = raw[:16], raw[16:28], raw[28:]
    return AESGCM(_derive(passphrase, salt)).decrypt(nonce, blob, None)


# ── 备份 ────────────────────────────────────────────────────────────────

def _snapshot_db(src: Path, dest: Path) -> None:
    """在线备份：WAL 下直接 cp 会丢掉还在 -wal 里的事务。"""
    uri = src.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=15.0)) as source, \
            closing(sqlite3.connect(dest)) as target:
        source.backup(target)
        if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("数据库快照完整性检查失败")


def _iter_payload(data_dir: Path, include_media: bool, exclude_dir: Path):
    """沿用旧归档路径，快照方式只看文件类型，不看所在层级。"""
    excluded = exclude_dir.resolve()

    def visit(folder: Path):
        for path in sorted(folder.iterdir()):
            name = path.name
            if name == ".master.key" or name.lower().endswith(_SKIP_SUFFIXES):
                continue
            if folder == data_dir and (name.startswith(".") or name in _NEVER_BACKED_UP_DIRS
                                       or (not include_media and name in _MEDIA_DIRS)):
                continue
            mode = path.lstat().st_mode
            if (path.suffix.lower() in _DATABASES or name == "hub_settings.json") and not stat.S_ISREG(mode):
                raise ValueError(f"关键输入不是普通文件 {name}")
            if stat.S_ISDIR(mode):
                if path.resolve() != excluded:
                    yield from visit(path)
            elif stat.S_ISREG(mode):
                if name.startswith(("seller-os-backup-", "ivyea-ops-backup-")) and name.endswith(".zip"):
                    continue
                db = path.suffix.lower() in _DATABASES
                prefix = "db" if db and folder == data_dir else "files"
                yield f"{prefix}/{path.relative_to(data_dir).as_posix()}", path, db

    yield from visit(data_dir)


def _check_key(key: bytes) -> None:
    if len(base64.b64decode(key.strip(), altchars=b"-_", validate=True)) != 32:
        raise ValueError("主密钥文件格式无效")


def _settings_payload(payload: bytes, src: Path) -> bytes:
    from app.core import secrets
    from app.core.config import settings

    data = json.loads(payload)
    if not isinstance(data, dict) or src.resolve() != Path(settings.data_dir).resolve():
        raise ValueError("配置格式或密钥目录错误")
    # 已有密文时先确认原密钥可用，避免给丢失密钥的旧配置生成一把新密钥。
    encrypted = [value for value in data.values() if secrets.is_encrypted(value)]
    if encrypted:
        _check_key((src / ".master.key").read_bytes())
        if not all(secrets.decrypt(value) for value in encrypted):
            raise ValueError("无法解开配置中的已有凭据")
    return json.dumps(secrets.encrypt_mapping(data), ensure_ascii=False, indent=2).encode()


def _group(daily: bool, sealed: bool) -> str:
    if daily:
        if sealed:
            raise ValueError("每日备份不接受口令")
        return "daily"
    return "manual-key" if sealed else "manual"


def create(
    dest_dir: Optional[Path] = None,
    *,
    passphrase: str = "",
    include_media: bool = False,
    data_dir: Optional[Path] = None,
    daily: bool = False,
) -> Path:
    """校验成功才发布成品。失败直接通知调用方，不跳过关键输入。"""
    from app.core.config import settings
    from app.core.version import app_version

    src = Path(data_dir) if data_dir is not None else Path(settings.data_dir)
    if not src.is_dir() or (src / ".master.key").is_symlink():
        raise ValueError("数据目录不存在或主密钥路径不安全")
    out_dir = Path(dest_dir) if dest_dir is not None else src / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    group = _group(daily, bool(passphrase))
    out = out_dir / f"seller-os-backup-{group}-{stamp}-{uuid4().hex}.zip"
    entries: list[dict[str, Any]] = []
    inputs = list(_iter_payload(src, include_media, out_dir))
    if not inputs:
        raise ValueError("未发现可备份的数据")
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".backup-") as tmp:
        archive = Path(tmp) / "pending.tmp"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED) as zf:
            for arcname, path, db in inputs:
                if db:
                    staged = Path(tmp) / "snapshot" / path.relative_to(src)
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        _snapshot_db(path, staged)
                    except sqlite3.Error as exc:
                        raise RuntimeError(f"数据库快照失败 {arcname}") from exc
                    payload = staged.read_bytes()
                    staged.unlink()
                else:
                    payload = path.read_bytes()

                if arcname == "files/hub_settings.json":
                    try:
                        payload = _settings_payload(payload, src)
                    except Exception as exc:
                        raise RuntimeError("hub_settings.json 读取或加密失败") from exc
                zf.writestr(arcname, payload)
                entries.append({"path": arcname, "bytes": len(payload),
                                "sha256": hashlib.sha256(payload).hexdigest()})

            if passphrase:
                key = (src / ".master.key").read_bytes()
                _check_key(key)
                zf.writestr(_SEALED_KEY, _seal(passphrase, key))

            manifest = {
                "format": FORMAT_VERSION,
                "app_version": app_version(),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "created_ts": int(time.time()),
                "include_media": include_media,
                "master_key_included": bool(passphrase),
                "entries": entries,
                "total_bytes": sum(e["bytes"] for e in entries),
            }
            zf.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))

        report = inspect(archive)
        if not report["ok"] or report["manifest"] != manifest:
            raise RuntimeError("备份包写入后校验失败")
        if passphrase:
            with zipfile.ZipFile(archive) as zf:
                if _unseal(passphrase, zf.read(_SEALED_KEY).decode("ascii")) != key:
                    raise RuntimeError("备份主密钥校验失败")
        archive.chmod(0o600)
        os.replace(archive, out)

    logger.info("备份完成 %s（%d 项，%.1f MB）", out.name, len(entries),
                manifest["total_bytes"] / 1048576)
    return out


def prune(keep: int = 7, dest_dir: Optional[Path] = None,
          data_dir: Optional[Path] = None, *, daily: bool = False, sealed: bool = False,
          published: Optional[Path] = None) -> int:
    """仅轮换同组的新格式文件名。旧包来源不明，损坏的包也不占有效名额。"""
    from app.core.config import settings

    src = Path(data_dir) if data_dir is not None else Path(settings.data_dir)
    out_dir = Path(dest_dir) if dest_dir is not None else src / "backups"
    if keep < 1 or not out_dir.is_dir():
        return 0
    group = _group(daily, sealed)
    pattern = re.compile(rf"seller-os-backup-{group}-[0-9]{{8}}-[0-9]{{6}}-[0-9a-f]{{32}}\.zip")
    files = [p for p in out_dir.glob(f"seller-os-backup-{group}-*.zip")
             if pattern.fullmatch(p.name) and not p.is_symlink() and p.is_file()]
    # 刚发布的包优先。旧包可能被拷回或触碰过，修改时间比新包还晚。
    if published is not None and published not in files:
        raise RuntimeError("本次备份已不可用，停止轮换")
    if len(files) <= keep:
        return 0
    valid = removed = 0
    for old in sorted(files, key=lambda p: (p == published, p.stat().st_mtime_ns), reverse=True):
        info = inspect(old)
        if not info["ok"] or info["master_key_included"] != sealed:
            if old == published:
                raise RuntimeError("本次备份未通过校验，停止轮换")
            continue
        valid += 1
        if valid <= keep:
            continue
        try:
            old.unlink()
            removed += 1
        except OSError as exc:
            if published is not None:
                raise RuntimeError(f"已保存新备份，删除旧备份失败 {old.name}") from exc
            logger.warning("删除旧备份失败 %s：%s", old.name, exc)
    return removed


# ── 校验 / 恢复 ─────────────────────────────────────────────────────────

def _relative(name: str) -> Path:
    """只接受规范的相对路径。密钥单独解封，拒绝带入旧写入日志。"""
    prefix, _, rel = name.partition("/")
    parts = rel.split("/")
    if (prefix not in ("db", "files") or any(p in ("", ".", "..") for p in parts)
            or "\\" in rel or ":" in rel or parts[-1].lower() == ".master.key"
            or rel.lower().endswith(_SIDECARS)):
        raise ValueError("归档路径无效")
    return Path(*parts)


def _inspect(zf: zipfile.ZipFile, report: dict) -> None:
    names = set(zf.namelist())
    if MANIFEST not in names or len(names) != len(zf.infolist()):
        raise ValueError("缺少清单或存在重名文件")
    manifest = json.loads(zf.read(MANIFEST))
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT_VERSION:
        raise ValueError("备份格式不支持")
    entries = manifest["entries"]
    sealed = manifest["master_key_included"]
    if not isinstance(entries, list) or not entries or not isinstance(sealed, bool):
        raise ValueError("清单不完整")

    expected = {MANIFEST}
    if sealed:
        expected.add(_SEALED_KEY)
        if _SEALED_KEY not in names:
            report["problems"].append("清单声明的主密钥密文缺失")
            return
        raw = base64.b64decode(zf.read(_SEALED_KEY), altchars=b"-_", validate=True)
        if len(raw) < 16 + 12 + 16 + 44:
            raise ValueError("主密钥密文不完整")

    destinations = set()
    total = 0
    for entry in entries:
        name = entry["path"]
        rel = _relative(name)
        if rel in destinations or name not in names:
            raise ValueError("条目重复或缺失")
        expected.add(name)
        destinations.add(rel)
        data = zf.read(name)
        if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("文件校验失败")
        total += len(data)
    if names != expected or total != manifest["total_bytes"]:
        raise ValueError("文件清单或总大小不符")
    report.update(ok=True, manifest=manifest, master_key_included=sealed)
    if not sealed:
        report["problems"].append("包里没有主密钥，恢复后请另行提供原主密钥或重填 API 密钥")


def _read_error(report: dict, exc: Exception) -> dict:
    report["ok"] = False
    report["problems"].append(f"备份包损坏或无法读取（{type(exc).__name__}）")
    return report


def inspect(path: Path) -> dict:
    """检查清单、路径和内容。密钥认证还需要在预演时提供口令。"""
    report = {"ok": False, "path": str(path), "problems": []}
    try:
        with zipfile.ZipFile(path) as zf:
            _inspect(zf, report)
    except Exception as exc:
        return _read_error(report, exc)
    return report


def _require_empty(target: Path) -> None:
    if target.is_symlink() or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise ValueError("请离线恢复到空目录或新目录，保留原数据和写入日志")


def _extract(zf: zipfile.ZipFile, entries: list, key: Optional[bytes], target: Path) -> None:
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir(mode=0o700)
        for entry in entries:
            dest = stage / _relative(entry["path"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(zf.read(entry["path"]))
            if hashlib.sha256(dest.read_bytes()).hexdigest() != entry["sha256"]:
                raise OSError("还原文件校验失败")
        if key is not None:
            key_path = stage / ".master.key"
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(key)
            if key_path.read_bytes() != key:
                raise OSError("还原主密钥校验失败")
        # 同一文件系统内一次发布。POSIX 的 rename 也会拒绝突然变为非空的目标。
        _require_empty(target)
        if os.name == "nt" and target.exists():
            # Windows 不支持替换空目录。rmdir 只在仍为空时成功。
            target.rmdir()
            try:
                stage.rename(target)
            except OSError:
                target.mkdir(exist_ok=True)
                raise
        else:
            os.replace(stage, target)


def restore(
    path: Path,
    *,
    passphrase: str = "",
    dry_run: bool = True,
    data_dir: Optional[Path] = None,
) -> dict:
    """预演与实际恢复使用相同门槛，校验和解包共用一个已打开的归档。"""
    from app.core.config import settings

    target = Path(data_dir) if data_dir is not None else Path(settings.data_dir)
    report: dict[str, Any] = {"ok": False, "path": str(path), "problems": [],
                              "dry_run": dry_run, "data_dir": str(target),
                              "restored": 0, "will_overwrite": []}
    try:
        with zipfile.ZipFile(path) as zf:
            _inspect(zf, report)
            if not report["ok"]:
                return report
            entries = report["manifest"]["entries"]
            key = None
            if report["master_key_included"]:
                try:
                    key = _unseal(passphrase, zf.read(_SEALED_KEY).decode("ascii"))
                    _check_key(key)
                except Exception:
                    report["ok"] = False
                    report["problems"].append("请检查备份口令或主密钥密文")
                    return report

            try:
                if target.is_dir() and not target.is_symlink():
                    paths = [_relative(entry["path"]) for entry in entries]
                    report["will_overwrite"] = [str(p) for p in paths if (target / p).exists()]
                _require_empty(target)
                if not dry_run:
                    _extract(zf, entries, key, target)
                    report["restored"] = len(entries)
            except (ValueError, OSError) as exc:
                report["ok"] = False
                report["problems"].append(str(exc) if isinstance(exc, ValueError)
                                          else "无法完整写入恢复目录，请检查剩余空间和目录权限")
    except Exception as exc:
        return _read_error(report, exc)
    return report
