"""Mac 用户启动的可选文本执行器。只接受固定 CLI 的文本和当前目录里的模型标识。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
BASE = runpy.run_path(str(ROOT / "orca_host.py"))
HOME = Path.home()
BIN = HOME / ".local/bin"
LIMIT = 1024 * 1024
NAMES = {"codex": "codex", "claude": "claude", "antigravity": "agy"}
# 只让本机的固定命令继承用户登录环境，网页内容通过标准输入传递。
CLAUDE = ["/bin/zsh", "-lic", 'exec "$HOME/.local/bin/claude" "$@"', "seller-os"]


def query(cmd):
    with subprocess.Popen(cmd, cwd=ROOT, env=BASE["_env"](), start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
        try:
            data, _ = p.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            raise
        if p.returncode or len(data) > 2 * LIMIT:
            raise ValueError("discovery")
        return json.loads(data)


def valid(models):
    return list(dict.fromkeys(m for m in models if isinstance(m, str)
                              and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./+\[\]-]{0,100}", m)))[:128]


def codex_home(identity):
    if identity == BASE["SYSTEM"]:
        return HOME / ".codex"
    if not isinstance(identity, str) or not re.fullmatch("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", identity):
        raise ValueError("missing identity")
    return HOME / "Library/Application Support/orca/codex-accounts" / identity / "home"


def discover(name, data):
    row = {"installed": os.access(BIN / NAMES[name], os.X_OK), "login": False, "models": []}
    if not row["installed"]:
        return row, None
    r = data["result"]
    if name == "codex":
        current, accounts = BASE["_identities"](data)
        if not current:
            return row, None
        identity = (current, accounts[current])
        home = codex_home(current)
        row["login"] = home.is_dir()
        card = BASE["export"](data).get("codex:current") or {}
        row["account"] = "当前 · " + (card.get("plan") or "订阅")
        # CLI 按账号维护公开的选择器缓存。绝不拿上一位的目录补空。
        cache = home / "models_cache.json"
        if cache.is_file() and cache.stat().st_size <= 16 * LIMIT:
            models = json.loads(cache.read_bytes()).get("models", [])
            row["models"] = valid(m.get("slug") for m in models if m.get("visibility") == "list")
    else:
        if name == "claude":
            info = query([*CLAUDE, "auth", "status", "--json"])
            row["login"] = info.get("loggedIn") is True and r["claude"].get("activeAccountId") is None
            identity = (info.get("authMethod"), info.get("apiProvider"), info.get("email"))
            row["account"] = "按量计费" if BASE["export"](data).get("claude", {}).get("api") else "当前"
        else:
            cfg = r["antigravity"]
            account = cfg.get("currentAccount") or {}
            status = r["rateLimits"].get("antigravity") or {}
            meta = status.get("usageMetadata") or {}
            # 系统默认 CLI 可能不公开账号标识。只认 host CLI 自己的近期授权读数。
            local = (not cfg.get("activeAccountId") and not cfg.get("selectedAccountId")
                     and meta.get("source") == "cli" and meta.get("authProvenance") == "host"
                     and status.get("status") == "ok" and -60 <= time.time() - status["updatedAt"]/1000 < 1800)
            row["login"] = bool(local and cfg.get("agyInstalled") and cfg.get("chatUsesAgy") and
                                cfg.get("chatAgySignedOut") is False)
            identity = (account.get("subject"), account.get("email"))
            row["account"] = "系统默认"
        answer = query([BASE["CLI"], "agent", "models", "--agent", name, "--environment", "local", "--json"])
        row["models"] = valid(m.get("id") for m in answer["result"]["models"])
    if not row["login"]:
        row["problem"] = "请核对本机当前登录"
    return row, identity


def command(name, identity, model, prompt, directory):
    env = BASE["_env"]()
    model_arg = ["--model", model] if model else []
    if name == "codex":
        env["CODEX_HOME"] = str(codex_home(identity[0]))
        argv = [str(BIN / "codex"), "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                "--skip-git-repo-check", "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "unified_exec",
                "--disable", "hooks", "--disable", "apps", "--disable", "plugins", "--disable", "multi_agent",
                "--disable", "memories", "--disable", "in_app_browser", "-c", "mcp_servers={}",
                "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0", *model_arg, "-"]
    elif name == "claude":
        argv = [*CLAUDE, "--print", "--tools", "", "--no-session-persistence", "--disable-slash-commands",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--settings", '{"disableAllHooks":true}',
                "--permission-mode", "dontAsk", *model_arg]
    elif name == "antigravity":
        # 除 CLI 自身的工具禁用和终端沙箱，再限制进程启动、用户文件读写。
        policy = """(version 1)(allow default)
            (deny process-exec)(allow process-exec (literal (param "CLI")))
            (deny file-read* file-write* (subpath (param "HOME")))
            (allow file-read* (literal (param "CLI")))
            (allow file-read* file-write* (subpath (param "AGY")) (subpath (param "TMP")))
            (deny file-write* (subpath "/Users") (subpath "/Volumes"))
            (allow file-write* (subpath (param "AGY")))"""
        cli = str((BIN / "agy").resolve())
        argv = ["/usr/bin/sandbox-exec", "-D", "CLI=" + cli, "-D", "HOME=" + str(HOME), "-D",
                "AGY=" + str(HOME / ".gemini/antigravity-cli"), "-D", "TMP=" + directory,
                "-p", policy, cli, "--sandbox", "--disable-slash-commands", "--settings",
                '{"permissions":{"deny":["*"]},"disableAllHooks":true}', *model_arg, "--print"]
    else:
        raise ValueError("unknown agent")
    return argv, env, prompt.encode()


def execute(name, identity, model, prompt, seconds, control):
    with tempfile.TemporaryDirectory(prefix="seller-text-") as folder, tempfile.TemporaryFile() as out:
        argv, env, raw = command(name, identity, model, prompt, folder)
        if select.select([control], [], [], 0)[0]:
            return {"error": "cancelled"}
        with subprocess.Popen(argv, cwd=folder, env=env, start_new_session=True, stdin=subprocess.PIPE,
                              stdout=out, stderr=subprocess.DEVNULL) as proc:
            end = time.monotonic() + seconds
            try:
                while True:
                    try:
                        proc.communicate(raw, timeout=0.35)
                        break
                    except subprocess.TimeoutExpired:
                        raw = None
                        if select.select([control], [], [], 0)[0]:
                            return {"error": "cancelled"}
                        if time.monotonic() > end:
                            return {"error": "timeout"}
                        if out.tell() > LIMIT:
                            return {"error": "large"}
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            out.seek(0)
            response = out.read(LIMIT)
            if proc.returncode or not response.strip() or len(response) >= LIMIT // 2:
                return {"error": "failed"}
            return {"text": response.decode("utf-8").strip()}


class Worker:
    def __init__(self):
        self.current = {}

    def update(self, name, data):
        row, identity = discover(name, data)
        prev, code = self.current.get(name, (None, ""))
        if not identity or prev != identity or not code:
            code = secrets.token_hex(16)
        self.current[name] = (identity, code)
        row["key"] = code
        return row

    def handle(self, req, control):
        data = BASE["_account"]("list")
        if req["action"] == "sync":
            items = {}
            for name in NAMES:
                try:
                    items["local-" + name] = self.update(name, data)
                except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.TimeoutExpired):
                    self.current.pop(name, None)
                    items["local-" + name] = {"problem": "本机登录或模型目录读取失败", "installed": True}
            return {"items": items}
        name = req["agent"][6:]
        if req["action"] != "text" or req["agent"] != "local-" + name or name not in NAMES:
            return {"error": "changed"}
        row = self.update(name, data)
        model = req["model"]
        if (not row["login"] or not row["models"] or req.get("key") != row["key"]
                or not isinstance(model, str) or (model and model not in row["models"])):
            return {"error": "changed"}
        seconds = min(300, max(1, int(req["timeout"])))
        prompt = "仅根据下列文字回答，不使用工具或访问文件。\n" + req["system"] + "\n" + req["prompt"]
        if len(prompt.encode()) > 450000 or "\x00" in prompt:
            return {"error": "large"}
        return execute(name, self.current[name][0], model, prompt, seconds, control)


def main(container):
    args = ["/usr/local/bin/docker", "--context", "desktop-linux", "exec", "-i", "-u", "ops",
            "-w", "/app/server", container, "python3", "-Bu", "-m", "app.services.agent_backends.host_link"]
    worker = Worker()
    with subprocess.Popen(args, cwd=ROOT, env=BASE["_env"](), start_new_session=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while select.select([proc.stdout], [], [], 90)[0]:
                raw = proc.stdout.readline(LIMIT)
                if not raw or len(raw) >= LIMIT:
                    break
                req = json.loads(raw)
                if req.get("action") == "cancel":
                    continue
                try:
                    answer = worker.handle(req, proc.stdout)
                except Exception:
                    answer = {"error": "failed", "items": {}} if req.get("action") == "sync" else {"error": "failed"}
                answer["id"] = req.get("id")
                tx = json.dumps(answer, ensure_ascii=False).encode()
                if len(tx) >= LIMIT or ("items" in answer and b"@" in tx):
                    break
                proc.stdin.write(tx + b"\n")
                proc.stdin.flush()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*", sys.argv[1]):
        sys.exit("Usage: local_worker.py CONTAINER")
    main(sys.argv[1])
