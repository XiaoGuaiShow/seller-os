"""Read one immutable GitHub commit. Only the server chooses the repository and paths."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import httpx

from app.core import proc, secret_env
from app.core.errors import ServiceError

PREFIX = "company."
TOPICS = {"operations": "运营", "inventory": "库存"}
SECTIONS = {"rules": "规则", "sop": "SOP"}
BASE_DIRS = tuple(f"{s}/{t}/" for s in SECTIONS for t in TOPICS)
LINKED_DIRS = {
    "rules/product-images/": ("商品图片", "a-plus-content"),
    "sop/product-images/": ("商品图片", "listing-audit"),
    "rules/systems/": ("产品版本", "product-onboarding"),
}
# SHA-256 of the approved UTF-8 relative paths, never the contents. Keep private
# filenames out of this repository. New skill links alone cannot widen the scope.
LINKED_PATHS = {
    "0859ae6bc17edd08b73e8d82233c4e9b735e84c9bd2104929ddfda9ae39ac544",
    "3ddf7cd07101900535d48e5ecbe81747d68af783b06a6e31b21b929633f13d65",
    "d9dd8c34983c45ff2693d062b08477f1fd467b993296d4d01b7b3fb578042f3e",
    "b8f9e67d75530bf855a2bb5e5258361ba9e026f6ada5c1237fe7713f61dba5a7",
    "b357c07fad437a902e2db52989b8aa80d1257fac3122cdab3776d90cc7edee44",
    "1c2eeba2bf17005071b2e81fb7974ed24bc1eeb0109a83b87faa1bd12b6a7d26",
    "a013ac5de7a391cede2228695599a3bd8a18ff1b051f05893ad1fb7a51ea9a21",
    "674df92e2cd1d81d66797ca665f9673cfc6bd7e29e16a335007717dbb8261f6e",
    "f1dad9ea83209b8d6f0113b065e6ca65012fbab71784e83c998ded1b3d2e0059",
    "c75464232f340eef9f7a095a67df2dfda9ebe022c18530bb4370d7686b63b5ef",
    "6096175b5daa097ea88051799b8fab7900f0a5bea1e9ef92eb33857050e5cf64",
}
# Additional formal documents approved individually, including rules without a skill.
BUSINESS_TOPICS = {"customs": "报关", "systems": "系统", "product-images": "商品图片", "product-video": "产品视频"}
BUSINESS_DIRS = tuple(f"{s}/{t}/" for s in SECTIONS for t in BUSINESS_TOPICS)
BUSINESS_PATHS = {
    # customs
    "096e0bc08028fa214c257210a39e436d88d0f08abf01927eeef34136ae1c75dc",
    "1bf24515d7cfdedea6a5f6cc923d0a7e7d40065edabab633a8d227d6c10e8b5d",
    "2075c279d80e93d4644022fa6f79752bfe627a81e0dbdd17ac77c1f3733ea8a9",
    "2664ec3226d17d1863aab9297551d2881f01bc01f9c83580a99bc9ef4efb9384",
    "2c339f6031e57acf5f4b0044267d40954284fcb111db7be2997bd8b0bc863e34",
    "30bbbffd06c12e86cfe652f07af5acd091c803379fd9e8a8f03d61b5c9930b7c",
    "5d84bf3457a99b5be96ea41c8d109cd0bccc14b94bd1245767d7456bad5309cf",
    "a5f7f8ce0e4fe59e683270c54d7070a78e4b9c8fa81e6632e754d9263b3e3980",
    "aa2379161e82118b44d89df7422fca6fb4ae8fc2c66820b21eb972a53af0bd89",
    "cef4aaef518b24fdaa5aa4303cecba205e82670ee47d05c0cb1f865c6aca1ff7",
    "d77e9c18e955f2da22ba6011a836adef31afd25ab6cc4c405c22608935c9c82c",
    # systems
    "431c741fe2374680ad9d933026885510cb991d62234f5e33a2ca55d5ca50e3a1",
    "49577b578d703fbce43ef19c0414738d30fec1699ba5d1e4704df548644c3810",
    "8796b45b3c1338a6ab1837779c3b45815d033b5877253b3810d938b2d9d3654e",
    "8bc43f445700f766fd41bc01cbc3700211b33924812d2fdf7f3a54483073c697",
    "c2dd90ceee869831b2be53d49f9e2be6a72313dad97ff007d7c4f706de12771d",
    "e314900e49bd94ff1435b96876d75d38fd1f0d4f231fdf79b59d6ffab19854c3",
    "f1179c5bc0b639178257f99be4e5f242f6031fb50d98b6692a60a9867cf630c1",
    # product-images
    "625041ac33012636e78623591c38608f4d28f5518f96e82c7e730d4b6675206b",
    "862cea55bbf811afbc8a72b063ce959c6ad22c7c82fa1df1ff029eb2b5da7a25",
    "d8319331b7aacd4dc871432bc461713709d91e2aa3f82df7948cb0dc48ed8274",
    # product-video
    "3bedb7e08d68943dd11234ef8d4869e4bdc63fe79752a112f84c0f33676f762a",
    "7ad58f2bc7c02e412ad7d9b4d1d95b78f7eeb996b6b7569e1875c1119f6711d0",
    "fd99c6818a7537a11824bc583f681ca88ae9935628ef3116f95da41525accd1a",
}
REPO = re.compile(r"[\w-]+/[\w.-]+", re.ASCII)
NUMBER = re.compile(r"[a-zA-Z0-9_-]{1,120}")
SHA = re.compile(r"[a-f0-9]{40}")


def _selected(path: str) -> bool:
    if not path.endswith(".md"):
        return False
    if path.startswith(BASE_DIRS):
        return True
    digest = hashlib.sha256(path.encode()).hexdigest()
    return ((path.startswith(tuple(LINKED_DIRS)) and digest in LINKED_PATHS)
            or (path.startswith(BUSINESS_DIRS) and digest in BUSINESS_PATHS))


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


def ssh_directory() -> str:
    return os.getenv("SELLER_OS_COMPANY_KB_SSH_DIR", "").strip()


def _check(valid, message="GitHub 返回的知识库数据不完整，已中止同步。"):
    if not valid:
        raise ServiceError(502, message)


@contextmanager
def connect():
    repo, token = configuration()
    directory = ssh_directory()
    if token and directory:
        raise ServiceError(409, "企业知识只能配置一种只读凭据。")
    if not repo or not (token or directory):
        raise ServiceError(409, "请先在服务器配置知识仓库和只读凭据。")
    try:
        if directory:
            with tempfile.TemporaryDirectory(prefix="company-kb-") as tmp:
                yield GitHubSSH(repo, Path(directory), tmp)
            return
        with httpx.Client(
            base_url=f"https://api.github.com/repos/{repo}/",
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False, timeout=12, trust_env=False,
        ) as client:
            yield GitHub(repo, client)
    except (OSError, subprocess.SubprocessError):
        raise ServiceError(502, "GitHub 只读连接失败，请检查网络、部署密钥及主机指纹。") from None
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

    def _raw(self, sha: str) -> bytes:
        res = self.client.get(f"git/blobs/{sha}", headers={"Accept": "application/vnd.github.raw+json"})
        return res.raise_for_status().content

    def blob(self, sha: str) -> str:
        _check(SHA.fullmatch(sha))
        data = self._raw(sha)
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        _check(digest == sha, "原文未通过 Git 文件校验，请重新预览。")
        return data.decode("utf-8-sig")

    def _files(self, commit: str) -> dict[str, dict]:
        tree = self.client.get(f"git/trees/{commit}?recursive=1").raise_for_status().json()
        _check(tree["truncated"] is False)
        return {x["path"]: x for x in tree["tree"] if x["type"] == "blob"}

    def catalog(self, commit: str) -> dict[str, dict]:
        files = self._files(commit)
        expected = {p for p in files if _selected(p)}
        _check(len(expected) <= 1000 and any(p.startswith(BASE_DIRS) for p in expected),
               "未找到有效的运营或库存知识清单，已停止同步。")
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
            prefix = f"{section}/{topic}/"
            if prefix in BASE_DIRS:
                category = TOPICS[topic]
            elif (prefix in BUSINESS_DIRS and x["path"] in expected
                  and hashlib.sha256(x["path"].encode()).hexdigest() in BUSINESS_PATHS):
                _check(x["path"] == f"{prefix}{number}.md", "指定知识的编号与路径不符，请核对同步范围。")
                category = BUSINESS_TOPICS[topic]
            elif prefix in LINKED_DIRS and x["path"] in expected:
                category, skill = LINKED_DIRS[prefix]
                _check(x["path"] == f"{prefix}{number}.md" and isinstance(x.get("skills"), list)
                       and skill in x["skills"], "关联知识的编号或技能已变更，请先核对同步范围。")
            else:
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
                "category": category + SECTIONS[section], "path": path,
                "scope": (x.get("scope") or "").strip(), "blob": file["sha"],
            }
        _check(not expected, "正式目录与知识索引不一致，已保留原有知识。")
        for number in replaced:
            rows.pop(number, None)
        _check(any(r["path"].startswith(BASE_DIRS) for r in rows.values()), "没有有效运营或库存知识，已保留原有知识。")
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


class GitHubSSH(GitHub):
    """A repository-specific deploy key, without a checkout or inherited Git credentials."""

    def __init__(self, repo: str, directory: Path, tmp: str):
        self.repo = repo
        self.cwd = tmp
        self.cloned = False
        key, hosts = directory / "id_ed25519", directory / "known_hosts"
        if not (directory.is_absolute() and key.is_file() and hosts.is_file()):
            raise ServiceError(409, "请检查只读部署密钥和 GitHub 主机指纹文件。")
        self.env = {
            "HOME": tmp, "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "ssh",
            "GIT_SSH_COMMAND": shlex.join([
                "ssh", "-F", os.devnull, "-i", str(key), "-o", "BatchMode=yes",
                "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "ConnectTimeout=12",
                "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}",
                "-o", f"GlobalKnownHostsFile={os.devnull}", "-o", "HostKeyAlgorithms=ssh-ed25519",
            ]),
        }

    def _git(self, *args, data=b"") -> bytes:
        # No command payloads or private file paths in audit logs. The sync records versions.
        return proc.run(["git", *args], cwd=self.cwd, env=self.env, input=data,
                        timeout=25, capture_output=True, check=True, audit=False).stdout

    def head(self) -> str:
        if not self.cloned:
            self._git("clone", "--bare", "--depth=1", "--single-branch", "--no-tags",
                      "--branch=main", "--filter=blob:none", f"git@github.com:{self.repo}.git", "repo")
            self.cwd = str(Path(self.cwd) / "repo")
            self.cloned = True
            sha = self._git("rev-parse", "HEAD").decode().strip()
        else:
            sha = self._git("ls-remote", "--exit-code", "origin", "refs/heads/main").decode().partition("\t")[0]
        _check(SHA.fullmatch(sha))
        return sha

    def _files(self, commit: str) -> dict[str, dict]:
        prefixes = (*BASE_DIRS, *BUSINESS_DIRS)
        files = {}
        for entry in self._git("ls-tree", "-rz", commit, "--", "index.jsonl", *prefixes).decode().split("\0"):
            meta, _, path = entry.partition("\t")
            if path != "index.jsonl" and not _selected(path):
                continue
            mode, kind, sha = meta.split()
            _check(kind == "blob" and mode in {"100644", "100755"} and SHA.fullmatch(sha))
            files[path] = {"mode": mode, "sha": sha}
        _check("index.jsonl" in files and 1 < len(files) <= 1001)
        # Fetch selected objects in one round trip. Do not run filters or materialize paths.
        ids = "".join(sha + "\n" for sha in sorted({x["sha"] for x in files.values()})).encode()
        self._git("-c", "fetch.negotiationAlgorithm=noop", "fetch", "origin", "--no-tags",
                  "--no-write-fetch-head", "--recurse-submodules=no", "--filter=blob:none", "--stdin", data=ids)
        sizes = {}
        for line in self._git("cat-file", "--batch-check", data=ids).decode().splitlines():
            sha, kind, size = line.split()
            _check(kind == "blob")
            sizes[sha] = int(size)
        for file in files.values():
            file["size"] = sizes[file["sha"]]
        return files

    def _raw(self, sha: str) -> bytes:
        return self._git("cat-file", "blob", sha)


def source_url(repo: str, commit: str, row: dict) -> str:
    return f"https://github.com/{repo}/blob/{commit}/{quote(row['path'])}"
