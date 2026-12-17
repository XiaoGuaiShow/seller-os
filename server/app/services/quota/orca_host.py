"""Mac 用户任务，显式启用本机 Codex 切换。只与指定容器的额度同步进程通信。"""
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
import time

ROOT = Path(__file__).resolve().parent
export = runpy.run_path(str(ROOT / "orca.py"))["export"]
CLI = "/Applications/Orca.app/Contents/Resources/bin/orca"
SYSTEM = "codex-system-default"


def _env():
    return {"HOME": str(Path.home()), "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "USER": os.environ["USER"]}


def _account(*args, timeout=5):
    # 固定应用、隔离工作目录、最小环境。原始输出只留在宿主内存。
    with subprocess.Popen([CLI, "account", *args, "--json"], cwd=ROOT, env=_env(), start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            raw, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise
        if proc.returncode:
            raise ValueError("account command failed")
    data = json.loads(raw)
    if data.get("ok") is not True:
        raise ValueError("account command failed")
    return data


def _identities(data):
    """只认此 Mac 上已授权的确切身份，拒绝错位的运行环境。"""
    cfg = data["result"].get("codex") or {}
    host = (cfg.get("activeAccountIdsByRuntime") or {}).get("host", False)
    if "activeAccountId" not in cfg or host != cfg["activeAccountId"]:
        return None, {}
    accounts = {}
    default = cfg.get("systemDefault") or {}
    if default.get("hasAuth") is True and default.get("providerAccountId"):
        accounts[SYSTEM] = default["providerAccountId"]
    for item in cfg.get("accounts", []):
        uid = item.get("id")
        if (item.get("managedHomeRuntime") == "host" and item.get("providerAccountId")
                and isinstance(uid, str) and re.fullmatch("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid)):
            accounts[uid] = item["providerAccountId"]
    active = SYSTEM if host is None else host
    return (active, accounts) if active in accounts else (None, {})


class Host:
    """一次性选择码绑定当前账号、目标账号及其身份。网页无法指定 CLI 参数。"""

    def __init__(self):
        self.choices = {}

    def snapshot(self, data):
        targets = {}
        rows = export(data, targets=targets)
        active, accounts = _identities(data)
        if active:
            rows.setdefault("codex:current", {"at": None, "windows": []})
            rows["codex:current"]["system"] = active == SYSTEM
            # 刚切完时可能还没有上一个账号的额度。保留切回入口，不借用其他账号的数。
            for uid in accounts:
                if uid == active or uid in targets.values():
                    continue
                slot = "codex:system" if uid == SYSTEM else next(
                    (f"codex:{i}" for i in range(1, 33) if f"codex:{i}" not in rows), None)
                if slot:
                    rows[slot] = {"at": None, "windows": []}
                    targets[slot] = uid

        choices = {}
        for slot, uid in targets.items():
            if uid not in accounts or uid == active or accounts[uid] == accounts[active]:
                continue
            key = (active, accounts[active], uid, accounts[uid], slot)
            code = self.choices.get(key) or secrets.token_hex(16)
            choices[key] = code
            rows[slot]["switch"] = code
        self.choices = choices
        return rows

    def handle(self, request, issued_at=None):
        if request == "sync":
            return {"rows": self.snapshot(_account("list"))}

        issued = next((k for k, v in self.choices.items() if v == request), None)
        rows = self.snapshot(_account("list"))
        if (not issued or self.choices.get(issued) != request
                or (issued_at is not None and not -2 <= time.time() - issued_at <= 10)):
            return {"rows": rows, "result": "stale"}
        self.choices.clear()
        _, _, uid, identity, _ = issued
        try:
            _account("select", "--agent", "codex", "--account", "system" if uid == SYSTEM else uid)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass  # 有可能已经生效。只回读，不重试切换。
        after = _account("list")
        active, accounts = _identities(after)
        confirmed = active == uid and accounts.get(uid) == identity
        return {"rows": self.snapshot(after), "result": "ok" if confirmed else "unconfirmed"}


def main(container):
    args = ["/usr/local/bin/docker", "--context", "desktop-linux", "exec", "-i", "-u", "ops",
            "-w", "/app/server", container, "python3", "-Bu", "-m", "app.services.quota.orca", "--bridge"]
    host = Host()
    with subprocess.Popen(args, cwd=ROOT, env=_env(), start_new_session=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while select.select([proc.stdout], [], [], 80)[0]:
                request = proc.stdout.readline(48)
                if not re.fullmatch(rb"(sync|[a-f0-9]{32} [0-9]{10})\n", request):
                    break
                code, _, issued = request.strip().decode("ascii").partition(" ")
                reply = host.handle(code, int(issued) if issued else None)
                payload = json.dumps(reply, allow_nan=False).encode()
                if len(payload) > 65535 or b"@" in payload or b"accountId" in payload:
                    break
                proc.stdin.write(payload + b"\n")
                proc.stdin.flush()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", sys.argv[1]):
        sys.exit("Usage: orca_host.py CONTAINER")
    try:
        main(sys.argv[1])
    except Exception:
        sys.exit("Host sync stopped")
