"""首次运行向导的业务层（路由在 routers/setup.py，只解析参数、包响应）。

安装流产出纯文本行，``data:`` 帧由路由加（2026-12-08 解耦整改，见 ADR-0062）。

First-run Setup Wizard endpoints.

GET  /api/setup/status              — check whether the wizard needs to run
GET  /api/setup/install-stream      — SSE stream: install optional local CLIs
POST /api/setup/complete            — mark setup as done (write setup_done flag)

Design notes
------------
- needs_setup is True only when setup_done is explicitly False AND no password
  has been set yet (covers fresh installs).  Users who already configured the
  server manually before this feature existed will have setup_done=False but
  a password set, so they won't be forced through the wizard.
- The install-stream endpoint runs the platform installer in a subprocess and
  streams stdout/stderr as SSE events so the frontend can show a live log.
- All endpoints require authentication so an unauthenticated visitor cannot
  trigger package installations.
"""
from __future__ import annotations

from app.core.proc import no_window_kwargs
import asyncio
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import AsyncGenerator
from app.core import hub_settings as _hs


# Mapping from the agent name the frontend sends to the npm package to install.
_INSTALLABLE: dict[str, str] = {
    "codex":  "@openai/codex",
    "claude": "@anthropic-ai/claude-code",
}
_COMPONENTS = {"ivyea-agent", "legacy", "hermes", "codex", "claude", "all"}
# ---------------------------------------------------------------------------
# Agent install — SSE stream
# ---------------------------------------------------------------------------

def _npm_bin() -> str | None:
    """Locate npm, searching PATH augmentations that systemd strips."""
    w = shutil.which("npm")
    if w:
        return w
    home = Path.home()
    candidates = [
        home / ".hermes" / "node" / "bin" / "npm",
        Path("/usr/local/bin/npm"),
        Path("/usr/bin/npm"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def _powershell_bin() -> str | None:
    return shutil.which("powershell") or shutil.which("powershell.exe") or shutil.which("pwsh")


def _runtime_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _ivyea_bin(root: Path | None = None) -> str | None:
    found = shutil.which("ivyea")
    if found:
        return found
    root = root or _runtime_root()
    candidates = [
        root / "server" / ".venv" / "bin" / "ivyea",
        root / "server" / ".venv" / "Scripts" / "ivyea.exe",
        Path(sys.executable).resolve().parent / "ivyea",
        Path(sys.executable).resolve().parent / "ivyea.exe",
        Path.home() / ".local" / "bin" / "ivyea",
    ]
    for c in candidates:
        if c.is_file() and (sys.platform == "win32" or os.access(c, os.X_OK)):
            return str(c)
    return None


def _ivyea_install_shell(root: Path) -> str:
    local = os.environ.get("IVYEA_AGENT_LOCAL", "").strip()
    sibling = root.parent / "ivyea-agent"
    if not local and sibling.is_dir():
        local = str(sibling)
    # **带上 [feishu] extra**：飞书接收端（卡片按钮回调 + 飞书对话）要用官方 SDK。
    # 不带的话，用户配完飞书、卡片也收到了，一点按钮什么都不发生——而他没有
    # 任何线索，因为缺的东西根本不在他机器上。装了它，接收端就跟着 agent 的
    # serve 自动跑起来，用户一个按钮都不用点。
    if local and Path(local).expanduser().is_dir():
        target = "-e " + shlex.quote(str(Path(local).expanduser()) + "[feishu]")
    else:
        repo = os.environ.get("IVYEA_AGENT_REPO", "https://github.com/Hector-xue/ivyea-agent.git")
        ref = os.environ.get("IVYEA_AGENT_REF", "main")
        target = shlex.quote(f"ivyea-agent[feishu] @ git+{repo}@{ref}")

    py = shlex.quote(sys.executable)
    ivyea = shlex.quote(_ivyea_bin(root) or str(Path(sys.executable).resolve().parent / "ivyea"))
    return (
        f"{py} -m pip install {target} && "
        'mkdir -p "$HOME/.ivyea/knowledge" "$HOME/.ivyea/models" && '
        f"({ivyea} self doctor || true) && "
        f"({ivyea} retrieval sync --json >/dev/null 2>&1 || true) && "
        f"({ivyea} self service-start --host 127.0.0.1 --port 8765 || true)"
    )


# GBrain 的安装脚本已移除。知识库现在由 IvyeaAgent 自带，GBrain 只剩尚未迁完的
# 旧读路径。它必须 pin 在某个 commit（上游 v0.35+ 改了配置 schema、废掉
# `init --pglite`），装的时候还要先拉 bun —— 对新用户是纯负担且经常装不上。


async def _component_install_stream(component: str) -> AsyncGenerator[str, None]:
    if component not in _COMPONENTS:
        yield f"ERROR: unknown component '{component}'. Supported: {', '.join(sorted(_COMPONENTS))}"
        yield "__ERROR__"
        return

    root = _runtime_root()
    script = root / "scripts" / "install-components.ps1"
    ps = _powershell_bin()
    if sys.platform.startswith("win"):
        if not script.is_file():
            yield f"ERROR: Windows installer not found: {script}"
            yield "__ERROR__"
            return
        if not ps:
            yield "ERROR: PowerShell not found. Please start SellerOS from a normal Windows environment."
            yield "__ERROR__"
            return
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Component", component]
    elif component in {"all", "ivyea-agent"}:
        cmd = ["bash", "-lc", _ivyea_install_shell(root)]
    elif component in {"legacy", "hermes"}:
        cmd = ["bash", "-lc", "curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash"]
    elif component in _INSTALLABLE:
        async for event in _npm_install_stream(component, _INSTALLABLE[component]):
            yield event
        return
    else:
        cmd = ["bash", "-lc", "curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash"]

    yield f"> {' '.join(cmd)}"
    env = {**os.environ}
    home = Path.home()
    extra = [
        str(root / "server" / ".venv" / "bin"),
        str(root / "server" / ".venv" / "Scripts"),
        str(home / ".bun" / "bin"),
        str(home / ".hermes" / "bin"),
        str(home / ".hermes" / "node" / "bin"),
        str(home / ".local" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
    ]
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in extra + env.get("PATH", "").split(os.pathsep) if p))
    env.setdefault("HOME", str(home))

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            **no_window_kwargs(),
        )
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                yield f"{line}"
        await proc.wait()
        if proc.returncode == 0:
            yield ""
            yield f"✓ {component} installed / repaired."
            yield "__DONE__"
        else:
            yield f"✗ installer exited with code {proc.returncode}"
            yield "__ERROR__"
    except Exception as exc:
        yield f"ERROR: {exc}"
        yield "__ERROR__"


