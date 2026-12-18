"""只读检查本机已同步企业知识。用 python -m tools.check_company_retrieval [题库.md]，不发模型请求。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from app.services import company_evidence as evidence, company_knowledge as company


def questions(path: Path):
    """只读题表的问法与标注，不把答案、编号或技能名作为检索提示。"""
    header = None
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip().startswith("|"):
            continue
        parts = [s.strip() for s in line.strip().strip("|").split("|")]
        if {"业务问法", "知识", "SOP"} <= set(parts):
            header = parts
            continue
        if header is None or not parts or re.fullmatch(r":?-+:?", parts[0]):
            continue
        if len(parts) != len(header):
            raise ValueError(f"题表第 {line_no} 行列数不符")
        row = dict(zip(header, parts))
        expected = (row["知识"] + " " + row["SOP"]).split()
        if expected:
            if not row["业务问法"]:
                raise ValueError(f"题表第 {line_no} 行缺少问法")
            yield line_no, row["业务问法"], expected
    if header is None:
        raise ValueError("题表需要业务问法、知识、SOP 三列")


def check(path: Path | None = None) -> dict:
    k = company._agent()
    company._check_agent(k)
    original, _, cards = company._registry(k)
    if not cards:
        raise ValueError("本机没有已同步的企业知识")
    urls = {card["source_url"]: n for n, card in cards.items()}
    if len(urls) != len(cards):
        raise ValueError("来源链接重复")

    def retrieve(query):
        payload = {}
        evidence.attach(payload, query, product_lookup=False)
        last = (payload.get("system") or "").rpartition("\n")[2]
        docs = json.loads(last) if last.startswith("[") else []
        matches = []
        for doc in docs:
            url = doc["出处"].rpartition("](")[2].removesuffix(")")
            n = urls.get(url)
            if n is None or k._hash(doc["正文"]) != cards[n]["body_hash"]:
                raise ValueError("本轮引用或正文与当前清单不一致")
            matches.append(n)
        return matches

    # 不输出正文、提问、路径或会话。失败项只记编号或题表行号。
    failures = {"number": [], "title": [], "questions": []}
    for n, card in cards.items():
        title = re.sub("^" + re.escape(n) + r"\s+", "", card["company"]["row"]["title"]).strip()
        for key, query in (("number", n), ("title", title)):
            if retrieve(query) != [n]:
                failures[key].append(n)
    scored, extras, unavailable = 0, [], []
    if path:
        for line, query, wanted in questions(path):
            if not set(wanted) <= cards.keys():
                unavailable.append(line)
                continue
            scored += 1
            got = retrieve(query)
            if not got or got[0] not in wanted or not set(wanted) <= set(got[:3]):
                failures["questions"].append(line)
            if set(got) - set(wanted):
                extras.append(line)
        if not scored:
            raise ValueError("题表没有可按当前清单验证的题目")
    if k._sources_file().read_text(encoding="utf-8") != original:
        raise ValueError("检查期间清单发生变化，丢弃本次结果")
    return {"cards": len(cards), "scored_questions": scored, "failed": failures,
            "additional_matches": extras, "unavailable_lines": unavailable}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions", type=Path, nargs="?")
    result = check(parser.parse_args().questions)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.exit(1 if any(result["failed"].values()) else 2 if result["unavailable_lines"] else 0)
