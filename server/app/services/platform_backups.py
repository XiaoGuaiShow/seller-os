"""Operations on SellerOS-created packages, with no paths or file contents from the caller."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from app.core import backup, config, jobs, obs
from app.core.errors import ServiceError
from app.services.platform_settings import operator, record

_KIND = "backup.platform"
_ARCHIVE = re.compile(r"seller-os-backup-(daily|manual|manual-key)-[0-9]{8}-[0-9]{6}-[0-9a-f]{32}\.zip")
_ID = re.compile(r"[0-9a-f]{32}")
_PREVIEW_SECONDS = 900


def _directory() -> Path:
    root = Path(config.settings.data_dir)
    path = root / "backups"
    if (root.is_symlink() or not root.is_dir() or path.is_symlink()
            or (path.exists() and not path.is_dir())):
        raise ServiceError(409, "请检查备份目录")
    return path


def _archive(path: Path) -> dict | None:
    if not _ARCHIVE.fullmatch(path.name):
        return None
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    version = _identity(info)
    return {"name": path.name, "version": version, "size": info.st_size, "modified": int(info.st_mtime)}


def _identity(info: os.stat_result) -> str:
    fields = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(fields).encode()).hexdigest()


def _latest(conn: sqlite3.Connection, kind: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM jobs WHERE kind=? ORDER BY rowid DESC LIMIT 1", (kind,),
    ).fetchone()
    if not row:
        return None
    job = jobs._row(row)
    # A shutdown between reservation and claim can leave a queued item. Never
    # replay it. Persist the interruption when the next request takes the slot.
    if kind == _KIND and (
        job["status"] == jobs.QUEUED and int(time.time()) > job["created_at"] + 120
        or job["status"] == jobs.RUNNING and (job["lease_until"] or 0) < time.time()
    ):
        job["status"] = jobs.ORPHANED
    return job


def _status(job: dict) -> dict:
    reason = ""
    if job["status"] == jobs.FAILED:
        error = job.get("error") or ""
        reason = "database" if "数据库快照失败" in error else "failed"
    return {"status": job["status"], "at": job["finished_at"] or job["created_at"], "reason": reason}


def _eligible(job: dict, actor: int) -> bool:
    return (job["status"] == jobs.SUCCEEDED and job["payload"].get("action") == "preview"
            and job["owner_id"] == f"tradeos:{actor}"
            and 0 <= time.time() - job["finished_at"] < _PREVIEW_SECONDS)


def overview(body: dict) -> dict:
    actor = operator(body)
    folder = _directory()
    items = [item for p in folder.glob("seller-os-backup-*.zip") if (item := _archive(p))]
    items.sort(key=lambda a: a["modified"], reverse=True)
    restored = sorted(p.name[9:] for p in folder.glob("restored-*")
                      if _ID.fullmatch(p.name[9:]) and not p.is_symlink() and p.is_dir())
    path = jobs._db_path()
    if path.is_symlink() or not path.is_file():
        raise ServiceError(503, "任务记录不可用")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        daily = _latest(conn, "backup.daily")
        job = _latest(conn, _KIND)
    current = None
    if job:
        data, result = job["payload"], job["result"] or {}
        current = {
            **_status(job), "id": job["id"], "action": data["action"],
            "name": result.get("name") or data["name"], "files": result.get("files", 0),
            "bytes": result.get("bytes", 0), "restore_id": result.get("restore_id", ""),
            "expires": job["finished_at"] + _PREVIEW_SECONDS if _eligible(job, actor) else 0,
            "version": data["version"],
        }
    return {"archives": items, "daily": _status(daily) if daily else None,
            "job": current, "restored": restored}


def _reserve(actor: int, action: str, previous: str, name: str, version: str) -> str:
    """Compare the last receipt and reserve the next slot in one ledger transaction."""
    jid = uuid4().hex
    data = {"action": action, "name": name, "version": version}
    with closing(jobs._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = _latest(conn, _KIND)
        if previous != (prior["id"] if prior else "") or prior and prior["status"] not in jobs.TERMINAL:
            raise ServiceError(409, "任务已变化或仍在执行")
        if prior and prior["status"] == jobs.ORPHANED:
            conn.execute("UPDATE jobs SET status=?, finished_at=? WHERE id=? AND status IN (?,?)",
                         (jobs.ORPHANED, int(time.time()), previous, jobs.QUEUED, jobs.RUNNING))
        if action == "restore":
            if (not prior or not _eligible(prior, actor) or prior["payload"]["name"] != name
                    or prior["payload"]["version"] != version):
                raise ServiceError(409, "请先用当前账号预演同一备份")
            data.update(restore_id=previous, digest=prior["result"]["digest"],
                        expires=prior["finished_at"] + _PREVIEW_SECONDS)
        conn.execute(
            "INSERT INTO jobs(id,kind,payload,status,owner_id,retriable,created_at,request_id) "
            "VALUES(?,?,?,?,?,0,?,?)",
            (jid, _KIND, json.dumps(data), jobs.QUEUED, f"tradeos:{actor}",
             int(time.time()), obs.get_request_id()),
        )
    return jid


def submit(body: dict) -> dict:
    actor = operator(body, "action", "previous", "name", "version", "confirm")
    action, previous, name, version, confirm = (
        body[key] for key in ("action", "previous", "name", "version", "confirm")
    )
    if (not all(isinstance(v, str) for v in (action, previous, name, version, confirm))
            or (previous and not _ID.fullmatch(previous))):
        raise ServiceError(400, "任务参数无效")
    folder = _directory()
    if action == "create":
        if name or version or confirm != "创建备份":
            raise ServiceError(400, "请确认创建备份")
    elif action in ("preview", "restore"):
        match = _ARCHIVE.fullmatch(name)
        if (not match or match[1] == "manual-key"
                or confirm != (f"恢复 {name}" if action == "restore" else "")):
            raise ServiceError(400, "备份名称或确认内容无效")
        item = _archive(folder / name)
        if not item or item["version"] != version:
            raise ServiceError(409, "备份已有变化")
    else:
        raise ServiceError(400, "任务不受支持")
    jid = _reserve(actor, action, previous, name, version)
    record(actor, f"backup.{action}", jid, "queued")
    return {"id": jid, "action": action}


def _work(jid: str) -> dict:
    data = jobs.get(jid)["payload"]
    folder = _directory()
    if data["action"] == "create":
        # create() verifies the archive before publication. No rotation or pruning here.
        path = backup.create()
        return {"name": path.name, "bytes": path.stat().st_size}

    preview = data["action"] == "preview"
    target_id = jid if preview else data["restore_id"]
    target = folder / f"restored-{target_id}"
    if not _ID.fullmatch(target_id) or target.is_symlink() or target.exists():
        raise ValueError("恢复目录不可用")
    source = folder / data["name"]
    if not _ARCHIVE.fullmatch(source.name) or not _archive(source):
        raise ValueError("备份已变化")
    # Pin the same open file for fingerprinting, ZIP verification and extraction.
    with os.fdopen(os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != data["version"]:
            raise ValueError("备份已变化")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        if not preview and (digest.hexdigest() != data["digest"] or time.time() >= data["expires"]):
            raise ValueError("备份与预演不符")
        stream.seek(0)
        report = backup.restore(stream, dry_run=preview, data_dir=target)
    if not report["ok"] or report.get("master_key_included"):
        raise ValueError("校验或恢复失败")
    manifest = report["manifest"]
    if preview and shutil.disk_usage(folder).free <= manifest["total_bytes"]:
        raise ValueError("恢复空间不足")
    return {"name": source.name, "digest": digest.hexdigest(), "bytes": manifest["total_bytes"],
            "files": len(manifest["entries"]) if preview else report["restored"],
            "restore_id": "" if preview else target_id}


def execute(jid: str, actor: int, action: str) -> None:
    """A single worker owns both disk I/O and its receipt, even after HTTP cancellation."""
    now = int(time.time())
    with closing(jobs._connect()) as conn:
        # General jobs.claim permits reclaiming an expired lease. Never do that for a restore.
        claimed = conn.execute(
            "UPDATE jobs SET status=?,started_at=?,attempt=1,lease_until=? "
            "WHERE id=? AND kind=? AND owner_id=? AND status=? AND attempt=0 AND created_at>=?",
            (jobs.RUNNING, now, now + jobs.DEFAULT_LEASE_SECONDS, jid, _KIND,
             f"tradeos:{actor}", jobs.QUEUED, now - 120),
        )
        if claimed.rowcount != 1:
            return
    finished = threading.Event()

    def renew() -> None:
        while not finished.wait(20):
            jobs.heartbeat(jid)

    pulse = threading.Thread(target=renew, daemon=True)
    pulse.start()
    try:
        result = _work(jid)
        status, error = jobs.SUCCEEDED, None
    except Exception as exc:
        status = jobs.FAILED
        result = None
        error = "数据库快照失败" if "数据库快照失败" in str(exc) else "请检查备份完整性、空间和权限"
    finally:
        finished.set()
        pulse.join()
    with closing(jobs._connect()) as conn:
        updated = conn.execute(
            "UPDATE jobs SET status=?, result=?, error=?, finished_at=?, progress=?, lease_until=NULL "
            "WHERE id=? AND kind=? AND status=? AND attempt=1",
            (status, json.dumps(result) if result else None, error, int(time.time()),
             100 if status == jobs.SUCCEEDED else 0, jid, _KIND, jobs.RUNNING),
        )
        if updated.rowcount != 1:
            record(actor, f"backup.{action}", jid, "unconfirmed")
            return
    record(actor, f"backup.{action}", jid, "ok" if status == jobs.SUCCEEDED else "failed")
