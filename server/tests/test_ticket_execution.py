"""虚拟店铺、临时工单库。只在写网关边界收集请求，外部接口一律替换。"""
import asyncio
import json
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from app.core import security
from app.services import lingxing_operate as op
from app.services import lingxing_optimizer as optimizer
from app.services import lingxing_report as report

run = asyncio.run


@pytest.fixture
def shop(tmp_path, monkeypatch):
    gw = op._gw
    monkeypatch.setattr(gw, "_db_path", lambda: tmp_path / "tickets.sqlite3")
    gw.init_db()
    cfg = dict(lingxing_scope_stores="101", lingxing_fast_lane_enabled=True,
               lingxing_operate_require_human=True, lingxing_cooldown_days=7,
               lingxing_max_change_pct=20, active=True)
    monkeypatch.setattr(op._hs, "load", lambda: cfg)
    monkeypatch.setattr(op._hs, "get", cfg.get)
    monkeypatch.setattr(gw, "is_operate_active", lambda: cfg["active"])
    monkeypatch.setattr(op, "disable_operate", lambda: cfg.update(active=False))
    base = dict(profile_id=2, campaign_id=10, state="enabled")
    group = dict(base, ad_group_id=80)
    sources = dict(spCampaigns=[dict(base, daily_budget=10)],
                   spAdGroups=[dict(group, default_bid=1)],
                   spTargets=[dict(group, target_id=70, bid=1)],
                   spKeywords=[dict(group, keyword_id=i, keyword_text="word"+str(i), match_type="exact", bid=1)
                               for i in range(51, 54)], spNegativeTargetsOrKeywords=[])
    store = dict(sid=101, seller_id="demo", name="Demo-US", marketplace_id="ATVPDKIKX0DER",
                 country="美国", has_ads_setting=1)
    writes = []
    fake = SimpleNamespace(cfg=cfg, src=sources, store=store, writes=writes, replies=[], reads=[])

    async def catalog(dataset, *args, **kw):
        assert dataset == "sellers"
        return {"rows": [store]}

    async def read(route, params, **kw):
        assert kw["cursor_v2"] and params["sid"] == 101
        name = route.rsplit("/", 1)[1]
        fake.reads.append(name)
        rows = sources[name]
        if callable(rows):
            return rows(params)
        if isinstance(rows, Exception):
            raise rows
        return dict(code=0, total=len(rows), data=rows)

    async def write(route, body, **kw):
        assert kw["allow_write"] and body["sid"] == 101
        writes.append((route, body))
        if fake.replies:
            reply = fake.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply
        spec = next(x for x in op.OP_TYPES.values() if x["route"] == route)
        field = spec["id_field"]
        return receipt(body[spec["array"]][0][field], field=field)

    async def review(intent):
        return dict(approved=True, reviews=[dict(approve=True, risk_score=.1, reviewer=str(i)) for i in range(3)],
                    max_risk=.1)

    async def quiet(*args, **kwargs):
        pass

    monkeypatch.setattr(op._data, "fetch_dataset", catalog)
    monkeypatch.setattr(gw, "call_openapi_read", read)
    monkeypatch.setattr(gw, "call_openapi", write)
    monkeypatch.setattr(op, "review_intent", review)
    monkeypatch.setattr(op, "send_alert", quiet)
    monkeypatch.setattr(op, "_op_lock", asyncio.Lock())
    actor = security.current_user.set(dict(id="test-user", role="admin"))
    try:
        yield fake
    finally:
        actor.var.reset(actor)


def test_shop_uses_current_login_context(request, monkeypatch):
    # 其他套件可能在 pytest 收集用例后重载 security，模拟这种替换而不污染整个进程。
    active = ContextVar("test_user", default=None)
    monkeypatch.setattr(security, "current_user", active)
    request.getfixturevalue("shop")
    assert active.get() == {"id": "test-user", "role": "admin"}
    assert op._actor("human") == "human:test-user"


def receipt(tid, code="SUCCESS", field="keywordId"):
    return dict(code=1, request_id="mock-id", success=True, data={"apiResult": [{field: str(tid), "code": code}]})


async def new(**kw):
    row = await op.create_manual_ticket(dict({"op_type": "keyword_bid", "sid": 101,
                                             "target_id": "51", "new_value": .9}, **kw))
    tasks = [t for t in asyncio.all_tasks() if t.get_name() == "lingxing-ticket-" + row["id"]]
    await asyncio.gather(*tasks)
    return op.get_ticket(row["id"])


