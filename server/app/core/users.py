"""TradeOS account links, stable business owners and per-account grants."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional

from app.core.config import settings

_DB = settings.data_dir / "users.sqlite3"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB), isolation_level=None, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


# Versioned migrations for this DB (see app/core/db_migrations). The baseline
# schema below (+ the legacy position/permissions ALTERs) is "version 0";
# append future breaking changes here.
def _tradeos_links(conn: sqlite3.Connection) -> None:
    # Keep a tombstone after local deletion. A subsequent SSO login cannot
    # silently recreate an account or inherit another user's workspace.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tradeos_links (
            issuer TEXT NOT NULL,
            subject TEXT NOT NULL,
            user_id INTEGER UNIQUE NOT NULL,
            PRIMARY KEY (issuer, subject)
        )
    """)


_MIGRATIONS = (_tradeos_links,)
_EXTERNAL = "!tradeos"


def init_db() -> None:
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                email         TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role          TEXT NOT NULL DEFAULT 'user',
                status        TEXT NOT NULL DEFAULT 'pending',
                created_at    INTEGER NOT NULL,
                approved_at   INTEGER,
                position      TEXT NOT NULL DEFAULT '',
                permissions   TEXT NOT NULL DEFAULT '[]'
            )
        """)
        # Migration for databases created before module authorization existed.
        for col, default in (("position", "''"), ("permissions", "'[]'")):
            try:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT NOT NULL DEFAULT {default}")
            except sqlite3.OperationalError:
                pass  # column already exists
        from app.core.db_migrations import apply_migrations
        conn.execute("BEGIN IMMEDIATE")
        apply_migrations(conn, _MIGRATIONS)


def _row(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    if d.pop("password_hash", None) == _EXTERNAL:
        d["auth_source"] = "tradeos"
    # permissions is stored as a JSON array string; expose it as a list.
    raw = d.get("permissions")
    if isinstance(raw, str):
        try:
            d["permissions"] = json.loads(raw)
        except (ValueError, TypeError):
            d["permissions"] = None
    d.setdefault("position", "")
    return d


def identity_key(user: dict) -> str:
    """Legacy business APIs key owners by email. SSO must never reuse it."""
    if user.get("auth_source") == "tradeos":
        return f"tradeos:{user['id']}"
    return user["email"]


def valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email.strip().lower()))


def tradeos_user(issuer: str, subject: str, email: str, current_id=None) -> dict:
    """Provision exactly once by issuer and subject. Email is display data only."""
    email = email.strip().lower()
    reserved = settings.admin_user.strip().casefold()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        link = conn.execute(
            "SELECT user_id FROM tradeos_links WHERE issuer=? AND subject=?",
            (issuer, subject),
        ).fetchone()
        if current_id is not None and (not link or link[0] != current_id):
            raise ValueError("已登录其他 SellerOS 账号，请先退出后再切换。")
        if link:
            user = conn.execute("SELECT * FROM users WHERE id=?", (link[0],)).fetchone()
            if not user or user["status"] != "active" or user["role"] != "user":
                raise ValueError("该 SellerOS 账号不可用，请联系管理员。")
            if user["password_hash"] != _EXTERNAL or user["email"].casefold() == reserved:
                raise ValueError("账号关联异常，请联系管理员。")
            return _row(user)
        if not valid_email(email) or email.casefold() == reserved or conn.execute(
            "SELECT 1 FROM users WHERE email=? COLLATE NOCASE", (email,)
        ).fetchone():
            raise ValueError("邮箱不可用或已存在，请联系管理员。不会自动合并账号。")
        now = int(time.time() * 1000)
        uid = conn.execute(
            "INSERT INTO users(email,password_hash,role,status,created_at,approved_at) "
            "VALUES(?,?,'user','active',?,?)", (email, _EXTERNAL, now, now),
        ).lastrowid
        conn.execute("INSERT INTO tradeos_links VALUES(?,?,?)", (issuer, subject, uid))
        return _row(conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())


def linked_accounts(issuer: str, subjects: list[str]) -> dict[str, dict]:
    """Return only platform metadata. Missing links and deleted users are distinct."""
    result = {sub: {"status": "unopened"} for sub in subjects}
    with _connect() as conn:
        rows = conn.execute(
            f"""SELECT l.subject, u.id, u.status, u.created_at, u.role,
                       u.password_hash = ? AS external
                FROM tradeos_links l LEFT JOIN users u ON l.user_id = u.id
                WHERE l.issuer = ? AND l.subject IN ({",".join("?" for _ in subjects)})""",
            (_EXTERNAL, issuer, *subjects),
        )
        for row in rows:
            if row["id"] is None:
                data = {"status": "deleted"}
            elif not row["external"] or row["role"] != "user" or row["status"] not in ("active", "suspended"):
                data = {"status": "restricted"}
            else:
                data = {"status": row["status"], "created_at": row["created_at"]}
            result[row["subject"]] = data
    return result


def set_linked_access(issuer: str, subject: str, active: bool) -> bool:
    """Set only an existing SSO user's status. Never provision or revive tombstones."""
    with _connect() as conn:
        updated = conn.execute(
            """UPDATE users SET status = ? WHERE role = 'user' AND password_hash = ?
               AND status IN ('active','suspended')
               AND id = (SELECT user_id FROM tradeos_links WHERE issuer = ? AND subject = ?)""",
            ("active" if active else "suspended", _EXTERNAL, issuer, subject),
        )
        return updated.rowcount == 1


def read_link(conn: sqlite3.Connection, uid: int, issuer: str):
    return conn.execute(
        """SELECT l.subject, u.* FROM tradeos_links l JOIN users u ON u.id = l.user_id
           WHERE l.issuer = ? AND u.id = ? AND u.status = 'active'
             AND u.password_hash = ? AND u.role = 'user'""",
        (issuer, uid, _EXTERNAL),
    ).fetchone()


def linked_subject(uid: int, issuer: str) -> str | None:
    with _connect() as conn:
        row = read_link(conn, uid, issuer)
        return row[0] if row else None


def session_user(uid: int, issuer: str, subject: str) -> dict | None:
    with _connect() as conn:
        row = read_link(conn, uid, issuer)
    if not row or row["subject"] != subject:
        return None
    user = _row(row)
    user.pop("subject")
    return user


def get_by_id(uid: int) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        r = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _row(r) if r else None


def list_users() -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    return [_row(r) for r in rows]


def linked_users() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """SELECT u.*, l.subject FROM users u JOIN tradeos_links l ON l.user_id = u.id
               WHERE l.issuer=? AND u.role='user' AND u.password_hash=? ORDER BY u.id""",
            (settings.tradeos_issuer, _EXTERNAL),
        ).fetchall()
    return [_row(row) for row in rows]


def update_grants(uid: int, previous: list[str], grants: list[str]) -> None:
    from app.core import account_access, host_access

    stored = account_access.validate(grants)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = read_link(conn, uid, settings.tradeos_issuer)
        if not row or host_access.authorized(uid, settings.tradeos_issuer, row["subject"]):
            raise ValueError("账号不可用或属于主机管理员")
        if account_access.effective(_row(row)) != previous:
            raise ValueError("权限已变化，请刷新后核对")
        conn.execute("UPDATE users SET permissions=? WHERE id=?", (json.dumps(stored), uid))
