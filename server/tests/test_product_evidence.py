"""Synthetic Git objects only. No production data, keys, GitHub calls or model traffic."""
from __future__ import annotations

import hashlib
import io
import json

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services import company_evidence, product_evidence as pe

CARD = "products/EX-123/README.md"
PDF = "products/shared/样本 1.pdf"
SHA = "d" * 40


def _pdf():
    writer = PdfWriter()
    for name in ("FIRST", "SECOND"):
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 14 Tf 20 100 Td ({name}) Tj ET".encode())
        page[NameObject("/Contents")] = stream
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


@pytest.fixture
def docs(monkeypatch, tmp_path):
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_REPO", "testing/catalog")
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_SSH_DIR", str(tmp_path))
    for name in ("id_ed25519", "known_hosts"):
        (tmp_path / name).touch()
    row = {"model": "EX-123", "identifiers": ["EX-123", "0012"], "card": CARD,
           "originals": [{"kind": "规格书", "locator": "第 1–2 页", "sources": [{"path": PDF}]}]}
    other = {"model": "EX-123W", "identifiers": ["EX-123W"], "card": "products/EX-123W/README.md"}
    files = {CARD: "| 型号 | EX-123 |\n示例规格".encode(), PDF: _pdf()}
    paths, blobs = [], {}

    def fake_git(self, *args, **kw):
        assert self.repo == "testing/catalog"
        if args[0] == "clone":
            assert "git@github.com:testing/catalog.git" in args and "--filter=blob:none" in args
            return b""
        if args[0] == "rev-parse":
            return SHA.encode()
        if args[0] == "ls-tree":
            assert args[1:4] == ("-z", SHA, "--")
            path = args[4].removeprefix(":(literal)")
            paths.append(path)
            files.setdefault(pe._INDEX, "\n".join(map(json.dumps, [row, other])).encode())
            data = files[path]
            sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            blobs[sha] = data
            return f"100644 blob {sha}\t{path}\0".encode()
        assert args[:2] == ("cat-file", "blob")
        return blobs[args[2]]

    monkeypatch.setattr(pe._Products, "_git", fake_git)
    return row, files, paths


def _ask(q):
    payload = {"system": "已有指令", "message": q, "use_tools": False}
    pe.attach(payload, q)
    assert payload["system"].startswith("已有指令") and payload["message"] == q and not payload["use_tools"]
    return json.loads(payload["system"].splitlines()[-1])


@pytest.mark.parametrize("q", ["帮我审核 ex-123 的 Listing", "型号：ＥＸ－１２３", "产品型号 0012 的参数",
                               "EX-123 是什么？", "帮我看看0012", "请查一下 EX-123"])
def test_exact_identifier_card_only(docs, q):
    data = _ask(q)
    assert data["型号"] == "EX-123" and "示例规格" in data["资料卡正文"]
    assert data["资料卡"] == f"https://github.com/testing/catalog/blob/{SHA}/{CARD}"
    assert docs[2] == [pe._INDEX, CARD] and "实际提取页" not in data


@pytest.mark.parametrize("q", ["型号 EX-123-X", "请查型号 EX-1234", "请查型号 ZZ-001，参考 EX-123",
                               "EX-123、EX-123W 的产品规格", "型号 SKU-EX-123", "型号 EX-123-W，别用 EX-123"])
def test_no_guessing(docs, q):
    assert "待确认" in _ask(q) and docs[2] == [pe._INDEX]


def test_missing_model_and_rule_only(docs):
    assert "待确认" in _ask("请审核某个商品的 Listing")
    assert "待确认" in _ask("帮我检查这款产品的规格")
    assert not pe.attach({}, "K14 是什么？") and not pe.attach({}, "B6")
    assert docs[2] == []


def test_console_and_marketing_keep_product_data_without_company_rules(docs, monkeypatch, tmp_path):
    from app.core.errors import ServiceError
    from app.services import agent_console, skill_repo, skill_tools

    def unavailable():
        raise ServiceError(409)

    monkeypatch.setattr(company_evidence.company, "_agent", unavailable)
    q = "请核对 EX-123 的规格书原件第 2 页"
    body = agent_console.ChatBody(message=q, system="已有设定", ops_context={"board": "console"})
    data, _ = agent_console._resolve_workspace(body, "tester")
    assert "SECOND" in data["system"] and data["system"].startswith("已有设定") and data["message"] == q
    monkeypatch.setattr(skill_repo, "SKILLS_ROOT", tmp_path)
    for rel in ("references/product-evidence.md", "templates/keyword-map.md"):
        path = tmp_path / skill_tools._MARKETING / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("示例资料", encoding="utf-8")
    for skill in (skill_tools._KEYWORDS, skill_tools._COPY_AUDIT):
        data = {}
        skill_tools._prepare_marketing_task(data, skill, "技能正文", q)
        assert all(x in data["system"] for x in ("技能正文", "示例资料", "SECOND"))
        assert data["use_tools"] is False and data["approval"] == "none"


