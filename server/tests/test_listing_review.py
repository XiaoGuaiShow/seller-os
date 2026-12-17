"""Real listing jobs, isolated SQLite/fixtures. No accounts, remote data, model calls or business writes."""
import asyncio
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.core.errors import ServiceError
from app.services.listing import common, jobs, projects, review, scrape


def test_record_creation_is_not_a_read_only_or_scheduled_action():
    from app.services.capabilities import policy, table

    route = "/api/listing/projects/{project_id}/reviews"
    create = table.NOTES["POST", route]
    assert table.NOTES["GET", route].risk == "R0"
    assert policy.decide(create.risk, "none") == policy.DENY
    assert policy.decide(create.risk, "scheduled") == policy.DENY
    assert policy.decide(create.risk, "remote") == policy.ASK
    assert not review.ReviewRequest(title="Test").confirmed


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DB_PATH", tmp_path / "review.sqlite3")
    monkeypatch.setattr(common, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(projects, "IMAGES_DIR", common.IMAGES_DIR)
    # The production startup migration runs on import, before this fresh test database exists.
    with common._db() as db:
        db.execute("ALTER TABLE listing_projects ADD COLUMN copy_result TEXT")
    pid = asyncio.run(projects.create_project(projects.CreateProjectReq(asin="B0TEST0001")))["id"]
    common.update_project(pid, scrape_data=json.dumps({
        "title": "EX-123 50A", "bullets": ["50A"], "scrape_source": "native",
        "selected_asin": "B0TEST0001", "captured_at": 110,
    }), copy_result='{"titles":["existing"]}')
    proof = tmp_path / "proof.md"
    proof.write_text("证据指引", encoding="utf-8")
    monkeypatch.setattr(review.skill_repo, "_safe_path", lambda *a: proof)
    monkeypatch.setattr(review.skill_repo, "get_skill", lambda name: SimpleNamespace(content_body=name))
    monkeypatch.setattr(review.company_evidence, "attach", lambda p, q: p.update(system="企业规则"))
    monkeypatch.setattr(review.vision_router, "tier", lambda: 1)
    return pid


def req(**kwargs):
    return review.ReviewRequest(**{"title": "EX-123 50A", "bullets": ["50A"], "model": "EX-123",
                                  "confirmed": True, "store": "A", "msku": "MY-SKU", "pack": "1", **kwargs})


def evidence(model, original):
    assert model == "EX-123"
    data = {"型号": model, "资料卡": "https://github.com/test/card", "资料卡正文": "蓝色 30A"}
    if original:
        data.update(原件="https://github.com/test/spec.pdf", 实际提取页=[{"页码": 1, "文字": "额定 30A"}])
    return data


def issue(**kw):
    return {"status": "确认错误", "locations": ["标题"], "problem": "电流不符",
            "quote": "30A", "change": "改为 30A", **kw}


def finish(pid, payload):
    async def run():
        job = await review.start(pid, payload)
        await jobs._TASKS[job["id"]]
        return jobs.get_job(job["id"])
    return asyncio.run(run())


def test_exact_source_and_retained_report(project, monkeypatch):
    before = dict(common.project_row(project))
    monkeypatch.setattr(review.product_evidence, "lookup_model", evidence)

    async def ask(prompt, uri):
        assert not uri and all(x in prompt for x in ("额定 30A", "企业规则", "证据指引", "/skills/listing-audit"))
        return json.dumps({"issues": [issue(page=1), issue(page=1, locations=["五点1"])]}), False
    monkeypatch.setattr(review, "_ask", ask)
    result = finish(project, req(original="规格书 第 1 页"))
    assert result["status"] == "done"
    assert result["params"]["source"] == "native" and result["params"]["captured_at"] == 110
    finding, = result["result"]["issues"]
    assert finding["locations"] == ["标题", "五点1"] and finding["status"] == "确认错误"
    assert result["result"]["pages"] == [1]
    assert dict(common.project_row(project)) == before
    common.update_project(project, scrape_data='{"title":"other"}', copy_result="{}")
    with common._db() as db:
        db.executemany("INSERT INTO listing_jobs(id,project_id,kind,created_at) VALUES (?,?,'scrape',?)",
                       [(str(i), project, result["created_at"] + i + 1) for i in range(25)])
    assert review.history(project, 0)["items"] == [result]
    assert not review.history("wrong", 0)["items"]


@pytest.mark.parametrize("kwargs", [{"confirmed": False}, {"observed_asin": "B0TEST0002"},
                                    {"observed_model": "EX-123W"}, {"msku": ""}])
def test_unknown_identity_never_fetches_another_card(project, kwargs, monkeypatch):
    monkeypatch.setattr(review.product_evidence, "lookup_model", lambda *a: pytest.fail("wrong identity"))
    async def ask(prompt, uri):
        assert not uri and '"资料": {}' in prompt
        return json.dumps({"issues": [issue()]}), False
    monkeypatch.setattr(review, "_ask", ask)
    data = finish(project, req(**kwargs))
    assert data["params"]["identity_gaps"] and data["result"]["issues"][0]["status"] == "待核对"


def test_page_identity_cannot_be_overridden(project):
    data = scrape._parse_amazon_html('<input value="B0TEST0002" id="ASIN">'
                                     '<link rel="canonical" href="https://www.amazon.com/dp/B0TEST0003">')
    common.update_project(project, scrape_data=json.dumps(data))
    shot = review._snapshot(project, req(observed_asin="B0TEST0001"))
    assert len(shot["identity_gaps"]) == 2


@pytest.mark.parametrize("changes,claim", [
    ({"title": "UL certified"}, issue()), ({}, issue(page=3)), ({}, issue(quote="not on card")),
    ({"original": "规格书 第 1 页"}, issue(page=0)), ({"pack": ""}, issue(problem="数量不符")),
])
def test_unsupported_claims_stay_open(project, changes, claim):
    shot = review._snapshot(project, req(**changes))
    report = review.Report(issues=[claim])
    got, = review._validate(report, shot, {"标题": shot["title"]}, evidence("EX-123", "spec"), False)
    assert got["status"] == "待核对" and got["change"] != claim["change"]


@pytest.mark.parametrize("tier,seen", [(1, True), (3, False), (1, False)])
def test_only_actually_seen_image_is_evidence(project, monkeypatch, tier, seen):
    buf = io.BytesIO()
    Image.new("RGB", (64, 70), "red").save(buf, "PNG")
    upload = projects.upload_product_image(project, "red.png", buf.getvalue())
    monkeypatch.setattr(review.product_evidence, "lookup_model", evidence)
    monkeypatch.setattr(review.vision_router, "tier", lambda: tier)
    async def ask(prompt, uri):
        assert bool(uri) == (tier == 1)
        if uri:
            assert "company/amazon-listing-audit" in prompt and uri.startswith("data:image/png;base64,")
        return json.dumps({"issues": [issue(locations=["主图"], problem="颜色不符", quote="蓝色",
                                            change="换回蓝色", region="主图中央", image_subject="商品")],
                           "image_observation": "红色"}), seen
    monkeypatch.setattr(review, "_ask", ask)
    job = finish(project, req(image=upload["url"]))
    projects.delete_uploaded_image(project, upload["filename"])
    r = job["result"]
    assert projects.project_image_path(project, r["image"]["url"].split("/")[-1]).read_bytes() == buf.getvalue()
    assert ("主图" in r["checked"]) == seen and bool(r["issues"]) == seen
    if seen:
        assert r["issues"][0]["status"] == "确认错误" and r["issues"][0]["region"] == "主图中央"
    else:
        assert not r["observation"] and any("主图" in g for g in r["gaps"])


def test_failed_model_and_untrusted_image_are_not_success(project, monkeypatch):
    monkeypatch.setattr(review.product_evidence, "lookup_model", evidence)
    async def ask(*args):
        return "{}", False
    monkeypatch.setattr(review, "_ask", ask)
    assert finish(project, req())["status"] == "failed"
    for image in ("http://localhost/image.png", "/api/listing/images/other/f.png"):
        assert finish(project, req(image=image))["status"] == "failed"
    with pytest.raises(ServiceError):
        finish(project, req(title="", bullets=[]))


@pytest.mark.parametrize("subject", ["道具", "不清楚"])
def test_ambiguous_objects_do_not_prove_pack_count(project, subject):
    original = review._snapshot(project, req())
    finding = issue(locations=["主图"], problem="两件装", quote="蓝色",
                    change="改数量", region="右下角", image_subject=subject)
    got, = review._validate(review.Report(issues=[finding]), original, {}, evidence("EX-123", ""), True)
    assert got["status"] == "待核对" and "道具" in got["change"]


@pytest.mark.parametrize("observed,seen", [(1, True), (3, False), (None, False)])
def test_observed_vision_is_required(monkeypatch, observed, seen):
    async def see(req, meta):
        assert req.images == ["data:image/png;base64,AAAA"]
        if observed:
            meta["tier"] = observed
        yield "answer"
    backend = SimpleNamespace(see=see, capabilities=lambda: SimpleNamespace(vision_chain=True))
    monkeypatch.setattr(review.registry, "current", lambda: backend)
    assert asyncio.run(review._ask("prompt", "data:image/png;base64,AAAA")) == ("answer", seen)
