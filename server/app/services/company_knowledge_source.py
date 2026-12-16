"""Read one immutable GitHub commit. Only the server chooses the repository and paths."""
from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import quote

import httpx

from app.core import secret_env
from app.core.errors import ServiceError

PREFIX = "company."
TOPICS = {"operations": "运营", "inventory": "库存"}
SECTIONS = {"rules": "规则", "sop": "SOP"}
REPO = re.compile(r"[\w-]+/[\w.-]+", re.ASCII)
NUMBER = re.compile(r"[a-zA-Z0-9_-]{1,120}")
SHA = re.compile(r"[a-f0-9]{40}")


def ensure_editable(*ids: str | None):
    if any((value or "").strip().startswith(PREFIX) for value in ids):
        raise ServiceError(409, "企业知识为只读，请在来源仓库修订后同步。")


def configuration() -> tuple[str, str]:
    # Treat old and new deployment names as pairs. Never combine different credentials.
    prefix = "SELLER_OS_COMPANY_KB_"
    if not os.getenv(prefix + "REPO") and not secret_env.get(prefix + "TOKEN"):
        prefix = "IVYEA_OPS_COMPANY_KB_"
    repo = os.getenv(prefix + "REPO", "").strip()
    if not REPO.fullmatch(repo) or repo.split("/")[1] in {".", ".."}:
        repo = ""
    return repo, secret_env.get(prefix + "TOKEN").strip()


def _check(valid, message="GitHub 返回的知识库数据不完整，已中止同步。"):
    if not valid:
        raise ServiceError(502, message)


@contextmanager
def connect():
    repo, token = configuration()
    if not repo or not token:
        raise ServiceError(409, "请先在服务器配置知识仓库和只读凭据。")
    try:
        with httpx.Client(
            base_url=f"https://api.github.com/repos/{repo}/",
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False, timeout=12, trust_env=False,
        ) as client:
            yield GitHub(repo, client)
    except httpx.HTTPStatusError as exc:
        raise ServiceError(502, f"GitHub 读取失败（{exc.response.status_code}），请检查仓库、只读凭据及请求额度。") from None
    except httpx.HTTPError:
        raise ServiceError(502, "无法连接 GitHub，请检查网络后重新预览。") from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ServiceError(502, "知识仓库内容或返回格式异常，已中止同步。") from None


class GitHub:
    def __init__(self, repo: str, client: httpx.Client):
        self.repo = repo
        self.client = client

    def head(self) -> str:
        sha = self.client.get("branches/main").raise_for_status().json()["commit"]["sha"]
        _check(SHA.fullmatch(sha))
        return sha

    def blob(self, sha: str) -> str:
        _check(SHA.fullmatch(sha))
        res = self.client.get(f"git/blobs/{sha}", headers={"Accept": "application/vnd.github.raw+json"})
        data = res.raise_for_status().content
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        _check(digest == sha, "原文未通过 Git 文件校验，请重新预览。")
        return data.decode("utf-8-sig")

    def catalog(self, commit: str) -> dict[str, dict]:
        tree = self.client.get(f"git/trees/{commit}?recursive=1").raise_for_status().json()
        _check(tree["truncated"] is False)
        files = {x["path"]: x for x in tree["tree"] if x["type"] == "blob"}
        prefixes = tuple(f"{s}/{t}/" for s in SECTIONS for t in TOPICS)
        expected = {p for p in files if p.startswith(prefixes) and p.endswith(".md")}
        _check(0 < len(expected) <= 1000, "未找到有效的运营或库存知识清单，已停止同步。")
        _check(files["index.jsonl"]["size"] <= 8_000_000)
        index = self.blob(files["index.jsonl"]["sha"])
        rows, seen, replaced, corrections = {}, set(), set(), set()
        for line in index.splitlines():
            if not line.strip():
                continue
            x = json.loads(line)
            number = x["id"]
            _check(number and number not in seen, "知识索引编号缺失或重复，请检查后重试。")
            seen.add(number)
            section, topic = x["section"], x["topic"]
            # A historical case cannot retire a formal rule by itself.
            retire = replaced if section in SECTIONS else corrections
            for key, refs in (("replaces", retire), ("affects", corrections)):
                values = x.get(key, [])
                _check(isinstance(values, list) and all(isinstance(v, str) for v in values))
                refs.update(values)
            if section not in SECTIONS or topic not in TOPICS:
                continue
            path = x["path"]
            _check(NUMBER.fullmatch(number) and path.startswith(f"{section}/{topic}/")
                   and path in expected and not {"", ".", ".."}.intersection(path.split("/")),
                   "知识编号、目录与原文不一致，请检查知识索引。")
            expected.remove(path)
            file = files[path]
            _check(file["mode"] in {"100644", "100755"} and 0 < file["size"] <= 1_000_000
                   and SHA.fullmatch(file["sha"]))
            _check(type(x["revision"]) is int and x["revision"] > 0 and x["title"].strip())
            rows[number] = {
                "number": number, "title": x["title"].strip(), "revision": x["revision"],
                "category": TOPICS[topic] + SECTIONS[section], "path": path,
                "scope": (x.get("scope") or "").strip(), "blob": file["sha"],
            }
        _check(not expected, "正式目录与知识索引不一致，已保留原有知识。")
        for number in replaced:
            rows.pop(number, None)
        _check(rows, "没有有效知识，已保留原有知识。")
        _check(not corrections.intersection(rows), "发现未明确替代的纠偏记录，请先核对知识库中的适用范围。")
        return rows

    def bodies(self, changes: list[dict]) -> dict[str, tuple[str, str]]:
        def read(row):
            body = self.blob(row["blob"]).replace("\r\n", "\n").strip()
            scope = row["scope"]
            if not scope:
                match = re.search(r"^##\s*适用(?:条件|范围)[ \t]*\n(.*?)(?=^#{1,2} |\Z)", body, re.M | re.S)
                scope = match[1].strip() if match else ""
            _check(body and scope, f"{row['number']} 缺少正文或适用范围，已停止同步。")
            return row["number"], (body + "\n", scope)

        with ThreadPoolExecutor(max_workers=4) as pool:
            return dict(pool.map(read, changes))


def source_url(repo: str, commit: str, row: dict) -> str:
    return f"https://github.com/{repo}/blob/{commit}/{quote(row['path'])}"