def test_original_page_and_encoded_source(docs):
    data = _ask("请实际读取 EX-123 的规格书原件第 2 页")
    assert docs[2] == [pe._INDEX, CARD, PDF]
    assert data["实际提取页"] == [{"页码": 2, "文字": "SECOND"}]
    assert data["原件"].endswith(f"{SHA}/products/shared/%E6%A0%B7%E6%9C%AC%201.pdf")
    assert len(_ask("读取 EX-123 规格书")["实际提取页"]) == 2


@pytest.mark.parametrize("request_text", ["第 3 页", "第 0 页", "第 1–6 页", "第 2–1 页", "其他.pdf", "旧样本 1.pdf"])
def test_no_fallback_to_unrequested_page(docs, request_text):
    result = _ask("EX-123 规格书原件 " + request_text)
    assert "待确认" in result and "实际提取页" not in result


def test_multiple_files_require_selection(docs):
    docs[0]["originals"].append({"kind": "规格书", "locator": "第 1 页", "sources": [{"path": "products/b.pdf"}]})
    assert "待确认" in _ask("请查 EX-123 规格书原件")
    assert docs[2] == [pe._INDEX, CARD]
    assert _ask("查 EX-123 样本 1.pdf 第 1 页")["实际提取页"][0]["文字"] == "FIRST"


@pytest.mark.parametrize("fault", ["invalid", "path", "model", "blob", "connection"])
def test_invalid_source_does_not_supply_evidence(docs, monkeypatch, fault):
    row, files, _ = docs
    if fault == "invalid":
        files[pe._INDEX] = b"not json"
    elif fault == "path":
        row["card"] = "products/../other.md"
    elif fault == "model":
        files[CARD] = b"| wrong |"
    elif fault == "blob":
        monkeypatch.setattr(pe._Products, "_raw", lambda *a: b"corrupted")
    else:
        monkeypatch.setattr(pe._Products, "head", lambda *a: (_ for _ in ()).throw(OSError("sensitive")))
    data = _ask("查 EX-123 规格书")
    assert "待确认" in data and "资料卡正文" not in data and "sensitive" not in str(data)


def test_opt_out_and_non_product_tasks_never_open_repo(docs, monkeypatch):
    monkeypatch.setattr(pe._Products, "head", lambda *a: pytest.fail("unexpected GitHub call"))
    company_evidence.attach({"inject_retrieval": False}, "EX-123 的产品资料")
    for text in ("你好", "写个 Python 脚本", "调整 gpt-5.5 参数", "看下今年的销售额", "按 ASIN 汇总最近 7 天销售额",
                 "过去 7 天店铺卖了多少件？", "调整 gpt-5.5 的参数"):
        payload = {}
        company_evidence.attach(payload, text)
        assert not payload
    monkeypatch.delenv("SELLER_OS_PRODUCT_DOCS_REPO")
    monkeypatch.delenv("SELLER_OS_PRODUCT_DOCS_SSH_DIR")
    company_evidence.attach(payload, "查 EX-123 的规格书")
    assert not payload


def test_ssh_proxy_is_opt_in_and_product_only(docs, tmp_path, monkeypatch):
    helper = tmp_path / "github-connect"
    helper.touch(mode=0o500)
    monkeypatch.delenv("SELLER_OS_PRODUCT_DOCS_SSH_PROXY", raising=False)
    assert "ProxyCommand" not in pe._Products("testing/catalog", tmp_path, ".").env["GIT_SSH_COMMAND"]
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_SSH_PROXY", "1")
    cmd = pe._Products("testing/catalog", tmp_path, ".").env["GIT_SSH_COMMAND"]
    assert f"ProxyCommand={helper}" in cmd and "StrictHostKeyChecking=yes" in cmd
    assert "ProxyCommand" not in pe.source.GitHubSSH("testing/catalog", tmp_path, ".").env["GIT_SSH_COMMAND"]
    helper.unlink()
    with pytest.raises(ValueError):
        pe._Products("testing/catalog", tmp_path, ".")


