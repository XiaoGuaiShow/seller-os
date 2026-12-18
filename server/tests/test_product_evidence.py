"""Synthetic Git objects only. No production data, keys, GitHub calls or model traffic."""
from __future__ import annotations

import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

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
def origin(monkeypatch):
    git = SimpleNamespace(now=0, head=SHA, calls=[], batches=[], offline=False)
    monkeypatch.setattr(pe, "monotonic", lambda: git.now)
    return git


@pytest.fixture
def docs(monkeypatch, tmp_path, origin):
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
        origin.calls.append(args[0])
        if origin.offline:
            raise OSError("unreachable")
        if args[0] == "clone":
            assert f"git@github.com:{self.repo}.git" in args and "--filter=blob:none" in args
            return b""
        if args[0] == "ls-remote":
            assert args[-2:] == (f"git@github.com:{self.repo}.git", "refs/heads/main")
            return f"{origin.head}\trefs/heads/main\n".encode()
        if "fetch" in args:
            assert "--stdin" in args
            ids = kw["data"].decode().splitlines()
            assert all(sha in blobs for sha in ids)
            origin.batches.append(ids)
            return b""
        if args[0] == "rev-parse":
            return origin.head.encode()
        if args[0] == "ls-tree":
            assert args[1:4] == ("-z", origin.head, "--")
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
                 "过去 7 天店铺卖了多少件？", "调整 gpt-5.5 的参数", "report 2026-12-17", "统计过去 30 天的订单"):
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


def test_sales_pdf_filename_must_identify_one_component(sales, origin):
    files, paths, _ = sales
    query = "请读取 TEST-20-BL1 的《样本 1.pdf》第 2 页"
    assert "待确认" in _ask(query) and PDF not in paths
    first, second = map(json.loads, files[pe._INDEX].splitlines())
    first["originals"] = []
    files[pe._INDEX] = "\n".join(map(json.dumps, [first, second])).encode()
    origin.head = "a" * 40
    origin.now += 301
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


@pytest.fixture
def spaced_sales(sales):
    files, paths, other = sales
    for path in (pe._INDEX, CARD, other):
        files[path] = (files[path].replace(b"TEST-20-BL10", b"DEMO 12-50XR-KIT")
                       .replace(b"TEST-20-BL1", b"DEMO 12-30XR-KIT"))
    return paths


@pytest.mark.parametrize(("q", "sites"), [
    ("DEMO 12-30XR-KIT", ["US", "CA"]),
    ("请查一下 demo   12-30xr-kit 的资料", ["US", "CA"]),
    ("MSKU：ＤＥＭＯ　１２－３０ＸＲ－ＫＩＴ，ASIN B0TEST0001", ["US", "CA"]),
    ("SID 123 MSKU DEMO 12-30XR-KIT ASIN B0TEST0001", ["US"]),
    ("乙店-CA DEMO 12-30XR-KIT 是什么产品", ["CA"]),
    ("ASIN B0TEST0001，加拿大 DEMO 12-30XR-KIT", ["CA"]),
])
def test_spaced_msku_keeps_complete_record_and_scope(spaced_sales, q, sites):
    result = _ask(q)
    assert [(r["MSKU"], r["站点"]) for r in result["销售关联"]] == [("DEMO 12-30XR-KIT", s) for s in sites]
    assert {part["型号"] for part in result["部件资料"]} == {"EX-123", "EX-456"}


