"""按资料卡中同一条销售关联核对完整货号。检索别名只用于找候选卡。"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from urllib.parse import unquote

# 例如 DEMO 12-30XR-KIT。只把字母前缀与数字开头、含字母的多段货号连读，
# 不吞掉相邻的字段标签、ASIN、日期或普通单词。空格由 normalize 统一。
_SPACED_PREFIX = r"(?!(?:msku|asin|sid) )[a-z]+ (?=[0-9-]*[a-z])\d+-[a-z0-9]+-"
_CODE = rf"(?:{_SPACED_PREFIX})?[a-z0-9][a-z0-9_+-]*(?:\.[a-z0-9_+-]+)*"
_TOKEN = re.compile(r"(?<![a-z0-9_+.-])" + _CODE + r"(?![a-z0-9_+-])")
_LABEL = re.compile(r"(?<![a-z0-9_-])(msku|asin)(?![a-z0-9_-])")
_FIELD = re.compile(_LABEL.pattern + r"\s*(?:为|是|[:=#])?\s*(" + _CODE + ")")
_SECTION = re.compile(r"^## 销售货号关联\s*$(.*?)(?=^## |\Z)", re.M | re.S)
_COLUMNS = ("公司简称", "领星店铺", "站点", "店铺 SID", "MSKU", "ASIN", "领星本地 SKU")
_MARKETS = {"美国": "us", "加拿大": "ca", "墨西哥": "mx", "美站": "us", "加站": "ca", "墨站": "mx",
            "英国": "uk", "德国": "de", "日本": "jp", "法国": "fr", "意大利": "it", "西班牙": "es"}


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def has_sales_hint(question: str) -> bool:
    """带字段名的查询和直接粘贴的分段货号都走销售关联校验。"""
    return bool(_FIELD.search(question)) or any(" " in m[0] for m in _TOKEN.finditer(question))


def has_code(question: str) -> bool:
    """宽泛问法须带货号，避免把销售天数或软件版本当成产品。"""
    return any(t.startswith("amzn.gr.") or ("." not in t and re.search("[a-z]", t) and re.search(r"\d", t))
               for t in _TOKEN.findall(question))


def _codes(question: str, rows: list[dict]):
    tokens = set(_TOKEN.findall(question))
    fields = _FIELD.findall(question)
    keys = {value for _, value in fields}
    # 普通品名不参与匹配。另一个疑似货号即使没有登记也不能被忽略。
    aliases = {normalize(n) for row in rows for n in row.get("names", ())}
    keys.update(t for t in tokens & aliases if re.search(r"\d|-", t))
    # 未登记的完整货号也要参与同一行校验，不能退回仅凭 ASIN 命中。
    keys.update(t for t in tokens if " " in t or t.startswith("amzn.gr.") or re.fullmatch(r"b0[a-z0-9]{8}", t))
    if keys:
        keys.update(t for t in tokens if re.fullmatch(r"b0[a-z0-9]+|[a-z][a-z0-9_]*-(?:[a-z0-9]+-)+[a-z0-9]+", t)
                    and re.search(r"\d", t))
    return keys, fields


def _scope(question: str):
    # 店名中的「北美站」不能当作「美站」。
    market_text = question.replace("北美站", "")
    markets = {code for word, code in _MARKETS.items() if word in market_text}
    markets.update(set(_TOKEN.findall(market_text)).intersection(_MARKETS.values()))
    markets.update(re.findall(r"站点\s*[:=]?\s*([a-z]{2})\b", market_text, re.ASCII))
    markets.update(re.findall(r"(?<![a-z0-9_-])([a-z]{2})站", market_text))
    sids = set(re.findall(r"(?:\bsid|店铺\s*(?:sid|id|编号))\s*[:=#]?\s*(\d+)", question, re.ASCII))
    stores = set(re.findall(r"(?:店铺|店名|公司)(?:\s*[:=]\s*|\s+)(?!(?:sid|id|编号)\b)([^\s,，。；;]+)",
                            question, re.ASCII))
    # 完整店名也可能来自当前候选卡以外的店铺，不能静默忽略。
    stores.update(re.findall(r"(?:^|[\s,，])([一-鿿][一-鿿a-z0-9]*-[a-z]{2})(?![a-z0-9_-])", question))
    return markets, sids, stores


def card_body(text: str) -> str:
    """模型只接收核验后的销售行。按型号直接查询也不能捎带其他店铺信息。"""
    if "## 销售货号关联" not in text:
        return text
    return re.sub(r"^\|\s*检索别名\s*\|.*\n?", "", _SECTION.sub("", text), flags=re.M).strip()


def _records(section: str):
    lines = [tuple(s.strip() for s in line.strip("|").split("|"))
             for line in section.splitlines() if line.startswith("|")]
    if not lines or lines[0] != _COLUMNS:
        return
    for line in lines[2:]:
        if line == _COLUMNS:
            break
        if len(line) == len(_COLUMNS) and all(line):
            yield line


def _sales_rows(body: str):
    """混售卡用「### 单售」「### 套装」分表。未分组的旧表仍按原部件关系校验。"""
    for block in re.split(r"(?=^### )", body, flags=re.M):
        kind = ""
        if block.startswith("### "):
            heading, _, block = block.partition("\n")
            kind = heading[4:].strip()
            if kind not in ("单售", "套装"):
                continue
        for record in _records(block):
            yield record, kind


