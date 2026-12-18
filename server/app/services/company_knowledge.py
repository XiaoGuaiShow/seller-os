"""Manual, previewed import into the co-located agent's native knowledge registry."""
from __future__ import annotations

import hmac
import json
from datetime import datetime, timezone

from pydantic import BaseModel, Field, StrictBool

from app.core.config import settings
from app.core.errors import ServiceError
from app.services import company_knowledge_source as source
from app.services import ivyea_agent_service as ia

STALE = "知识仓库或本地知识已变化，请重新预览。"


class Confirmation(BaseModel):
    preview_id: str = Field(pattern="^[a-f0-9]{64}$")
    confirm: StrictBool


def _agent():
    try:
        from ivyea_agent import knowledge
    except ImportError:
        raise ServiceError(409, "企业知识同步需要与工作台一起安装的本机知识库。") from None
    if not ia.is_loopback():
        raise ServiceError(409, "仅支持同机知识库同步。")
    return knowledge


def _check_agent(k):
    from ivyea_agent import __version__, retrieval_index

    health = ia.availability().get("health") or {}
    if not (health.get("ok") and health.get("version") == __version__
            and health.get("data_dir") == str(k.config.IVYEA_DIR)
            and hasattr(k, "_record_version_unlocked") and hasattr(retrieval_index, "sync_incremental")):
        raise ServiceError(409, "请检查本机知识库服务是否在线，版本和数据目录是否一致。")
    if retrieval_index.dense_enabled():
        raise ServiceError(409, "当前同步只支持本地稀疏索引，未调用外部向量模型。")


def _registry(k):
    """Read strictly. Never discard unrecognized or broken user rows during import."""
    file = k._sources_file()
    original = file.read_text(encoding="utf-8") if file.exists() else ""
    others, cards = [], {}
    try:
        for line in original.splitlines():
            if not line.strip():
                continue
            card = json.loads(line)
            if not card["id"].startswith(source.PREFIX):
                others.append(line)
                continue
            number = card["company"]["row"]["number"]
            if number in cards or card["id"] != source.PREFIX + number or card["source_type"] != "company":
                raise ValueError
            cards[number] = card
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ServiceError(409, "本地知识清单损坏或编号冲突，请核对后再同步。") from None
    return original, others, cards


def _item(card):
    meta = card["company"]
    return {**meta["row"], "scope": meta["scope"], "url": card["source_url"],
            "commit": meta["commit"], "time": card["updated_at"]}


def status(history: bool = False):
    repo, token = source.configuration()
    result = {"configured": bool(repo and (token or source.ssh_directory())), "repo": repo, "items": [], "history": []}
    try:
        k = _agent()
    except ServiceError as e:
        return {**result, "configured": False, "reason": e.detail}
    _, _, cards = _registry(k)
    if cards:
        latest = next(iter(cards.values()))["company"]["sync"]
        result.update(latest, items=[_item(c) for c in cards.values()])
    if history:
        current = {c["current_version_id"] for c in cards.values()}
        for entry in reversed(k._version_rows()):
            if entry.get("actor_source") != "company_sync" or entry["version_id"] in current:
                continue
            path = k._versions_dir() / k._slug(entry["card_id"]) / (entry["version_id"] + ".json")
            try:
                snapshot = json.loads(path.read_text(encoding="utf-8"))
                result["history"].append(_item(snapshot["card"]))
            except (OSError, ValueError, KeyError, TypeError):
                result["history_warning"] = "部分历史快照无法读取，请检查知识库备份。"
    return result


def _signature(repo, commit, cards, rows):
    versions = {num: c["current_version_id"] for num, c in cards.items()}
    payload = json.dumps(["company-v2", repo, commit, versions, rows], sort_keys=True)
    return hmac.digest(settings.secret_key.encode(), payload.encode(), "sha256").hex()


def _plan(gh, commit, cards):
    if any(c["company"]["repo"] != gh.repo for c in cards.values()):
        raise ServiceError(409, "来源仓库与已同步的仓库不同，请核对服务器配置。")
    rows = gh.catalog(commit)
    changes = []
    counts = {"add": 0, "update": 0, "retire": 0, "same": 0}
    for num in sorted(rows.keys() | cards.keys()):
        old = cards.get(num)
        row = rows.get(num)
        if old and row == old["company"]["row"]:
            counts["same"] += 1
            continue
        action = "retire" if not row else ("update" if old else "add")
        counts[action] += 1
        item = {**row, "url": source.source_url(gh.repo, commit, row)} if row else _item(old)
        changes.append({**item, "action": action, "previous": _item(old) if old else None})
    # Review retirements first, even when a large batch adds many new cards.
    changes.sort(key=lambda x: ("retire", "update", "add").index(x["action"]))
    return rows, {"repo": gh.repo, "commit": commit, "changes": changes, "counts": counts,
                  "preview_id": _signature(gh.repo, commit, cards, rows)}


