"""Config self-check probes."""
from __future__ import annotations

import asyncio

from app.services import settings_test as st


def test_catchall_is_graceful_not_scary(monkeypatch):
    monkeypatch.setattr(st, "_hub_get", lambda k: "")
    # a setting with no online test + a value → soft-ok, never "未知配置项"
    r = asyncio.run(st.test_value("ivyea_agent_auto_start", "True"))
    assert r["ok"] is True and "未知配置项" not in r["detail"]
    # empty → clear "not configured"
    r2 = asyncio.run(st.test_value("whatever_key", ""))
    assert r2["ok"] is False and "未配置" in r2["detail"]


def test_self_check_returns_matrix(monkeypatch):
    monkeypatch.setattr(st, "_hub_get", lambda k: "https://img.example/v1" if k == "image_base_url" else "")

    async def probe(base=""):
        return {"ok": True, "detail": "接口可达"}
    monkeypatch.setattr(st, "_probe_image_gen", probe)
    res = asyncio.run(st.self_check())
    assert res["total"] == len(st._SELF_CHECK_KEYS)
    by_key = {r["key"]: r for r in res["results"]}
    assert by_key["image_base_url"]["status"] == "ok"
    assert by_key["sorftime_key"]["status"] == "skip"   # not configured