@pytest.mark.parametrize("q", [
    "SID 123 DEMO 12-50XR-KIT ASIN B0TEST0001 的资料",
    "B0TEST0010 DEMO 12-30XR-KIT",
    "SID 123 DEMO 12-99XR-KIT ASIN B0TEST0001 的资料",
    "DEMO 12-30XR-KIT-CA ASIN B0TEST0001",
    "MSKU DEMO 12-30XR-KIT ASIN B0TEST0010",
    "SID 456 MSKU DEMO 12-50XR-KIT",
    "ASIN DEMO 12-30XR-KIT",
    "MSKU DEMO_12-30XR-KIT",
    "DEMO_12-50XR-KIT ASIN B0TEST0001",
    "MSKU DEMO12-30XR-KIT",
    "DEMO 12-30XR-KIT.2 ASIN B0TEST0001",
    "MSKU DEMO 12-30XR-KIT 和 DEMO 12-50XR-KIT",
])
def test_spaced_msku_cannot_be_ignored_or_rewritten(spaced_sales, q):
    result = _ask(q)
    assert "待确认" in result and "销售关联" not in result and "示例规格" not in str(result)


def test_spaced_msku_in_console_respects_retrieval_switch(spaced_sales, monkeypatch):
    monkeypatch.setattr(company_evidence, "_snapshot", lambda: (None, None, {}))
    for enabled in (False, True):
        message = "DEMO 12-30XR-KIT"
        payload = {"message": message, "inject_retrieval": enabled, "use_tools": False}
        company_evidence.attach(payload, message)
        assert payload["message"] == message and not payload["use_tools"]
        if enabled:
            assert len(json.loads(payload["system"].splitlines()[-1])["销售关联"]) == 2
        else:
            assert not spaced_sales and "system" not in payload


@pytest.fixture
def mixed_sales(sales):
    """同一型号既可单售也可作为套装部件，表头与旧卡相同。"""
    files, paths, other = sales
    first, second = map(json.loads, files[pe._INDEX].splitlines())
    first["names"].extend(["SOLO-01", "B0ONLY0001"])
    files[pe._INDEX] = "\n".join(map(json.dumps, [first, second])).encode()
    for path in (CARD, other):
        text = files[path].decode()
        intro, table = text.split("| 公司简称", 1)
        single = ""
        if path == CARD:
            header = "| 公司简称" + "\n".join(table.splitlines()[:2])
            single = f"### 单售\n\n{header}\n| 甲 | 甲店-US | US | 123 | SOLO-01 | B0ONLY0001 | ONE |\n\n"
        files[path] = (intro + single + "### 套装\n\n| 公司简称" + table).encode()
    return files, paths, other


@pytest.mark.parametrize("q", ["SOLO-01", "甲店-US ASIN B0ONLY0001 的资料", "SID 123 MSKU SOLO-01 的公头"])
def test_single_on_pair_card_only_reads_sold_part(mixed_sales, q):
    _, paths, _ = mixed_sales
    data = _ask(q)
    part, = data["部件资料"]
    assert (part["型号"], part["部件"]) == ("EX-123", "公头")
    assert paths == [pe._INDEX, CARD]
    assert [r["MSKU"] for r in data["销售关联"]] == ["SOLO-01"]
    assert "TEST-20" not in str(data) and "乙店" not in str(data) and "母头" not in str(data)
    assert "SOLO-01" not in str(_ask("EX-123 的产品资料"))


def test_pair_on_mixed_card_still_requires_both_rows(mixed_sales, origin):
    files, _, other = mixed_sales
    data = _ask("美国站 TEST-20-BL1 的资料")
    assert [c["部件"] for c in data["部件资料"]] == ["公头", "母头"]
    assert "SOLO-01" not in str(data) and "乙店" not in str(data)
    files[other] = files[other].replace(b"LOCAL1", b"MISMATCH")
    origin.head = "a" * 40
    origin.now += 301
    assert "待确认" in _ask("美国站 TEST-20-BL1 的资料")


@pytest.mark.parametrize("q", [
    "加拿大 SOLO-01 的资料", "SOLO-01 的母头", "SOLO-01 的公头和母头",
    "SOLO-01 型号 EX-456 的资料", "MSKU SOLO-01 ASIN B0TEST0001", "MSKU SOLO-01-CA",
])
def test_mixed_card_never_borrows_another_record(mixed_sales, q):
    result = _ask(q)
    assert "待确认" in result and "示例规格" not in str(result)


