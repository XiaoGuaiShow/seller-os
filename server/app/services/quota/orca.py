"""本机额度和可选的 Codex 手动切换。宿主机持有账号映射，不参与服务端续跑或提醒。"""
from __future__ import annotations

import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

MAX_BYTES = 65536
SYNC_TTL = 5 * 60
READ_TTL = 30 * 60
_PLANS = {"pro": "Pro", "promax": "Pro Max", "plus": "Plus", "free": "Free",
          "team": "Team", "business": "Business", "enterprise": "Enterprise"}
_WINDOWS = {"session": "会话", "weekly": "本周", "monthly": "本月"}
_NAMES = {"codex": "Codex", "antigravity": "Antigravity", "claude": "Claude Code"}
_GROUPS = {"Gemini Models": "Gemini", "Claude and GPT models": "Claude / GPT"}


def _number(value, upper=10**11):
    return type(value) in (float, int) and 0 <= value <= upper and math.isfinite(value)


def _seconds(ms):
    return ms / 1000 if _number(ms, 10**14) and ms else None


def _windows(data):
    # 有细分模型组时不用汇总行重复计入，尤其不能把一个组的重置时间套给另一组。
    buckets = data.get("buckets")
    if isinstance(buckets, list) and buckets:
        for i, item in enumerate(buckets[:32], 1):
            if not isinstance(item, dict):
                continue
            minutes = item.get("windowMinutes")
            kind = {300: "session", 10080: "weekly"}.get(minutes, "window")
            group = _GROUPS.get(item.get("group"), f"模型组 {i}")
            yield kind, group, item
    else:
        for kind in _WINDOWS:
            if isinstance(data.get(kind), dict):
                yield kind, "", data[kind]


def _row(data):
    row = {"at": _seconds(data.get("updatedAt")), "windows": []}
    plan = _PLANS.get(data.get("planType"))
    if plan:
        row["plan"] = plan
    if (data.get("usageMetadata") or {}).get("apiKeyBilling") is True:
        row["api"] = True
    elif data.get("status") == "ok":
        for kind, group, item in _windows(data):
            used = item.get("usedPercent")
            if _number(used, 100):
                row["windows"].append([kind, group, used, _seconds(item.get("resetsAt"))])
    return row


def export(data, *, targets=None):
    """仅输出白名单。原始邮箱、账号标识、凭据来源、错误文本和任意模型名称不出宿主。"""
    if data.get("ok") is not True:
        raise ValueError("Orca unavailable")
    data = data["result"]
    limits = data["rateLimits"]
    rows = {}
    src = limits.get("codex")
    if isinstance(src, dict) and src.get("status") != "unavailable":
        rows.update(_codex_rows(data, src, limits.get("inactiveCodexAccounts") or [], targets))
    for provider in ("antigravity", "claude"):
        src = limits.get(provider)
        if isinstance(src, dict) and src.get("status") != "unavailable":
            rows[provider] = _row(src)
    if not rows:
        raise ValueError("empty")
    return rows


def _codex_rows(data, src, inactive, targets=None):
    rows = {}
    active = (data.get("codex") or {}).get("activeAccountId")
    meta = src.get("usageMetadata") or {}
    reading = meta.get("readingAccount")
    # 切号时 Orca 的缓存可能还指向上一账号。不能把这条额度标作当前。
    if isinstance(reading, dict) and "accountId" in reading and reading["accountId"] == active:
        rows["codex:current"] = _row(src)
    else:
        rows["codex:current"] = {"at": _seconds(src.get("updatedAt")), "windows": []}
    seen = {active or "codex-system-default"}
    for i, entry in enumerate(inactive[:32], 1):
        uid, other = entry.get("accountId"), entry.get("rateLimits")
        if not uid or uid in seen or not isinstance(other, dict):
            continue
        seen.add(uid)
        identity = (other.get("usageMetadata") or {}).get("readingAccount")
        if isinstance(identity, dict) and (identity.get("accountId") or "codex-system-default") != uid:
            continue
        slot = "system" if uid == "codex-system-default" else str(i)
        key = "codex:" + slot
        rows[key] = _row(other)
        if targets is not None:
            targets[key] = uid
    return rows


def _path() -> Path:
    from app.core.config import settings
    return Path(settings.data_dir) / "quota" / "orca.json"


def _socket_path() -> Path:
    return _path().with_name("codex-switch.sock")