def preview():
    k = _agent()
    _check_agent(k)
    _, _, cards = _registry(k)
    with source.connect() as gh:
        return _plan(gh, gh.head(), cards)[1]


def apply(body: Confirmation, actor: str):
    if not body.confirm:
        raise ServiceError(400, "请先确认变更清单。")
    k = _agent()
    _check_agent(k)
    _, _, cards = _registry(k)
    with source.connect() as gh:
        commit = gh.head()
        rows, plan = _plan(gh, commit, cards)
        if not hmac.compare_digest(body.preview_id, plan["preview_id"]):
            raise ServiceError(409, STALE)
        if not plan["changes"]:
            return status(history=True)
        bodies = gh.bodies([rows[x["number"]] for x in plan["changes"] if x["action"] != "retire"])
        if gh.head() != commit:
            raise ServiceError(409, STALE)
    _check_agent(k)
    with k.locking.exclusive_file_lock(k._mutation_lock_file(), timeout=15):
        original, others, cards = _registry(k)
        if not hmac.compare_digest(body.preview_id, _signature(plan["repo"], commit, cards, rows)):
            raise ServiceError(409, STALE)
        _publish(k, original, others, cards, plan, rows, bodies, actor)
    return status(history=True)


def _publish(k, original, others, cards, plan, rows, bodies, actor):
    """Under the native writer lock, stage immutable files and switch sources once."""
    from ivyea_agent import retrieval_index

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sync = {"time": now, "commit": plan["commit"], "counts": plan["counts"]}
    ledger = k._versions_file()
    offset = ledger.stat().st_size if ledger.exists() else 0
    previous = {r["card_id"]: r for r in k._version_rows() if r.get("actor_source") == "company_sync"}
    staged = []
    switched = False
    try:
        for number, (body, scope) in bodies.items():
            row = rows[number]
            cid = source.PREFIX + number
            old = previous.get(cid, {})
            revision = old.get("revision", 0) + 1
            body = k.security.redact_text(body)
            digest = k._hash(body)
            version = k._new_version_id(cid, revision, digest)
            path = f"company/{version}.md"
            file = k._user_base() / path
            k._write_text_atomic(file, body)
            staged.extend([file, k._versions_dir() / k._slug(cid) / (version + ".json")])
            card = {
                "id": cid, "title": row["title"], "category": row["category"], "path": path,
                "source_url": source.source_url(plan["repo"], plan["commit"], row),
                "scope": "user", "source_type": "company", "confidence": "user_supplied",
                "retrieved_at": now, "updated_at": now, "body_hash": digest, "revision": revision,
                # Native vector signatures include tags but omit URLs. Change one tag
                # per revision so even a path-only move refreshes stored citations.
                "tags": ["企业知识", row["category"], number, version],
                "current_version_id": version, "parent_version_id": old.get("version_id", ""),
                "company": {"repo": plan["repo"], "commit": plan["commit"], "row": row,
                            "scope": scope, "sync": sync},
            }
            k._record_version_unlocked(card, body, action="apply", actor=actor, actor_source="company_sync")
            cards[number] = card

        lines = list(others)
        for number in sorted(rows):
            card = cards[number]
            card["company"]["sync"] = sync
            lines.append(json.dumps(card, ensure_ascii=False))
        k._write_text_atomic(k._sources_file(), "\n".join(lines) + "\n")
        switched = True
        k.rebuild_index()
        retrieval_index.sync_incremental()
    except Exception:
        if switched:
            k._write_text_atomic(k._sources_file(), original)
        if ledger.exists():
            with ledger.open("rb+") as f:
                f.truncate(offset)
        for file in staged:
            file.unlink(missing_ok=True)
        if switched:
            try:
                k.rebuild_index()
                retrieval_index.sync_incremental()
            except Exception:
                raise ServiceError(500, "已恢复原知识清单，检索索引恢复失败，请检查后重建索引。") from None
        raise ServiceError(500, "同步未完成，已保留原有知识。") from None
