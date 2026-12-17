"""Mac 用户启动的可选执行器。命令、文件路径和参数均由宿主控制。"""
from __future__ import annotations

import base64
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
BASE = runpy.run_path(str(ROOT / "orca_host.py"))
HOME = Path.home()
BIN = HOME / ".local/bin"
LIMIT = 1024 * 1024
IMAGE_LIMIT = 32 * LIMIT
MAX_IMAGE = 20 * LIMIT
PNG = b"\x89PNG\r\n\x1a\n"
NAMES = {"codex": "codex", "claude": "claude", "antigravity": "agy"}
# 只让本机的固定命令继承用户登录环境，网页内容通过标准输入传递。
CLAUDE = ["/bin/zsh", "-lic", 'exec "$HOME/.local/bin/claude" "$@"', "seller-os"]


def query(cmd, timeout=6):
    with subprocess.Popen(cmd, cwd=ROOT, env=BASE["_env"](), start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
        try:
            data, _ = p.communicate(timeout=timeout)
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


def discover(name, data, *, sending=False):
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
        # 旧执行器没有 image 字段，按量付费登录不能作为本机订阅使用。
        row["image"] = not card.get("api")
        row["account"] = "当前 · " + ("按量计费" if card.get("api") else card.get("plan") or "订阅")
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
            row["account"] = "系统默认 · 可按桌面权限使用工具"
            row["notice"] = "独立会话可按桌面权限使用工具并保留记录。生图使用该账号的内置工具。"
            row["image"] = row["login"]
            try:
                chat_workspace()
            except (OSError, ValueError):
                row.update(login=False, problem="请检查桌面客户端和专用空工作区")
                return row, None
        cmd = [BASE["CLI"], "agent", "models", "--agent", name, "--environment", "local", "--json"]
        answer = query(cmd, timeout=15) if sending else query(cmd)
        models = answer["result"]["models"]
        row["models"] = valid(m.get("id") for m in models)
        if name == "antigravity" and sending:
            # 桌面目录按模型族展示，CLI 用带强度的完整名称。只沿用目录声明的默认值。
            row["efforts"] = {m["id"]: m["defaultEffort"] for m in models
                              if m.get("id") in row["models"] and m.get("defaultEffort") in
                              ("none", "low", "medium", "high", "xhigh")}
    if not row["login"]:
        row["problem"] = "请核对当前登录"
    return row, identity


# 用安装包自带的解释器和 CLI 入口。只传入固定参数和会话编号，正文不经过 argv 或 shell。
APP = Path("/Applications/Orca.app/Contents")
NODE = APP / "Helpers/Orca Agents.app/Contents/MacOS/Orca Agents"
ENTRY = APP / "Resources/app.asar.unpacked/out/cli/index.js"
SEND = """const text = require('node:fs').readFileSync(0, 'utf8');
require(process.argv[1]).main(['agent', 'send', '--id', process.argv[2], '--text', text,
  '--environment', 'local', '--json']).catch(() => { process.exitCode = 1 });"""


def chat_workspace():
    # 管理员显式创建的私有空目录才可用。切勿退回当前工作目录或业务项目。
    folder = HOME / "orca/workspaces/SellerOS-Antigravity"
    if (folder.resolve() != folder or not folder.is_dir() or folder.stat().st_uid != os.getuid()
            or folder.stat().st_mode & 0o077 or any(folder.iterdir())
            or not os.access(NODE, os.X_OK) or not ENTRY.is_file()):
        raise ValueError("chat workspace")
    return folder


def chat_call(folder, end, control, *args, text=None):
    if text is None:
        argv = [BASE["CLI"], "agent", *args, "--environment", "local", "--json"]
    else:
        sid, = args
        argv = [str(NODE), "-e", SEND, str(ENTRY), sid]
    raw = text.encode() if text is not None else None
    if select.select([control], [], [], 0)[0]:
        raise InterruptedError
    if time.monotonic() >= end:
        raise TimeoutError
    with tempfile.TemporaryFile() as out, subprocess.Popen(
            argv, cwd=folder, env=BASE["_env"](), start_new_session=True, stdin=subprocess.PIPE,
            stdout=out, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                try:
                    proc.communicate(raw, timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    raw = None
                    if select.select([control], [], [], 0)[0]:
                        raise InterruptedError
                    if time.monotonic() >= end:
                        raise TimeoutError
                    if out.tell() >= LIMIT:
                        raise OverflowError
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if out.tell() >= LIMIT:
            raise OverflowError
        out.seek(0)
        doc = json.load(out)
        if doc.get("ok") is not True:
            raise ValueError("chat command")
        result = doc["result"]
        if result.get("status") == "timed_out":
            raise TimeoutError
        if proc.returncode:
            raise ValueError("chat command")
        return result


def chat_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", value):
        raise ValueError("chat id")
    return value


def chat_turn(model, prompt, seconds, control):
    folder = chat_workspace()
    end = time.monotonic() + seconds

    def call(*args, **kwargs):
        return chat_call(folder, end, control, *args, **kwargs)

    # 先空启动。桌面端即使回退到终端也不会收到正文。
    launch = call("launch", "--worktree", "path:" + str(folder), "--surface", "chat",
                  "--agent", "antigravity", *(["--model", model] if model else []))
    if (launch["outcome"]["kind"] != "structured" or launch["receipt"]["mode"] != "structured"
            or not launch["worktreeId"].endswith("::" + str(folder))):
        return {"error": "chat"}
    sid = chat_id(launch["outcome"]["sessionId"])
    target = "orca_session_id:" + sid

    def history():
        doc = call("read", target, "--limit", "100")
        if (doc["orcaSessionId"] != sid or doc["agent"] != "antigravity" or doc["kind"] != "chat"
                or doc["source"] != "chat" or doc["limited"] is not False or doc.get("state") == "working"):
            raise ValueError("chat history")
        return doc["entries"]

    if history() != [] or chat_workspace() != folder:
        return {"error": "chat"}
    # 每次只发一次。等待超时或连接中断时，已接收的桌面任务仍可能运行。
    prompt = prompt.strip()
    reply = call(target, text=prompt)
    if reply["status"] != "accepted" or reply["receipt"]["orcaSessionId"] != sid:
        return {"error": "chat"}
    request = chat_id(reply["receipt"]["requestId"])
    done = call("wait", request, "--timeout", str(max(1, int(end - time.monotonic()))))
    if (done["status"] != "done" or done["outcome"] != "success" or done.get("turn") == "shared"
            or done.get("requestId", request) != request or done.get("orcaSessionId", sid) != sid):
        return {"error": "chat"}
    entries = history()
    if any(e.get("shortened") or e["kind"] == "error" or e.get("pending") for e in entries):
        return {"error": "chat"}
    messages = [e for e in entries if e["kind"] == "message"]
    if ([e["text"] for e in messages if e["role"] == "user"] != [prompt]
            or messages[0]["role"] != "user" or messages[-1]["role"] != "assistant"):
        return {"error": "chat"}
    text = messages[-1]["text"].strip()
    if not text:
        return {"error": "chat"}
    return {"text": text} if len(text.encode()) < LIMIT // 2 else {"error": "large"}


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
    else:
        raise ValueError("unknown agent")
    return argv, env, prompt.encode()


def _attach_images(argv, refs, folder):
    if not isinstance(refs, list) or len(refs) > 4:
        raise ValueError("invalid references")
    total = 0
    for index, encoded in enumerate(refs):
        raw = base64.b64decode(encoded, validate=True)
        total += len(raw)
        if total > MAX_IMAGE:
            raise ValueError("large references")
        if raw.startswith(PNG):
            ext = "png"
        elif raw.startswith(b"\xff\xd8\xff"):
            ext = "jpg"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            ext = "webp"
        else:
            raise ValueError("invalid image")
        path = Path(folder) / f"reference-{index}.{ext}"
        path.write_bytes(raw)
        argv.extend(["--image", str(path)])
    argv.extend(["--disable", "view_image", "--enable", "image_generation", "--json", "-"])


def _image_failure(response, stderr):
    """只识别终止事件及命令行错误。原文可能含私有信息，绝不回传。"""
    errors = []
    for line in response.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "turn.failed":
            errors.append(str(event.get("error", "")))
        elif event.get("type") == "error" and not str(event.get("message", "")).startswith("Reconnecting"):
            errors.append(str(event.get("message", "")))
    for message in [*reversed(errors), stderr.decode("utf-8", "replace")]:
        text = message.lower()
        for code, markers in (
            ("login", ("not logged in", "unauthorized", "refresh_token", "token_expired", "invalid_auth")),
            ("limit", ("usage_limit_reached", "usage limit", "rate_limit", "rate limit", "too many requests")),
            ("model", ("model_not_found", "unsupported_model", "model is not supported")),
            ("large", ("payload too large", "request too large", "message too large")),
            ("tool", ("unknown feature", "unexpected argument", "tool_not_found", "image generation is disabled")),
            ("rejected", ("content_policy_violation", "safety_violations", "invalid_request_error", "bad request")),
            ("network", ("stream disconnected", "error sending request", "connection reset", "connection refused",
                         "network is unreachable", "timed out", "dns error")),
        ):
            if any(marker in text for marker in markers):
                return {"error": code}
    return {"error": "cli"}


def _generated_png(response, home, started):
    """只信 CLI 的会话事件。绝不解析模型正文中的路径，也不搜索其他会话。"""
    try:
        events = [json.loads(line) for line in response.splitlines() if line.strip()]
        ids = [ev["thread_id"] for ev in events if ev["type"] == "thread.started"]
        if (len(ids) != 1 or not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", ids[0])
                or not any(ev["type"] == "turn.completed" for ev in events)
                or any(ev["type"] == "turn.failed" for ev in events)):
            return {"error": "failed"}
        directory = Path(home) / "generated_images" / ids[0]
        if directory.is_symlink() or not directory.is_dir():
            return {"error": "missing"}
        files = [p for p in directory.glob("*.png") if not p.is_symlink() and p.is_file()
                 and p.stat().st_mtime_ns >= started]
        if len(files) != 1:
            return {"error": "missing"}
        with files[0].open("rb") as stream:
            raw = stream.read(MAX_IMAGE + 1)
        if len(raw) > MAX_IMAGE:
            return {"error": "large"}
        if not raw.startswith(PNG):
            return {"error": "missing"}
        return {"png": base64.b64encode(raw).decode("ascii")}
    except (OSError, KeyError, TypeError, ValueError):
        return {"error": "failed"}


def _agy_image_command(model, prompt):
    # 与桌面端共用已经核对的系统默认登录。仅发送一个 stdin 事件，不把正文拼进命令行。
    deny = [f"{action}(*)" for action in
            ("read_file", "write_file", "command", "unsandboxed", "read_url", "execute_url", "mcp")]
    policy = {"toolPermission": "request-review", "permissions": {"deny": deny}}
    args = [str(BIN / "agy"), "--sandbox", "--disable-slash-commands", "--settings", json.dumps(policy),
            "--input-format", "stream-json", "--output-format", "stream-json"]
    if model:
        args.extend(["--model", model])
    event = {"event": "user", "message": {"content": prompt}}
    return args, BASE["_env"](), (json.dumps(event, ensure_ascii=False) + "\n").encode()


def _agy_png(response, started):
    """按 CLI 事件绑定到本轮的产物目录，绝不跟随模型给出的链接或路径。"""
    try:
        events = [json.loads(line) for line in response.splitlines() if line.strip()]
        init, = [e for e in events if e["event"] == "init"]
        result, = [e["result"] for e in events if e["event"] == "result"]
        sid = chat_id(init["conversation_id"])
        if "generate_image" not in init["init"]["tools"]:
            return {"error": "unsupported"}
        if (result["conversation_id"] != sid or result["status"] != "SUCCESS"
                or any(e["event"] == "error" for e in events)):
            return {"error": "generation"}
        steps = [e["step_update"] for e in events if e["event"] == "step_update"]
        if any(step.get("conversation_id", sid) != sid for step in steps):
            return {"error": "generation"}
        # CLI 自身的受信目录。即使结果正文附带任意文件路径，也只接受新建的唯一 PNG。
        folder = HOME / ".gemini/antigravity-cli/brain" / sid
        if folder.resolve() != folder or not folder.is_dir():
            return {"error": "missing"}
        files = [p for p in folder.glob("*.png") if p.is_file() and not p.is_symlink()
                 and p.stat().st_mtime_ns >= started]
        if len(files) != 1:
            return {"error": "missing"}
        with os.fdopen(os.open(files[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mtime_ns < started:
                return {"error": "missing"}
            raw = stream.read(MAX_IMAGE + 1)
        if len(raw) > MAX_IMAGE:
            return {"error": "large"}
        if not raw.startswith(PNG):
            return {"error": "missing"}
        return {"png": base64.b64encode(raw).decode("ascii")}
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
        return {"error": "generation"}


def execute(name, identity, model, prompt, seconds, control, refs=None):
    if name == "antigravity" and refs is None:
        try:
            return chat_turn(model, prompt, seconds, control)
        except InterruptedError:
            return {"error": "cancelled"}
        except TimeoutError:
            return {"error": "chat_timeout"}
        except OverflowError:
            return {"error": "large"}
        except (OSError, ValueError, AttributeError, KeyError, TypeError, IndexError):
            return {"error": "chat"}
    # 只在生图时捕获命令行诊断。文件匿名，关闭即删除。
    errors = tempfile.TemporaryFile() if refs is not None else nullcontext(subprocess.DEVNULL)
    with errors as err, tempfile.TemporaryDirectory(prefix="seller-text-") as folder, tempfile.TemporaryFile() as out:
        if name == "antigravity":
            if refs != []:
                return {"error": "changed"}
            try:
                chat_workspace()
            except (OSError, ValueError):
                return {"error": "changed"}
            argv, env, raw = _agy_image_command(model, prompt)
        else:
            argv, env, raw = command(name, identity, model, prompt, folder)
        if name == "codex" and refs is not None:
            argv.pop()  # 把 stdin 标记放在图片参数后
            _attach_images(argv, refs, folder)
        if select.select([control], [], [], 0)[0]:
            return {"error": "cancelled"}
        started = time.time_ns()
        with subprocess.Popen(argv, cwd=folder, env=env, start_new_session=True, stdin=subprocess.PIPE,
                              stdout=out, stderr=err) as proc:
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
                        if out.tell() > LIMIT or (refs is not None and err.tell() > LIMIT):
                            return {"error": "large"}
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            out.seek(0)
            response = out.read(LIMIT)
            if name == "antigravity":
                if proc.returncode or not response.strip() or len(response) >= LIMIT:
                    return {"error": "generation"}
                return _agy_png(response, started)
            if len(response) >= LIMIT:
                return {"error": "large"}
            if refs is not None:
                if not proc.returncode and response.strip():
                    result = _generated_png(response, env["CODEX_HOME"], started)
                    if result.get("error") != "failed":
                        return result
                err.seek(max(0, err.tell() - 16384))
                return _image_failure(response, err.read(16384))
            if proc.returncode or not response.strip():
                return {"error": "failed"}
            if len(response) >= LIMIT // 2:
                return {"error": "large"}
            return {"text": response.decode("utf-8").strip()}


class Worker:
    def __init__(self):
        self.current = {}

    def update(self, name, data, *, sending=False):
        row, identity = discover(name, data, sending=sending and name == "antigravity")
        prev, code = self.current.get(name, (None, ""))
        if not identity or prev != identity or not code:
            code = secrets.token_hex(16)
        self.current[name] = (identity, code)
        row["key"] = code
        return row

    def handle(self, req, control):
        try:
            data = BASE["_account"]("list", timeout=10 if req.get("agent") == "local-antigravity" else 5)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            if req["action"] == "sync":
                raise
            return {"error": "account_check"}
        if req["action"] == "sync":
            items = {}
            for name in NAMES:
                try:
                    items["local-" + name] = self.update(name, data)
                except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.TimeoutExpired):
                    self.current.pop(name, None)
                    items["local-" + name] = {"problem": "登录状态或模型目录读取失败", "installed": True}
            return {"items": items}
        name = req["agent"][6:]
        image = req["action"] == "image" and name in ("codex", "antigravity")
        if (not image and req["action"] != "text") or req["agent"] != "local-" + name or name not in NAMES:
            return {"error": "changed"}
        try:
            row = self.update(name, data, sending=True)
        except subprocess.TimeoutExpired:
            return {"error": "catalog_timeout"}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {"error": "catalog_check"}
        model = req["model"]
        if (not row["login"] or not row["models"] or not row.get("key") or req.get("key") != row["key"]
                or not isinstance(model, str) or (model and model not in row["models"])):
            return {"error": "changed"}
        seconds = min(300, max(1, int(req["timeout"])))
        if image:
            if not row.get("image") or not isinstance(req.get("refs"), list):
                return {"error": "changed"}
            if name == "antigravity" and req["refs"]:
                return {"error": "unsupported"}
            effort = row.get("efforts", {}).get(model)
            if effort and not model.endswith("-" + effort):
                model += "-" + effort
            if name == "antigravity":
                prompt = ("只使用内置 generate_image 工具生成一张 PNG。只调用一次，无论成败都不要重试。"
                          "不要调用其他工具、脚本或外部 API，不要读写文件。由内置工具自动保存 PNG。"
                          "完成后只回复结果状态。\n" + req["prompt"])
            else:
                count = len(req["refs"])
                reference = (f"以随消息附上的最后 {count} 张图片为参考（num_last_images_to_include={count}）。"
                             if count else "")
                prompt = ("只使用 Codex 内置生图工具（image_gen.imagegen，image_generation 功能）生成一张 PNG。"
                          + reference + "只调用一次，无论成败都不要重试。不要调用其他工具、脚本或外部 API，"
                          "不要读写文件。由内置工具自动保存 PNG。完成后只回复结果状态。\n" + req["prompt"])
        else:
            hint = ("用户询问能否生图时，说明任务台支持使用当前来源生图，点击生图或输入 /生图 加上画面描述即可。"
                    "本轮只用文字回答，不生成图片。\n" if row.get("image") else "")
            prompt = "仅根据下列文字回答，不使用工具或访问文件。\n" + hint + req["system"] + "\n" + req["prompt"]
        if len(prompt.encode()) > 450000 or "\x00" in prompt:
            return {"error": "large"}
        if image:
            return execute(name, self.current[name][0], model, prompt, seconds, control, req["refs"])
        return execute(name, self.current[name][0], model, prompt, seconds, control)


def main(container):
    args = ["/usr/local/bin/docker", "--context", "desktop-linux", "exec", "-i", "-u", "ops",
            "-w", "/app/server", container, "python3", "-Bu", "-m", "app.services.agent_backends.host_link"]
    worker = Worker()
    with subprocess.Popen(args, cwd=ROOT, env=BASE["_env"](), start_new_session=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while select.select([proc.stdout], [], [], 90)[0]:
                raw = proc.stdout.readline(IMAGE_LIMIT)
                if not raw or len(raw) >= IMAGE_LIMIT:
                    break
                req = json.loads(raw)
                limit = IMAGE_LIMIT if req.get("action") == "image" else LIMIT
                if len(raw) >= limit:
                    break
                if req.get("action") == "cancel":
                    continue
                try:
                    answer = worker.handle(req, proc.stdout)
                except Exception:
                    answer = {"error": "failed", "items": {}} if req.get("action") == "sync" else {"error": "failed"}
                answer["id"] = req.get("id")
                tx = json.dumps(answer, ensure_ascii=False).encode()
                if len(tx) >= limit or ("items" in answer and b"@" in tx):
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
