"""SellerOS 内置依赖的安装期兼容处理。默认只校验，不接触运行中的服务。"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import stat
import sys
import sysconfig
import tempfile
from types import SimpleNamespace

VERSION = "1.16.12"
MODELS_SHA256 = "ec3e2f37e212081ea1fc08fdb447dfb46bd6dd768f121d6d4468da4dd492a315"
POLICY_SHA256 = "babeedd00005b7d919959dae3b05e3a48349442c4efa00894da57f6034649492"
LOOP_SHA256 = "a82495a0f9157da88dd63b980f20e352a478aeb5fe5570a162d59f09ed99ca71"
TOOLS_SHA256 = "f53958870d2d13c459a27ab0a7d05fe8a9322c70c9d9fea745f04e9a31e86c1a"
UPSTREAM_IDENTITY = 'SYSTEM_PROMPT = """你是 Ivyea Agent：'.encode()
SELLER_IDENTITY = 'SYSTEM_PROMPT = """你是 SellerAgent，SellerOS 的内置助手：'.encode()
ANCHOR = rb"ivyea-ops\b|IVYEA_OPS|ivyea_ops|"
# 沿用原有的不区分大小写规则。下划线允许接配置键后缀，普通英文单词不应误命中。
EXTENDED = ANCHOR + rb"(?<![a-z0-9])(?:seller[-_]?(?:os|agent)|ivyeaops|ivyea[-_]?agent)(?![a-z0-9])|"


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("SellerAgent 兼容检查失败：" + reason)


def patched_policy(data: bytes) -> bytes:
    original = data.replace(EXTENDED, ANCHOR)
    digest = hashlib.sha256(original.replace(b"\r\n", b"\n")).hexdigest()
    require(digest == POLICY_SHA256 and original.count(ANCHOR) == 1,
            "policy.py 与审核版本不一致，请复核依赖后再构建")
    return original.replace(ANCHOR, EXTENDED)


def patched_identity(data: bytes) -> bytes:
    # 仅替换系统提示开头的自我介绍。保留其他提示、上游署名和工具协议。
    original = data.replace(SELLER_IDENTITY, UPSTREAM_IDENTITY)
    digest = hashlib.sha256(original.replace(b"\r\n", b"\n")).hexdigest()
    require(digest == LOOP_SHA256 and original.count(UPSTREAM_IDENTITY) == 1,
            "agent_loop.py 与审核版本不一致，请复核依赖后再构建")
    return original.replace(UPSTREAM_IDENTITY, SELLER_IDENTITY)


def patched_vision(data: bytes) -> bytes:
    # 在用户显式开关和传输协议检查之后，仅补实测过的精确组合。
    marker = b'    verdict = model_name_has_vision(str(mcfg.get("model") or ""))'
    probe = (b'    if (mcfg.get("provider"), api_mode, mcfg.get("model")) == '
             b'("openai-codex", "codex_responses", "gpt-6.3-astra"):\n        return True\n')
    if b"\r\n" in data:
        probe = probe.replace(b"\n", b"\r\n")
    original = data.replace(probe + marker, marker)
    require(hashlib.sha256(original.replace(b"\r\n", b"\n")).hexdigest() == MODELS_SHA256
            and original.count(marker) == 1, "models.py 与审核版本不一致，请复核依赖后再构建")
    return original.replace(marker, probe + marker)


def patched_tools(data: bytes) -> bytes:
    """仅适配固定版本的工作台回执、分页和后台进度，保留调用前的权限检查和原始回执。"""
    edits = (
        ('        res = ToolResult(True, _fit_result(fn(args or {}, ctx), ctx))',
         '''        res = ToolResult(True, _fit_result(fn(args or {}, ctx), ctx))
        if name in ("ivyea_ops_call_tool", "ivyea_ops_read_result", "ivyea_ops_list_tools") and res.text.startswith("{"):
            try:
                reply = json.loads(res.text)
            except ValueError:
                reply = None
            if isinstance(reply, dict) and reply.get("ok") is False:
                res = ToolResult(False, res.text)'''),
        ('    return ops_bridge.read_result(ctx, args or {})',
         '''    if args and not args.get("task_id"):
        try:
            if int(args.get("limit") or 0) > 5000:
                args = {**args, "limit": 5000}
        except (TypeError, ValueError):
            pass
    return ops_bridge.read_result(ctx, args or {})'''),
        ('        job = bg_agents.get(check, session)',
         '''        job = bg_agents.get(check, session)
        if job and job.background and not job.done.is_set():
            return f"{job.id} 仍在执行，完成后会自动返回。请继续其他工作，无需重复查询。"'''),
    )
    original = data.replace(b"\r\n", b"\n").decode()
    for before, after in edits:
        original = original.replace(after, before)
    require(hashlib.sha256(original.encode()).hexdigest() == TOOLS_SHA256
            and all(original.count(before) == 1 for before, _ in edits),
            "agent_tools.py 与审核版本不一致，请复核依赖后再构建")
    for before, after in edits:
        original = original.replace(before, after)
    return original.replace("\n", "\r\n" if b"\r\n" in data else "\n").encode()


def installed_policy() -> Path:
    dist = importlib.metadata.distribution("ivyea-agent")
    require(dist.version == VERSION, f"预期 {VERSION}，实际 {dist.version}")
    path = Path(dist.locate_file("ivyea_agent/policy.py"))
    root = Path(sysconfig.get_path("purelib")).resolve()
    spec = importlib.util.find_spec("ivyea_agent")
    require(path.is_file() and path.resolve() == root / "ivyea_agent/policy.py"
            and spec is not None and bool(spec.origin)
            and Path(spec.origin).resolve().parent == path.parent.resolve(),
            "请使用 SellerOS 独立环境内的非 editable 安装副本")
    return path