def resolve(rows, question, identifiers, read_cards):
    """返回本次可用的关联、部件和卡片。没有销售货号时交回原型号流程。"""
    keys, fields = _codes(question, rows)
    if not keys:
        return None
    if not fields and identifiers and keys <= {normalize(k) for r in identifiers for k in r["identifiers"]}:
        return None
    candidates = [r for r in rows if keys <= {normalize(n) for n in r.get("names", ())}]
    if not candidates:
        return {"待确认": "没有找到同时对应这些编号的销售记录，请核对完整 MSKU 或 ASIN。"}
    markets, sids, stores = _scope(question)
    cards, peers, roles = {}, {}, {}
    groups = defaultdict(set)
    contents = read_cards(candidates)
    for row in candidates:
        model = row["model"]
        card = contents[row["card"]]
        section = _SECTION.search(card)
        if not section:
            continue
        body = section[1]
        role = re.search(r"本卡对应(公头|母头)\s*([^\s，。,]+)", body)
        if role and normalize(role[2]) != normalize(model):
            return {"待确认": "部件标注与资料卡型号不一致，请核对。"}
        roles[model] = role[1] if role else ""
        peers[model] = {unquote(m) for m in re.findall(r"\]\(\.\./([^/]+)/README\.md\)", body)}
        cards[model] = (row, card)
        for record, kind in _sales_rows(body):
            _, store, site, sid, msku, asin, _ = map(normalize, record)
            if store in question:
                stores.add(store)
            if not keys <= {msku, asin} or any(v != (msku if k == "msku" else asin) for k, v in fields):
                continue
            if not markets <= {site} or not sids <= {sid}:
                continue
            groups[record].add((model, kind))
    if stores:
        groups = {row: members for row, members in groups.items()
                  if stores <= {normalize(row[0]), normalize(row[1]), row[3]}}
    if not groups:
        return {"待确认": "货号与店铺、站点或资料卡关联不一致，请核对店铺和销售编号。"}
    variants = {frozenset(m for m, _ in group) for group in groups.values()}
    if len(variants) != 1:
        return {"待确认": "同一编号对应不同部件组合，请补充店铺、站点或 MSKU。"}
    models = variants.pop()
    for group in groups.values():
        kinds = {kind for _, kind in group}
        # 只有明确标为单售且唯一的记录才可以不查配套关系。缺一条套装记录不能当成单售。
        if "单售" in kinds:
            if len(group) != 1:
                return {"待确认": "同一货号的单售与部件记录冲突，请核对销售关联。"}
            continue
        if ("套装" in kinds and len(models) < 2) or any(
                peers[m] != models - {m} or (roles[m] and not peers[m]) for m in models):
            return {"待确认": "缺少相互对应的部件卡或同一条销售记录，暂不能确认完整组合。"}
    if len(models) > 1 and {roles[m] for m in models} != {"公头", "母头"}:
        return {"待确认": "无法确认各部件的对应关系，请核对商品配置。"}
    requested = set(re.findall("公头|母头", question))
    target = {m for m in models if roles[m] in requested}
    if requested - {roles[m] for m in models}:
        return {"待确认": "资料未标明所问部件，请确认型号。"}
    explicit = {r["model"] for r in identifiers}
    if explicit and (not explicit <= models or (target and not explicit <= target)):
        return {"待确认": "指定的型号或部件与销售货号不一致，请核对。"}
    chosen = explicit or target or models
    return {"销售关联": [dict(zip(_COLUMNS, record)) for record in groups],
            "cards": [(cards[m][0], cards[m][1], roles[m]) for m in sorted(chosen)]}