def test_full_dotted_sku_keeps_prefix_and_suffix(mixed_sales):
    files, _, _ = mixed_sales
    code = "amzn.gr.SOLO-01-demo_A1B2C3D4-LN"
    for path in (pe._INDEX, CARD):
        files[path] = files[path].replace(b"SOLO-01", code.encode())
    for q in (code, f"甲店-US {code} 的资料", f"MSKU {code}"):
        assert [r["MSKU"] for r in _ask(q)["销售关联"]] == [code]
    for q in ("MSKU SOLO-01", code[:-3], f"{code}-X ASIN B0ONLY0001"):
        assert "待确认" in _ask(q)


@pytest.mark.parametrize("fault", ["wrong_kind", "both_single", "unlinked_pair", "duplicate"])
def test_conflicting_sales_sections_do_not_expose_specs(mixed_sales, fault):
    files, _, other = mixed_sales
    if fault in ("wrong_kind", "both_single"):
        for path in ([other] if fault == "wrong_kind" else [CARD, other]):
            files[path] = files[path].replace("### 套装".encode(), "### 单售".encode())
    elif fault == "unlinked_pair":
        files[pe._INDEX] = files[pe._INDEX].splitlines()[0]
        files[CARD] = b"\n".join(line for line in files[CARD].splitlines()
                                 if not line.startswith("本卡对应".encode()))
    else:
        files[CARD] = files[CARD].replace(
            b"SOLO-01 | B0ONLY0001 | ONE", b"TEST-20-BL1 | B0TEST0001 | LOCAL1")
    data = _ask("美国站 TEST-20-BL1 的资料")
    assert "待确认" in data and "示例规格" not in str(data)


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


def test_batch_only_missing_cards_and_recheck_sales(sales, origin):
    _, paths, other = sales
    first = _ask("美国站 TEST-20-BL1 是多少安？")
    assert [r["站点"] for r in first["销售关联"]] == ["US"]
    assert [len(b) for b in origin.batches] == [2]
    assert paths == [pe._INDEX, CARD, other]
    origin.calls.clear()
    origin.offline = True
    second = _ask("加拿大 B0TEST0001 母头是什么型号？")
    assert [r["站点"] for r in second["销售关联"]] == ["CA"]
    assert [c["型号"] for c in second["部件资料"]] == ["EX-456"]
    assert "甲店" not in str(second)
    assert _ask("TEST-20-BL10 的资料")["销售关联"][0]["ASIN"] == "B0TEST0010"
    assert "待确认" in _ask("TEST-20-BL1 B0TEST0010 的资料")
    assert not origin.calls


def test_fixed_expiry_and_no_stale_on_network_error(docs, origin):
    _, _, paths = docs
    first = _ask("型号 EX-123")
    origin.calls.clear()
    origin.now = 299
    assert _ask("型号 EX-123") == first and not origin.calls
    origin.now = 300
    assert _ask("型号 EX-123") == first and origin.calls == ["ls-remote"]
    origin.offline = True
    origin.now = 600
    assert "待确认" in _ask("型号 EX-123")
    assert "待确认" in _ask("型号 EX-123")
    assert paths == [pe._INDEX, CARD]
    origin.offline = False
    assert _ask("型号 EX-123") == first


def test_revision_invalidates_both_cards_and_index(sales, origin):
    files, paths, other = sales
    assert _ask("TEST-20-BL1")["部件资料"]
    origin.head = "b" * 40
    for f in (pe._INDEX, CARD, other):
        files[f] = files[f].replace(b"TEST-20-BL1", b"TEST-20-X1")
    origin.now = 301
    assert "待确认" in _ask("TEST-20-BL1")
    parts = _ask("TEST-20-X1")["部件资料"]
    assert paths.count(pe._INDEX) == 2 and paths.count(CARD) == paths.count(other) == 2
    assert all(origin.head in p["资料卡"] for p in parts)