def store(rows):
    """只由容器内的导入命令调用。原子替换文件，不覆盖本地命令行缓存。"""
    dest = _path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps({"synced": time.time(), "rows": rows}, allow_nan=False).encode()
    if len(raw) > MAX_BYTES or not isinstance(rows, dict) or not rows:
        raise ValueError("invalid snapshot")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        try:
            tmp.write(raw)
            tmp.flush()
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _card(key, row, now, offline):
    from .model import Snapshot, Window

    provider, _, slot = key.partition(":")
    suffix = {"current": "当前", "system": "系统默认", "": ""}.get(slot, "账号 " + slot)
    label = _NAMES[provider] + (f" · {suffix}" if suffix else "")
    at = row.get("at")
    snap = Snapshot("orca:" + key, label, fetched_at=at if _number(at) else 0)
    if offline or not _number(at) or not -60 <= now - at <= READ_TTL:
        snap.status, snap.error_kind = "error", "stale"
        snap.error = "本机额度同步已中断" if offline else "本机暂无近期读数"
        snap.next_step = "请检查本机额度同步，等待下一次更新"
    elif row.get("api") is True:
        snap.status, snap.plan = "no_quota", "API Key"
        snap.next_step = "按用量计费，没有订阅额度窗口"
    else:
        if row.get("plan") in _PLANS.values():
            snap.plan = row["plan"]
        for i, (kind, group, used, reset) in enumerate(row["windows"]):
            if kind not in (*_WINDOWS, "window") or not _number(used, 100):
                continue
            if group and group not in _GROUPS.values() and not re.fullmatch(r"模型组 [0-9]{1,2}", group):
                continue
            if reset is not None and (not _number(reset) or reset <= now):
                continue
            name = _WINDOWS.get(kind, "额度")
            snap.windows.append(Window(f"{kind}:{i}" if group else kind,
                                       f"{name} · {group}" if group else name, used, reset))
        if not snap.windows:
            snap.status, snap.error_kind = "error", "unavailable"
            snap.error = "本机暂无有效额度，等待更新"
    card = snap.to_dict()
    if slot and not offline:
        if slot == "current" and row.get("system") is True:
            card["account"] = "系统默认"
        token = row.get("switch")
        if (slot != "current" and isinstance(token, str) and re.fullmatch("[0-9a-f]{32}", token)
                and _socket_path().is_socket()):
            card["host_switch"] = token
    return card


def with_orca(view):
    """管理员响应专用。每次读文件，以便定时更新后无需重启，绝不改动内部快照。"""
    from .model import Snapshot

    now = time.time()
    try:
        with _path().open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("oversize")
        data = json.loads(raw)
        offline = not _number(data["synced"]) or not -60 <= now - data["synced"] <= SYNC_TTL
        cards = [_card(k, r, now, offline) for k, r in data["rows"].items()
                 if re.fullmatch(r"codex:(current|system|[0-9]{1,2})|antigravity|claude", k)]
        if not cards:
            raise ValueError("empty")
    except FileNotFoundError:
        return view
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        cards = [Snapshot("orca:error", "本机额度", status="error", error_kind="failed",
                          error="本机额度文件不可用", fetched_at=0).to_dict()]
    covered = {c["id"].split(":")[1] for c in cards}
    local = []
    for p in view["providers"]:
        if p["id"] in covered:
            if p.get("error_kind") in ("not_installed", "not_logged_in"):
                continue
            # 同一家同时有两份额度时，明确标出服务端，保留原始快照。
            p = {**p, "label": f"{p.get('label') or _NAMES[p['id']]} · 服务端"}
        local.append(p)
    return {**view, "providers": cards + local}


_switch_lock = threading.Lock()


def switch_host(token: str):
    """仅转发当前快照中的一次性选择码。没有在线接收者即失败，不落待执行指令。"""
    from app.core.errors import ServiceError

    if not _switch_lock.acquire(blocking=False):
        raise ServiceError(409, "已有本机账号正在切换，请稍后刷新")
    try:
        cards = with_orca({"providers": []})["providers"]
        match = next((p for p in cards if p.get("host_switch") == token), None)
        if not match:
            raise ServiceError(409, "本机账号已变化或同步已断开，请刷新后核对")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(22)
            client.connect(str(_socket_path()))
            client.sendall(token.encode("ascii"))
            result = client.recv(1)
        if result == b"S":
            raise ServiceError(409, "本机账号已变化，请核对最新列表")
        if result != b"Y":
            raise ServiceError(409, "未确认切换结果，请核对本机当前账号")
        return match["id"].split(":")[-1]
    except OSError:
        raise ServiceError(409, "本机连接已断开，切换结果未确认，请核对当前账号") from None
    finally:
        _switch_lock.release()


def bridge():
    """仅由宿主同步任务通过 docker exec 启用。私有套接字不对外监听，也不排队重放。"""
    import fcntl
    import select

    path = _socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    def exchange(request):
        print(request, flush=True)
        if not select.select([sys.stdin], [], [], 20)[0]:
            raise TimeoutError
        reply = json.loads(sys.stdin.buffer.readline(MAX_BYTES + 1))
        store(reply["rows"])
        return reply.get("result")

    with path.with_suffix(".lock").open("a") as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            listener.listen(1)
            exchange("sync")
            while True:
                ready = select.select([listener, sys.stdin], [], [], 60)[0]
                if sys.stdin in ready:  # 宿主断开立即撤销切换入口
                    return
                if not ready:
                    exchange("sync")
                    continue
                client, _ = listener.accept()
                with client:
                    client.settimeout(2)
                    try:
                        token = client.recv(32, socket.MSG_WAITALL)
                    except OSError:
                        continue
                    if re.fullmatch(b"[0-9a-f]{32}", token):
                        result = exchange(f"{token.decode('ascii')} {int(time.time())}")
                        try:
                            client.sendall({"ok": b"Y", "stale": b"S"}.get(result, b"N"))
                        except OSError:
                            pass  # 已完成读回，网页离开也不重放
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    # 原始输入只在宿主机内存中处理，异常时不打印数据或 traceback。
    try:
        if sys.argv[1:] == ["--export"]:
            print(json.dumps(export(json.load(sys.stdin)), allow_nan=False))
        elif sys.argv[1:] == ["--bridge"]:
            bridge()
        elif sys.argv[1:] == ["--store"]:
            store(json.loads(sys.stdin.buffer.read(MAX_BYTES + 1)))
        else:
            raise ValueError("mode")
    except Exception:
        sys.exit("Orca quota sync failed")