def ready(**kw):
    t = run(new(**kw))
    assert t["status"] == "awaiting_human", t
    return t["id"]


def blocked(tid, match=None):
    with pytest.raises(op._gw.LingXingError, match=match):
        run(op.confirm_ticket(tid))


@pytest.mark.parametrize("value", [.6, .95, .9, None, 0])
def test_changed_before_never_submits(shop, value):
    tid = ready()
    shop.src["spKeywords"][0]["bid"] = value
    blocked(tid)
    t = op.get_ticket(tid)
    assert t["status"] == "guardrail_blocked" and not shop.writes
    if value == .6:
        assert "-10.00%" in t["error"] and "+50.00%" in t["error"]
    if value == .9:
        assert "无需执行" in t["error"]


@pytest.mark.parametrize("problem", ["missing", "group", "seller", "duplicate", "state", "pages", "read"])
def test_incomplete_snapshot(shop, problem):
    tid = ready()
    rows = shop.src["spKeywords"]
    if problem == "missing":
        rows.pop(0)
    if problem == "group":
        rows[0]["ad_group_id"] = 91
    if problem == "seller":
        shop.store["seller_id"] = "other"
    if problem == "duplicate":
        rows.append(rows[0].copy())
    if problem == "state":
        rows[0]["state"] = "paused"
    if problem == "pages":
        shop.src["spKeywords"] = lambda _: dict(code=0, total=4, data=rows)
    if problem == "read":
        shop.src["spKeywords"] = op._gw.LingXingError("read failed")
    blocked(tid)
    assert not shop.writes


def test_late_page_and_preview(shop):
    rows = shop.src["spKeywords"]
    pages = []

    def page(params):
        pages.append(params)
        if "next_token" in params:
            assert params["next_token"] == "next"
            return dict(code=0, data=rows[:1], total=3)
        return dict(code=0, data=rows[1:], next_token="next", total=3)

    shop.src["spKeywords"] = page
    tid = ready()
    before = op.get_ticket(tid)
    assert run(op.confirm_ticket(tid, dry_run=True))["result"]["dry_run"]
    assert not shop.writes and before == op.get_ticket(tid)
    result = run(op.confirm_ticket(tid))
    assert result["status"] == "executed" and len(pages) == 6 and len(shop.writes) == 1
    assert result["decided_by"] == "human:test-user"
    assert result["result"]["body"] == shop.writes[0][1]
    assert result["result"]["response"] == receipt(51)


def test_confirm_reject_race_and_double_click(shop):
    async def race():
        tid = (await new())["id"]
        await asyncio.gather(op.confirm_ticket(tid), op.confirm_ticket(tid),
                             op.reject_ticket(tid), return_exceptions=True)
        return tid

    tid = run(race())
    done = op.get_ticket(tid)
    assert len(shop.writes) == 1 and done["status"] == "executed"
    with pytest.raises(op._gw.LingXingError):
        run(op.reject_ticket(tid))
    blocked(tid)
    assert done == op.get_ticket(tid)


def test_reject_during_read_wins(shop, monkeypatch):
    tid = ready()
    read = op._current_value

    async def reject(intent):
        await op.reject_ticket(tid)
        return await read(intent)

    monkeypatch.setattr(op, "_current_value", reject)
    blocked(tid)
    assert not shop.writes and op.get_ticket(tid)["status"] == "rejected"


def test_at_claim_gate_expired(shop, monkeypatch):
    tid = ready()
    read = op._current_value

    async def expire(intent):
        shop.cfg["active"] = False
        return await read(intent)

    monkeypatch.setattr(op, "_current_value", expire)
    blocked(tid, "开关")
    assert not shop.writes


def test_old_ticket_recent_execution_beyond_200(shop):
    tid = ready()
    other = ready()
    c = op._gw.connect()
    with c:
        c.execute("UPDATE lingxing_op_ticket SET created_at='2000-01-01T00:00:00+00:00' WHERE id=?", (tid,))
    run(op.confirm_ticket(tid))
    with c:
        c.executemany("INSERT INTO lingxing_op_ticket (id,status,created_at,intent_json) VALUES(?,?,?,?)",
                      [(str(i), "rejected", op._now(), "{}") for i in range(201)])
    c.close()
    assert ("keyword_bid", "51") in run(optimizer._recent_touched(101))
    blocked(other)
    assert len(shop.writes) == 1


