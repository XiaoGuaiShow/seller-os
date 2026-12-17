"""市场调研和打法推荐共用读写逻辑，沿用各用户原有的两个 SQLite 库。"""
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Literal

from app.services.report_sources import normalize_data_source

HISTORY_MAX = 60


class ReportHistory:
    def __init__(self, kind: Literal["market", "playbook"], db_path: Callable[[], str]):
        self._db_path = db_path
        self._table = {"market": "market_history", "playbook": "playbook_history"}[kind]
        self._playbook = kind == "playbook"
        self._initialized: set[str] = set()
        prices = "price,cost," if self._playbook else ""
        self._columns = f"id,mode,query,marketplace,{prices}provider,data_source,elapsed_s,ts,report"
        self._params = ",".join(f":{key}" for key in self._columns.split(","))

    def connect(self) -> sqlite3.Connection:
        path = self._db_path()  # 每次按当前用户解析，不能在服务启动时固定目录。
        db = sqlite3.connect(path, isolation_level=None, timeout=10.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            if not self._playbook:
                db.execute("PRAGMA foreign_keys=ON")
            if path not in self._initialized:
                self._ensure_table(db)
                self._initialized.add(path)
            return db
        except Exception:
            db.close()
            raise

    def _ensure_table(self, db: sqlite3.Connection) -> None:
        prices = "price TEXT NOT NULL DEFAULT '', cost TEXT NOT NULL DEFAULT ''," if self._playbook else ""
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {self._table} (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                query TEXT NOT NULL,
                marketplace TEXT NOT NULL,
                {prices}
                provider TEXT NOT NULL DEFAULT '',
                data_source TEXT NOT NULL DEFAULT 'sorftime',
                elapsed_s REAL NOT NULL DEFAULT 0,
                ts INTEGER NOT NULL,
                report TEXT NOT NULL DEFAULT ''
            )
        """)
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({self._table})")}
        if "data_source" not in columns:
            db.execute(f"ALTER TABLE {self._table} ADD COLUMN data_source TEXT NOT NULL DEFAULT 'sorftime'")

    def init(self) -> None:
        self.connect().close()

    def list_history(self) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT {self._columns} FROM {self._table} ORDER BY ts DESC LIMIT ?", (HISTORY_MAX,))
            return [dict(row) for row in rows]

    def save(self, *, entry_id: str, ts: int | None, data_source: str, **fields: str | float) -> str:
        ts = int(ts if ts is not None else time.time())
        entry_id = entry_id or str(ts)
        with closing(self.connect()) as db:
            db.execute(
                f"INSERT OR REPLACE INTO {self._table} ({self._columns}) VALUES ({self._params})",
                {**fields, "id": entry_id, "ts": ts, "data_source": normalize_data_source(data_source)},
            )
            db.execute(
                f"DELETE FROM {self._table} WHERE id NOT IN (SELECT id FROM {self._table} ORDER BY ts DESC LIMIT ?)",
                (HISTORY_MAX,),
            )
        return entry_id

    def delete_history(self, entry_id: str) -> dict:
        with closing(self.connect()) as db:
            db.execute(f"DELETE FROM {self._table} WHERE id=?", (entry_id,))
        return {"ok": True}

    def clear_history(self) -> dict:
        with closing(self.connect()) as db:
            db.execute(f"DELETE FROM {self._table}")
        return {"ok": True}