def test_source_change_disable_and_rotation_clear_cached_evidence(docs, origin, monkeypatch, tmp_path):
    q = "型号 EX-123"
    assert _ask(q)["型号"] == "EX-123"
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_REPO", "other/catalog")
    assert "other/catalog" in _ask(q)["资料卡"]
    (tmp_path / "known_hosts").write_text("new test host")
    assert _ask(q)["型号"] == "EX-123"
    assert origin.calls.count("clone") == 3
    with monkeypatch.context() as m:
        m.delenv("SELLER_OS_PRODUCT_DOCS_REPO")
        m.delenv("SELLER_OS_PRODUCT_DOCS_SSH_DIR")
        assert pe.attach({}, q) == ""
    origin.offline = True
    assert "待确认" in _ask(q)


def test_previously_unseen_card_rechecks_commit_and_never_mixes(sales, origin):
    files, paths, other = sales
    assert _ask("型号 EX-123")["型号"] == "EX-123"
    origin.head = "c" * 40
    files[CARD] = files[CARD].replace("示例规格".encode(), b"NEW")
    parts = _ask("TEST-20-BL1")["部件资料"]
    assert "NEW" in parts[0]["资料卡正文"] and all(origin.head in c["资料卡"] for c in parts)
    assert paths == [pe._INDEX, CARD, pe._INDEX, CARD, other]


def test_pdf_not_cached_and_rechecks_version(docs, origin):
    q = "读取 EX-123 的规格书第 1 页"
    assert SHA in _ask(q)["原件"]
    origin.head = "e" * 40
    result = _ask(q)
    assert origin.head in result["原件"] and origin.head in result["资料卡"]
    assert _ask(q) == result
    assert docs[2].count(PDF) == 3 and docs[2].count(pe._INDEX) == 2


def test_concurrent_requests_share_download_not_selection(sales, origin):
    with ThreadPoolExecutor(max_workers=4) as pool:
        questions = [f"{s} TEST-20-BL1 的参数" for s in ("US", "CA", "US", "CA")]
        replies = list(pool.map(_ask, questions))
    assert [r["销售关联"][0]["站点"] for r in replies] == ["US", "CA", "US", "CA"]
    assert origin.calls.count("clone") == 1 and len(origin.batches) == 1


def test_batch_failure_never_commits_partial_cards(sales, origin, monkeypatch):
    _, paths, other = sales
    assert "待确认" in _ask("MSKU NOT-REGISTERED")
    raw = pe._Products._raw

    def corrupt_second(repo, sha):
        data = raw(repo, sha)
        return b"broken" if b"| EX-456 |" in data else data

    with monkeypatch.context() as m:
        m.setattr(pe._Products, "_raw", corrupt_second)
        assert "待确认" in _ask("TEST-20-BL1")
    assert len(_ask("TEST-20-BL1")["部件资料"]) == 2
    assert paths == [pe._INDEX, CARD, other, CARD, other]
    assert len(origin.batches) == 2


def test_bounded_cards_and_no_refetch_for_already_known_part(sales, origin, monkeypatch):
    _, paths, other = sales
    monkeypatch.setattr(pe, "_MAX_CARDS", 1)
    assert _ask("型号 EX-123")["型号"] == "EX-123"
    assert len(_ask("TEST-20-BL1")["部件资料"]) == 2
    assert _ask("型号 EX-456")["型号"] == "EX-456"
    assert paths == [pe._INDEX, CARD, other]
    assert _ask("型号 EX-123")["型号"] == "EX-123" and paths.count(CARD) == 2
    assert not origin.batches


def test_changed_version_with_broken_index_does_not_revive_old_cards(docs, origin):
    _, files, _ = docs
    assert _ask("型号 EX-123")["型号"] == "EX-123"
    origin.head = "a" * 40
    origin.now += 300
    files[pe._INDEX] = b"broken"
    assert "待确认" in _ask("型号 EX-123")
    origin.offline = True
    assert "待确认" in _ask("型号 EX-123")