async def _npm_install_stream(agent: str, package: str) -> AsyncGenerator[str, None]:
    npm = _npm_bin()
    if not npm:
        yield "ERROR: npm not found. Please install Node.js first."
        yield "Download: https://nodejs.org/"
        return

    # Build a rich PATH so npm can find node and write to the right global prefix.
    env = {**os.environ}
    home = Path.home()
    extra = [
        str(home / ".hermes" / "node" / "bin"),
        str(home / ".local" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
    ]
    path_parts = extra + env.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in path_parts if p))
    env.setdefault("HOME", str(home))

    cmd = [npm, "install", "-g", package]
    yield f"> {' '.join(cmd)}"

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            **no_window_kwargs(),
        )
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                yield f"{line}"
        await proc.wait()
        if proc.returncode == 0:
            yield ""
            yield f"✓ {package} installed successfully."
            yield "__DONE__"
        else:
            yield f"✗ npm exited with code {proc.returncode}"
            yield "__ERROR__"
    except Exception as exc:
        yield f"ERROR: {exc}"
        yield "__ERROR__"


async def _install_stream(agent: str) -> AsyncGenerator[str, None]:
    if agent in _COMPONENTS:
        async for event in _component_install_stream(agent):
            yield event
        return

    supported = sorted(_COMPONENTS)
    yield f"ERROR: unknown agent/component '{agent}'. Supported: {', '.join(supported)}"


# ── 路由用的业务入口（路由函数体原样下沉）──────────────────────────────

def setup_status():
    """Return whether the first-run wizard needs to run and what's configured."""
    from app.core.config import settings as _cfg
    from app.services.agent_backends import catalog, locate

    cfg = _hs.load()
    setup_done: bool = bool(cfg.get("setup_done"))

    # Password is either in hub_settings.json or the startup .env
    password_set: bool = bool(
        cfg.get("password_hash") or _cfg.admin_password_hash
    )

    # 五家都探测（键沿用老的执行器名：前端按 ivyea-agent 认 IvyeaAgent）
    agents_found = {catalog.runner_of(a): bool(locate.find(a)) for a in catalog.AGENTS}
    agents_found["ivyea-agent"] = agents_found.get("ivyea-agent") or bool(_ivyea_bin())
    any_agent_found = any(agents_found.values())
    from app.services import image_model

    # Trigger the wizard only for genuine fresh installs.
    needs_setup = not setup_done and not password_set

    return {
        "needs_setup": needs_setup,
        "setup_done": setup_done,
        "checks": {
            "password_set": password_set,
            "any_agent_found": any_agent_found,
            "agents": agents_found,
            "image_set": image_model.ready(),
        },
    }


def setup_complete():
    """Mark the first-run wizard as complete."""
    _hs.save({"setup_done": True})
    return {"ok": True}