@pytest.fixture
def sales(docs):
    """One sales code can be shared by two components and by two markets."""
    row, files, paths = docs
    sales_rows = [
        "甲 | 甲店-US | US | 123 | TEST-20-BL1 | B0TEST0001 | LOCAL1",
        "乙 | 乙店-CA | CA | 456 | TEST-20-BL1 | B0TEST0001 | LOCAL2",
        "甲 | 甲店-US | US | 123 | TEST-20-BL10 | B0TEST0010 | LOCAL10",
    ]
    aliases = ["TEST-20-BL1", "B0TEST0001", "TEST-20-BL10", "B0TEST0010"]
    second = dict(row, model="EX-456", identifiers=["EX-456"], card="products/EX-456/README.md")
    for item, role, other, peer in [(row, "公头", second, "母头"), (second, "母头", row, "公头")]:
        model, partner = item["model"], other["model"]
        item["names"] = [role, *aliases]
        files[item["card"]] = (
            f"| 型号 | {model} |\n| 检索别名 | {'、'.join(aliases)} |\n\n## 销售货号关联\n\n"
            f"本卡对应{role} {model}，同一货号还关联[{peer} {partner}](../{partner}/README.md)。\n\n"
            "| 公司简称 | 领星店铺 | 站点 | 店铺 SID | MSKU | ASIN | 领星本地 SKU |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            + "".join(f"| {r} |\n" for r in sales_rows)
            + f"\n## 已核实规格\n{role}示例规格"
        ).encode()
    files[pe._INDEX] = "\n".join(map(json.dumps, [row, second])).encode()
    return files, paths, second["card"]


@pytest.mark.parametrize("q", [
    "TEST-20-BL1", "这个 ASIN B0TEST0001 是什么产品？", "test-20-bl1 是多少安？",
    "Ｂ０ＴＥＳＴ０００１ 是几安的？", "MSKU: TEST-20-BL1，ASIN: B0TEST0001",
    "B0TEST0001 是多少 A？", "TEST-20-BL1 几伏？", "TEST-20-BL1 对应什么产品？",
])
def test_sales_pair(sales, q):
    _, paths, other = sales
    data = _ask(q)
    assert paths == [pe._INDEX, CARD, other]
    assert [c["型号"] for c in data["部件资料"]] == ["EX-123", "EX-456"]
    assert all(SHA in c["资料卡"] and "示例规格" in c["资料卡正文"] for c in data["部件资料"])
    assert {r["站点"] for r in data["销售关联"]} == {"US", "CA"}
    assert "BL10" not in str(data) and "LOCAL10" not in str(data)


@pytest.mark.parametrize("scope", ["美国站", "US", "店铺 SID 123", "甲店-US", "站点：US", "店铺 甲店-US"])
def test_scope_only_sends_matching_sales_rows(sales, scope):
    data = _ask(scope + " B0TEST0001 一包几套？")
    assert len(data["销售关联"]) == 1 and data["销售关联"][0]["MSKU"] == "TEST-20-BL1"
    assert "乙店" not in str(data) and "LOCAL2" not in str(data)


def test_canadian_north_america_store_is_not_us(sales):
    files, _, other = sales
    for path in (CARD, other):
        files[path] = files[path].replace("乙店-CA".encode(), "乙店北美站-CA".encode())
    data = _ask("乙店北美站-CA 站点 CA，ASIN B0TEST0001 是什么产品？")
    assert [r["站点"] for r in data["销售关联"]] == ["CA"]


@pytest.mark.parametrize("q", [
    "TEST-20-BL100 的资料", "TEST-20-BL 的资料", "TEST-20-BL1-CA 的资料", "请核对 ASIN B0TEST000",
    "MSKU TEST-20-BL1 ASIN B0TEST0010 的资料", "TEST-20-BL1 B0TEST0010 的资料",
    "ASIN B0BAD00001，MSKU TEST-20-BL1", "ASIN TEST-20-BL1", "MSKU B0TEST0001",
    "墨西哥站 B0TEST0001 的参数", "加拿大 TEST-20-BL10 的资料", "SID 999 TEST-20-BL1 的资料",
    "店铺：错店，TEST-20-BL1 的资料", "查型号 EX-999 和 TEST-20-BL1 的资料",
    "UK B0TEST0001 的参数", "TEST-20-BL100 B0TEST0001 的规格", "TEST-20-BL1 B0TEST000 的资料",
    "甲店-US，站点 CA，TEST-20-BL1 的资料", "美国站 B0TEST0001，公头型号 EX-456 的资料",
    "丙店-US B0TEST0001 是什么产品？", "店铺 错店，TEST-20-BL1 的资料",
])
def test_sales_never_mix_records(sales, q):
    result = _ask(q)
    assert "待确认" in result and "示例规格" not in str(result)