def verify_gate(path: Path) -> None:
    # 使用真实审批入口和本地回调。仅询问一个操作能否执行，不执行命令或写入业务文件。
    from ivyea_agent import agent_loop, agent_tools, permission, policy, tools_general

    require(Path(policy.__file__).resolve() == path.resolve(), "实际加载路径不匹配")
    require(Path(agent_tools.__file__).resolve() == path.with_name("agent_tools.py").resolve(),
            "工作台工具的实际加载路径不匹配")
    # 用内存回执验证真实派发路径，包含带业务失败字段的成功结果。
    for reply, expected in (('{"ok":false,"error":"bad_request"}', False),
                            ('{"ok":true,"value":{"ok":false}}', True)):
        result = agent_tools._dispatch_inner(lambda args, ctx: reply, "ivyea_ops_read_result", {}, SimpleNamespace())
        require(result.ok is expected and result.text == reply, "工作台工具失败回执判定不符")
    require(Path(agent_loop.__file__).resolve() == path.with_name("agent_loop.py").resolve()
            and agent_loop.SYSTEM_PROMPT.startswith("你是 SellerAgent，SellerOS 的内置助手："),
            "内置智能体的实际身份提示不匹配")
    for name in ("ivyea-ops", "IVYEA_OPS_TASK", "IvyeaOps", "IvyeaAgent", "seller-os",
                 "SELLER_OS_TASK", "SellerOS", "SellerAgent", "seller-agent", "seller_agent"):
        require(policy.touches_workbench(command=name)
                and policy.touches_workbench(paths=[f"/opt/{name}/config"]), name)

    prompts = []

    def deny(title, body, options, meta):
        prompts.append(meta["op_type"])
        require("session" not in dict(options), "不能整类放行工作台操作")
        return "deny"

    state = permission.PermissionState(accept_edits=True, prompt_fn=deny)
    ctx = SimpleNamespace(ops_bridge=True, perm=state)
    gate = tools_general._gate
    for name in ("ivyea-ops", "seller-os", "SELLER_OS_HOST", "SellerAgent"):
        ok, _ = gate(ctx, "run_command", name, {"command": name})
        require(not ok and prompts == ["run_command"], "命令未要求单次确认")
        prompts.clear()
    detail = {"path": "/opt/seller_os/config"}
    require(not gate(ctx, "write_file", "config", detail)[0] and prompts == ["write_file"],
            "文件写入未要求单次确认")
    state.prompt_fn = lambda *_: "approve"
    require(gate(ctx, "write_file", "config", detail)[0], "单次批准未生效")
    state.prompt_fn = None
    require(not gate(ctx, "write_file", "config", detail)[0], "无人确认时应拒绝")
    require(gate(ctx, "write_file", "report", {"path": "/reports/seller-orders.csv"})[0],
            "普通报告被额外拦截")


def replace_file(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        target = Path(tmp.name)
        tmp.write(content)
    try:
        target.chmod(stat.S_IMODE(path.stat().st_mode))
        target.replace(path)
    finally:
        target.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--apply", action="store_true", help="仅修改项目专用虚拟环境")
    flags.add_argument("--image-build", action="store_true", help="仅用于 SellerOS 镜像构建")
    args = parser.parse_args()
    path = installed_policy()
    loop = path.with_name("agent_loop.py")
    require(loop.is_file() and not loop.is_symlink(), "请检查 agent_loop.py 的安装路径")
    models = path.with_name("models.py")
    require(models.is_file() and not models.is_symlink(), "请检查 models.py 的安装路径")
    tools = path.with_name("agent_tools.py")
    require(tools.is_file() and not tools.is_symlink(), "请检查 agent_tools.py 的安装路径")
    changes = {}
    # 所有原件均核验通过后才开始写，兼容已安装旧版名称补丁的环境。
    for file, patch in ((path, patched_policy), (loop, patched_identity), (models, patched_vision),
                        (tools, patched_tools)):
        before = file.read_bytes()
        after = patch(before)
        if before != after:
            changes[file] = before, after
    if changes:
        require((args.apply and sys.prefix != sys.base_prefix)
                or (args.image_build and Path(__file__).resolve() == Path("/app/scripts/seller_agent_compat.py")),
                "当前环境未应用补丁，请在项目独立虚拟环境或镜像构建时安装")
    written = []
    try:
        for file, (_, after) in changes.items():
            replace_file(file, after)
            written.append(file)
        with tempfile.TemporaryDirectory() as home:
            os.environ.update(HOME=home, USERPROFILE=home, IVYEA_HOME=str(Path(home) / ".ivyea"))
            verify_gate(path)
            from ivyea_agent import models as installed
            cfg = {"provider": "openai-codex", "api_mode": "codex_responses", "model": "gpt-6.3-astra"}
            require(installed.model_has_vision(cfg) and not installed.model_has_vision(
                {**cfg, "model": "gpt-6.3-astra-text"}), "图像输入判定不符")
    except BaseException:
        for file in reversed(written):
            replace_file(file, changes[file][0])
        raise
    print(f"SellerAgent / IvyeaAgent {VERSION} 身份提示、新旧名称和审批验证通过")


if __name__ == "__main__":
    main()