@pytest.mark.parametrize("reply", [TimeoutError(), {}, None, {"success": True}, receipt(99),
                                   receipt(51, "PENDING"), dict(receipt(51), success=False),
                                   dict(receipt(51), error_details=["conflict"])])
def test_unverified_is_not_failed_or_retried(shop, reply):
    tid, other = ready(), ready()
    shop.replies = [reply]
    blocked(tid, "待核验")
    t = op.get_ticket(tid)
    assert t["status"] == "pending_verification" and t["snapshot"]["bid"] == 1
    assert not shop.cfg["active"] and t["result"]["body"] == shop.writes[0][1]
    shop.cfg.update(active=True, lingxing_cooldown_days=0)
    blocked(tid)
    blocked(other)
    assert len(shop.writes) == 1


def test_interrupted_after_submission(shop):
    tid = ready()
    shop.replies = [asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        run(op.confirm_ticket(tid))
    op._gw.init_db()
    assert op.get_ticket(tid)["status"] == "pending_verification"
    blocked(tid)
    assert len(shop.writes) == 1


@pytest.mark.parametrize("second, status", [(TimeoutError(), "pending_verification"),
                                             (receipt(52, "entityStateError"), "failed")])
def test_batch_manual_per_ticket(shop, second, status):
    a, b, c = (ready(target_id=str(i)) for i in (51, 52, 53))
    shop.replies = [receipt(51), second]
    response = run(op.batch_tickets_action("confirm", [a, a, b, c]))
    assert [r["status"] for r in response["results"]] == ["executed", status, "not_executed"]
    assert (response["done"], response["total"], len(shop.writes)) == (1, 3, 2)
    assert op.get_ticket(c)["status"] == "awaiting_human"
    assert op.get_ticket(a)["decided_by"] == "human-batch:test-user"


def test_limit_and_actor(shop):
    with pytest.raises(op._gw.LingXingError):
        run(op.batch_tickets_action("confirm", list(map(str, range(51)))))
    tid = ready()
    token = security.current_user.set(None)
    try:
        with pytest.raises(op._gw.LingXingError):
            run(op.batch_tickets_action("confirm", [tid]))
    finally:
        token.var.reset(token)
    assert not shop.writes


def test_rollback_only_changed_fields_and_keep_receipt(shop):
    tid = ready()
    done = run(op.confirm_ticket(tid))
    shop.src["spKeywords"][0].update(bid=.9, state="paused")
    back = run(op.rollback_ticket(tid))
    assert back["status"] == "rolled_back"
    assert back["result"]["prev"] == done["result"]
    assert shop.writes[-1][1]["keywords"] == [dict(keywordId=51, isBaseValue=0, bid=1.)]
    with pytest.raises(op._gw.LingXingError):
        run(op.rollback_ticket(tid))
    assert len(shop.writes) == 2


def test_rollback_after_external_change(shop):
    tid = ready()
    done = run(op.confirm_ticket(tid))
    shop.src["spKeywords"][0]["bid"] = .8
    with pytest.raises(op._gw.LingXingError, match="变化"):
        run(op.rollback_ticket(tid))
    assert op.get_ticket(tid) == done and len(shop.writes) == 1


def test_negative_scope_and_archive(shop):
    opts = dict(op_type="negate_keyword", campaign_id="10", ad_group_id="80",
                keyword_text="Demo", match_type="negativeExact")
    target = dict(targetId="123", campaignId="10", adGroupId="80", targetType="KEYWORD",
                  targetLevel="AD_GROUP", state="ENABLED")
    shop.replies = [
        dict(code=0, request_id="one", data=dict(success=[dict(index=0, target=target)], error=[])),
        dict(code=0, request_id="two", data=dict(successTargets=[dict(target, state="ARCHIVED")],
                                                 errors=[], notExistTargetIds=[]))]
    tid = ready(**opts)
    assert run(op.confirm_ticket(tid))["result"]["created_id"] == "123"
    shop.src["spNegativeTargetsOrKeywords"] = [dict(profile_id=2, campaign_id=10, ad_group_id=80,
        target_id=123, negative_text="demo", negative_match_type="negativeExact", state="enabled")]
    assert run(op.rollback_ticket(tid))["status"] == "rolled_back"
    assert shop.writes[1][1] == {"sid": 101, "targetIds": ["123"]}
    assert run(new(**opts))["status"] == "guardrail_blocked"
    assert run(new(**dict(opts, ad_group_id=None, opt={"lever": "否词"})))["status"] == "guardrail_blocked"
    shop.src["spAdGroups"].append(dict(shop.src["spAdGroups"][0], ad_group_id=81))
    ready(**dict(opts, ad_group_id="81"))


@pytest.mark.parametrize("kind, target, value", [("campaign_budget", "10", 9),
                                                  ("target_bid", "70", .9), ("adgroup_bid", "80", .9)])
def test_modify_supported_types(shop, kind, target, value):
    tid = ready(op_type=kind, target_id=target, new_value=value)
    assert run(op.confirm_ticket(tid))["status"] == "executed" and len(shop.writes) == 1


def test_board_optional_scope_and_budget_rollback(shop):
    from app.routers.cockpit import AdjustBody
    payload = AdjustBody(sid=101, target_id="10", cur_value=10, new_value=9)
    tid = ready(**payload.model_dump())
    run(op.confirm_ticket(tid))
    assert shop.writes[0][1]["campaigns"][0]["budget"]["budget"] == 9
    shop.src["spCampaigns"][0]["daily_budget"] = 9
    assert run(op.rollback_ticket(tid))["status"] == "rolled_back"
    assert shop.writes[1][1]["campaigns"][0]["budget"]["budget"] == 10


def test_rollback_rejected_keeps_original_cooldown(shop):
    tid = ready()
    done = run(op.confirm_ticket(tid))
    shop.src["spKeywords"][0]["bid"] = .9
    shop.replies = [receipt(51, "REJECTED")]
    with pytest.raises(op._gw.LingXingError):
        run(op.rollback_ticket(tid))
    t = op.get_ticket(tid)
    assert t["status"] == "rollback_failed" and t["result"]["prev"] == done["result"]
    assert ("keyword_bid", "51") in run(optimizer._recent_touched(101))
    assert len(shop.writes) == 2


def test_add_positive_and_no_rollback(shop):
    opts = dict(op_type="add_keyword", campaign_id="10", ad_group_id="80",
                keyword_text="Example", match_type="EXACT", bid=1)
    target = dict(targetId="123", campaignId="10", adGroupId="80", targetType="KEYWORD",
                  targetLevel="AD_GROUP", state="ENABLED")
    shop.replies = [dict(code=0, request_id="one", data=dict(success=[dict(index=0, target=target)], error=[]))]
    tid = ready(**opts)
    assert not run(op.confirm_ticket(tid))["can_rollback"]
    with pytest.raises(op._gw.LingXingError):
        run(op.rollback_ticket(tid))
    assert len(shop.writes) == 1


def test_legacy_incomplete_review_not_actionable(shop):
    tid = ready(new_value=1.1)
    c = op._gw.connect()
    with c:
        c.execute("UPDATE lingxing_op_ticket SET reviews_json=?,result_json='[]' WHERE id=?",
                  (json.dumps(dict(approved=True, reviews=[{"approve": True}])), tid))
    c.close()
    first = op.list_tickets()[0]
    assert first["review_label"] == "复核记录不足"
    shop.src["spCampaignReports"] = []
    html = run(report.build_report_html(tid))
    assert "复核记录不足" in html and "全部通过" not in html
    blocked(tid, "复核")
    assert not shop.writes


def test_actor_permissions_and_preview_batch(shop):
    a, b = ready(), ready(target_id="52")
    token = security.current_user.set(dict(id="staff", role="member"))
    try:
        with pytest.raises(op._gw.LingXingError):
            run(op.batch_tickets_action("confirm", [a, b]))
    finally:
        token.var.reset(token)
    for who in ["agent", "automation:neg_cleanup"]:
        with pytest.raises(op._gw.LingXingError):
            run(op.confirm_ticket(a, who))
    result = run(op.batch_tickets_action("confirm", [a, b], dry_run=True))
    assert result["done"] == 0 and all(r["status"] == "preview" for r in result["results"])
    assert all(op.get_ticket(t)["status"] == "awaiting_human" for t in [a, b])
    assert not shop.writes


def test_scope_revoked_or_fast_path_disabled(shop):
    a, b = ready(), ready(target_id="52")
    shop.cfg["lingxing_scope_stores"] = "201"
    blocked(a, "白名单")
    shop.cfg.update(lingxing_scope_stores="101", lingxing_fast_lane_enabled=False)
    blocked(b, "免复核")
    assert not shop.writes


def test_expiry_during_gateway_queue(shop, monkeypatch):
    gw = op._gw
    attempts = []

    async def wait():
        shop.cfg["active"] = False

    async def transport(*args, **kw):
        attempts.append(1)

    monkeypatch.setattr(gw, "_openapi_limiter_for", lambda acct: SimpleNamespace(acquire=wait))
    monkeypatch.setattr(gw._openapi, "call", transport)
    monkeypatch.setattr(gw, "_audit", lambda *args: None)
    with pytest.raises(gw.WriteNotSent):
        run(gw._call_one("putSpKeyword", {}, "POST", "operate", "write", SimpleNamespace(id="main")))
    assert not attempts


def test_contradictory_receipt_preserved_for_verification(shop):
    tid = ready()
    reply = receipt(51)
    reply["data"]["apiResult"][0]["adGroupId"] = "99"
    shop.replies = [reply]
    blocked(tid, "待核验")
    t = op.get_ticket(tid)
    assert t["status"] == "pending_verification" and t["result"]["response"] == reply


def test_status_only_and_no_change(shop):
    tid = ready(new_value=None, new_state="paused")
    run(op.confirm_ticket(tid))
    assert shop.writes[-1][1]["keywords"][0] == {"keywordId": 51, "isBaseValue": 0, "state": "paused"}
    shop.src["spKeywords"][0].update(state="paused", bid=.75)
    run(op.rollback_ticket(tid))
    assert shop.writes[-1][1]["keywords"][0] == {"keywordId": 51, "isBaseValue": 0, "state": "enabled"}


async def assistant():
    from app.services import seller_os_tools
    return await seller_os_tools._lingxing_operate(dict(op_type="keyword_bid", sid=101, target_id="51", value=.9))


def test_assistant_waits_for_review_and_does_not_resubmit(shop):
    shop.cfg.update(lingxing_operate_require_human=False)
    reply = run(assistant())
    assert reply["status"] == "executed" and reply["executed"] and reply["decided_by"] == "agent"
    assert len(reply["reviews"]["reviews"]) == 3
    blocked(reply["id"])
    assert len(shop.writes) == 1


@pytest.mark.parametrize("case", ["manual", "off", "expired", "revoked", "denied", "timeout", "cancel"])
def test_assistant_never_submits_later(shop, monkeypatch, case):
    shop.cfg.update(lingxing_operate_require_human=case == "manual", active=case != "off", lingxing_fast_lane_enabled=False)
    review = op.review_intent
    started, resume = asyncio.Event(), asyncio.Event()

    async def delayed(intent):
        started.set()
        await resume.wait()
        if case == "expired":
            shop.cfg["active"] = False
        if case == "revoked":
            shop.cfg["lingxing_operate_require_human"] = True
        if case == "denied":
            return dict(approved=False)
        return await review(intent)

    monkeypatch.setattr(op, "review_intent", delayed)
    if case == "timeout":
        monkeypatch.setattr(op, "_REVIEW_WAIT_SECONDS", .01)

    async def scenario():
        task = asyncio.create_task(assistant())
        await asyncio.wait_for(started.wait(), 2)
        assert not shop.writes
        running = list(op._reviews_in_progress.values())
        if case == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        if case in ("manual", "off", "timeout"):
            assert not (await asyncio.wait_for(task, 1))["executed"]
            shop.cfg.update(active=True, lingxing_operate_require_human=False)
        resume.set()
        await asyncio.gather(*running)
        if case != "cancel":
            assert not (await task)["executed"]

    run(scenario())
    assert not shop.writes and not op._reviews_in_progress


def test_preview_with_switch_off_is_read_only(shop):
    tid = ready()
    original = op.get_ticket(tid)
    shop.cfg["active"] = False
    preview = run(op.confirm_ticket(tid, dry_run=True))
    assert preview["result"]["dry_run"] and preview["result"]["body"]["keywords"][0]["bid"] == .9
    batch = run(op.batch_tickets_action("confirm", [tid], dry_run=True))
    assert batch["results"][0]["status"] == "preview"
    blocked(tid, "开关")
    token = security.current_user.set(None)
    try:
        with pytest.raises(op._gw.LingXingError):
            run(op.confirm_ticket(tid, dry_run=True))
    finally:
        token.var.reset(token)
    shop.src["spKeywords"][0]["bid"] = .5
    with pytest.raises(op._gw.LingXingError):
        run(op.confirm_ticket(tid, dry_run=True))
    assert op.get_ticket(tid) == original and not shop.writes and not shop.cfg["active"]


@pytest.mark.parametrize("rollback", [False, True])
@pytest.mark.parametrize("outcome", ["applied", "not_applied"])
def test_manual_verification_preserves_receipt_without_resend(shop, rollback, outcome):
    tid = ready()
    if rollback:
        run(op.confirm_ticket(tid))
        shop.src["spKeywords"][0]["bid"] = .9
    shop.replies = [TimeoutError()]
    with pytest.raises(op._gw.LingXingError):
        run((op.rollback_ticket if rollback else op.confirm_ticket)(tid))
    before = op.get_ticket(tid)
    proof = dict(updated_at=before["updated_at"], outcome=outcome, evidence="操作日志 #721 <test>", actor="fake")
    final = run(op.verify_ticket(tid, proof))
    assert final == op.get_ticket(tid) and final["status"] == "verified_" + outcome
    assert final["snapshot"] == before["snapshot"] and final["decided_by"] == before["decided_by"]
    assert not final["can_rollback"] and not final["error"]
    result = dict(final["result"])
    verification = result.pop("verification")
    assert result == before["result"] and verification["original_error"] == before["error"]
    assert verification["actor"] == "human:test-user" and verification["verified_at"]
    assert bool(op._recently_touched_sync(101, 7)) == (rollback or outcome == "applied")
    assert not op._recently_touched_sync(101, 0)
    shop.src["spCampaignReports"] = []
    html = run(report.build_report_html(tid))
    assert final["status_label"] in html and "#721 &lt;test&gt;" in html and "<test>" not in html
    with pytest.raises(op._gw.LingXingError):
        run(op.verify_ticket(tid, proof))
    blocked(tid)
    assert len(shop.writes) == 1 + rollback and not shop.cfg["active"]


def test_verification_requires_pending_admin_fresh_record_and_evidence(shop):
    tid = ready()
    proof = dict(updated_at=op.get_ticket(tid)["updated_at"], outcome="applied", evidence="日志编号 721")
    with pytest.raises(op._gw.LingXingError):
        run(op.verify_ticket(tid, proof))
    shop.replies = [TimeoutError()]
    blocked(tid)
    t = op.get_ticket(tid)
    valid = dict(proof, updated_at=t["updated_at"])
    for bad in [proof, dict(valid, evidence="  "), dict(valid, outcome="unknown"), dict(valid, evidence="a"*501)]:
        with pytest.raises(op._gw.LingXingError):
            run(op.verify_ticket(tid, bad))
    token = security.current_user.set({"role": "user", "id": 2})
    try:
        with pytest.raises(op._gw.LingXingError):
            run(op.verify_ticket(tid, valid))
    finally:
        token.var.reset(token)
    assert t == op.get_ticket(tid) and len(shop.writes) == 1


def test_verification_cannot_race_submission(shop, monkeypatch):
    tid = ready()

    async def write(*args, **kwargs):
        proof = dict(updated_at=op.get_ticket(tid)["updated_at"], outcome="not_applied", evidence="日志编号 721")
        with pytest.raises(op._gw.LingXingError, match="正在处理"):
            await op.verify_ticket(tid, proof)
        return receipt(51)

    monkeypatch.setattr(op._gw, "call_openapi", write)
    assert run(op.confirm_ticket(tid))["status"] == "executed"


def test_legacy_pending_not_hidden_by_recent_tickets(shop):
    tid = ready()
    t = op.get_ticket(tid)
    t.update(status="executing")
    op._save(t, "awaiting_human")
    ready(target_id="52")
    assert tid in {r["id"] for r in op.list_tickets(limit=1)}
    proof = dict(updated_at=t["updated_at"], outcome="applied", evidence="日志编号 721")
    assert run(op.verify_ticket(tid, proof))["status"] == "verified_applied"
    assert not shop.writes