@pytest.mark.parametrize("fault", ["missing", "missing_row", "different_sku", "different_store",
                                    "unlinked", "wrong_model", "wrong_part", "missing_alias"])
def test_no_partial_pair(sales, fault):
    files, _, other = sales
    if fault == "missing":
        del files[other]
    elif fault == "missing_alias":
        files[pe._INDEX] = files[pe._INDEX].splitlines()[0]
    else:
        old, new = {"missing_row": ("B0TEST0001", "B0WRONG001"),
                    "different_sku": ("LOCAL1", "LOCALX"), "different_store": ("甲店-US", "别店-US"),
                    "unlinked": ("../EX-123/", "../EX-124/"), "wrong_model": ("| EX-456 |", "| EX-123 |"),
                    "wrong_part": ("本卡对应母头 EX-456", "本卡对应母头 EX-123")}[fault]
        files[other] = files[other].replace(old.encode(), new.encode())
    result = _ask("美国站 B0TEST0001 的资料")
    assert "待确认" in result and "示例规格" not in str(result)


def test_part_original_and_ambiguous_pdf(sales):
    _, paths, other = sales
    data = _ask("请读取 TEST-20-BL1 的母头规格书第 2 页")
    assert data["部件资料"][0]["型号"] == "EX-456" and len(data["部件资料"]) == 1
    assert data["部件资料"][0]["实际提取页"] == [{"页码": 2, "文字": "SECOND"}]
    assert paths == [pe._INDEX, CARD, other, PDF]
    paths.clear()
    assert "待确认" in _ask("请读取 TEST-20-BL1 规格书原件第 1 页")
    assert PDF not in paths


def test_sales_pdf_filename_must_identify_one_component(sales):
    files, paths, _ = sales
    query = "请读取 TEST-20-BL1 的《样本 1.pdf》第 2 页"
    assert "待确认" in _ask(query) and PDF not in paths
    first, second = map(json.loads, files[pe._INDEX].splitlines())
    first["originals"] = []
    files[pe._INDEX] = "\n".join(map(json.dumps, [first, second])).encode()
    part, = _ask(query)["部件资料"]
    assert part["型号"] == "EX-456" and part["实际提取页"] == [{"页码": 2, "文字": "SECOND"}]


def test_same_alias_different_products_need_store(sales):
    files, _, other = sales
    for path, site in ((CARD, "US"), (other, "CA")):
        lines = files[path].decode().splitlines()
        files[path] = "\n".join(line for line in lines if not line.startswith("本卡对应")
                                 and ("LOCAL" not in line or f"| {site} |" in line)).encode()
    assert "待确认" in _ask("B0TEST0001 的资料")
    part, = _ask("加拿大 B0TEST0001 的资料")["部件资料"]
    assert part["型号"] == "EX-456"
    assert "待确认" in _ask("加拿大 B0TEST0001 的母头是什么型号？")


def test_sales_alias_matches_only_with_exact_table_record(sales):
    files, _, other = sales
    for key in (pe._INDEX, CARD, other):
        files[key] = files[key].replace(b"TEST-20-BL1", b"EXAMPLE")
    assert len(_ask("MSKU EXAMPLE")["部件资料"]) == 2
    assert "待确认" in _ask("MSKU EXAMPL")


def test_manual_sales_lookup_preserves_readonly_and_skips_timer(sales, tmp_path, monkeypatch):
    from app.services import ivyea_agent_service as agent, schedules

    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "schedules.db")
    monkeypatch.setattr(agent, "ensure_available", lambda: {"available": True})
    monkeypatch.setattr(agent, "is_loopback", lambda: False)
    seen = []

    def stream(payload):
        seen.append(payload)
        return iter([b'event: final\ndata: {"text":"ok"}\n\n'])

    monkeypatch.setattr(agent, "chat_stream", stream)
    schedules.init_db()
    task = schedules.create_task(name="test", cron="0 0 1 1 *", prompt="TEST-20-BL1 是多少安？",
                                 principal="tester", role="user", enabled=False)
    for trigger in ("manual", "cron"):
        assert schedules.run_task_now(task, trigger)["status"] == "done"
    manual, cron = seen
    assert manual["plan_mode"] and manual["approval"] == "none"
    assert "销售关联" in manual["system"] and "BL10" not in manual["system"]
    assert "销售关联" not in cron.get("system", "") and len(sales[1]) == 3


def test_model_only_does_not_include_unrelated_store_data(sales):
    data = _ask("查型号 EX-123 的规格")
    assert data["型号"] == "EX-123" and "示例规格" in str(data)
    assert "甲店" not in str(data) and "BL10" not in str(data)
