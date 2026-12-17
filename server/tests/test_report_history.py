"""两类旧报告的存储契约。只使用临时用户目录。"""
import sqlite3
from contextlib import closing

import pytest

from app.core import security
from app.services import market_research, playbook_report


@pytest.fixture(autouse=True)
def isolated_users(tmp_path, monkeypatch):
    monkeypatch.setattr(security.settings, "data_dir", tmp_path)
    token = security.current_user.set(None)
    try:
        yield
    finally:
        security.current_user.reset(token)


@pytest.fixture(params=[market_research, playbook_report], ids=["market", "playbook"])
def service(request):
    return request.param


def test_old_history_and_replace(service, tmp_path):
    market = service is market_research
    table = "market_history" if market else "playbook_history"
    path = tmp_path / f"{table}.sqlite3"
    assert service.history_db_path() == str(path)
    prices = "" if market else "price TEXT, cost TEXT,"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY, mode TEXT, query TEXT, marketplace TEXT, "
                   f"{prices} provider TEXT, elapsed_s REAL, ts INTEGER, report TEXT)")
        db.execute(f"INSERT INTO {table} (id, ts, report) VALUES ('old', 1, '旧报告')")
    service.init_history_db()
    old, = service.list_history()
    assert (old["report"], old["data_source"]) == ("旧报告", "sorftime")
    with closing(service.history_connect()) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == int(market)

    row = {"mode": "keyword", "query": "灯'具", "marketplace": "US", "ts": 0,
           "report": "新报告", "provider": "AI", "elapsed_s": 2.5}
    if not market:
        row.update(price="19.90", cost="0.00")
    assert service.save_history(entry_id="old", data_source=" SellerSprite ", **row) == "old"
    with pytest.raises(ValueError):
        service.save_history(entry_id="old", data_source="invalid", **row)
    assert service.list_history() == [dict(row, id="old", data_source="sellersprite")]


def test_limit_and_deletion(service):
    for ts in reversed(range(62)):
        assert service.save_history(mode="asin", query="B0TEST0001", marketplace="UK", ts=ts) == str(ts)
    assert [row["ts"] for row in service.list_history()] == list(range(61, 1, -1))
    assert service.delete_history("61") == service.delete_history("absent") == {"ok": True}
    assert len(service.list_history()) == 59
    assert service.clear_history() == {"ok": True}
    assert service.list_history() == []


def test_user_and_report_isolation():
    row = {"mode": "keyword", "query": "test", "marketplace": "US", "ts": 1}
    market_research.save_history(**row, report="共享")
    security.current_user.set({"role": "user", "id": 11})
    assert market_research.list_history() == []
    market_research.save_history(**row, report="个人")
    playbook_report.save_history(**row, report="打法")
    market_research.clear_history()
    assert playbook_report.list_history()[0]["report"] == "打法"
    security.current_user.set({"role": "user", "id": 12})
    assert playbook_report.list_history() == market_research.list_history() == []
    security.current_user.set({"role": "admin", "id": "admin"})
    assert market_research.list_history()[0]["report"] == "共享"
    assert playbook_report.list_history() == []
