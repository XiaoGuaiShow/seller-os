"""构建脚本的离线契约。真实运行时的审批校验在安装和镜像构建时执行。"""
import hashlib
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/seller_agent_compat.py"


def test_installers_run_the_same_approval_check():
    version = runpy.run_path(str(SCRIPT))["VERSION"]
    assert (ROOT / "deploy/ivyea-agent.ref").read_text(encoding="utf-8").strip() == f"v{version}"
    assert "scripts/seller_agent_compat.py --image-build" in (ROOT / "Dockerfile").read_text(encoding="utf-8")
    setup = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    assert setup.index('seller_agent_compat.py" --apply') < setup.index('self service-start')


def test_installer_rejects_drift_and_is_idempotent(monkeypatch):
    patch = runpy.run_path(str(SCRIPT))["patched_policy"]
    before = b"before " + patch.__globals__["ANCHOR"] + b" after\n"
    with pytest.raises(RuntimeError, match="policy.py"):
        patch(before)
    monkeypatch.setitem(patch.__globals__, "POLICY_SHA256", hashlib.sha256(before).hexdigest())
    for source in (before, before.replace(b"\n", b"\r\n")):
        changed = patch(source)
        assert changed != source and patch(changed) == changed
        with pytest.raises(RuntimeError, match="policy.py"):
            patch(changed + b"# other build")


def test_identity_only_changes_the_intro(monkeypatch):
    patch = runpy.run_path(str(SCRIPT))["patched_identity"]
    original = 'SYSTEM_PROMPT = """你是 Ivyea Agent：保留文档 Ivyea Agent 与 ivyea_ops"""\n'.encode()
    monkeypatch.setitem(patch.__globals__, "LOOP_SHA256", hashlib.sha256(original).hexdigest())
    for data in (original, original.replace(b"\n", b"\r\n")):
        changed = patch(data)
        assert changed == data.replace(b"Ivyea Agent", "SellerAgent，SellerOS 的内置助手".encode(), 1)
        assert patch(changed) == changed
        with pytest.raises(RuntimeError, match="agent_loop.py"):
            patch(changed + b"# unknown version")


def test_failed_check_restores_all_files(tmp_path, monkeypatch):
    main = runpy.run_path(str(SCRIPT))["main"]
    env = main.__globals__
    policy = tmp_path / "policy.py"
    loop = tmp_path / "agent_loop.py"
    policy.write_bytes(b"policy")
    loop.write_bytes(b"loop")
    models = tmp_path / "models.py"
    models.write_bytes(b"models")
    tools = tmp_path / "agent_tools.py"
    tools.write_bytes(b"tools")
    monkeypatch.setitem(env, "installed_policy", lambda: policy)
    for fn in ("patched_policy", "patched_identity", "patched_vision", "patched_tools"):
        monkeypatch.setitem(env, fn, lambda data: data + b"-patched")
    monkeypatch.setattr(env["sys"], "argv", [str(SCRIPT), "--apply"])
    monkeypatch.setattr(env["sys"], "prefix", str(tmp_path))
    for key in ("HOME", "USERPROFILE", "IVYEA_HOME"):
        monkeypatch.setenv(key, str(tmp_path))

    def reject(path):
        assert path.read_bytes() == b"policy-patched"
        assert loop.read_bytes() == b"loop-patched"
        assert tools.read_bytes() == b"tools-patched"
        raise RuntimeError("verification failed")

    monkeypatch.setitem(env, "verify_gate", reject)
    with pytest.raises(RuntimeError, match="verification failed"):
        main()
    assert policy.read_bytes() == b"policy" and loop.read_bytes() == b"loop"
    assert tools.read_bytes() == b"tools"


def test_vision_patch_is_pinned_exact_and_idempotent(monkeypatch):
    patch = runpy.run_path(str(SCRIPT))["patched_vision"]
    data = b'    verdict = model_name_has_vision(str(mcfg.get("model") or ""))\n'
    monkeypatch.setitem(patch.__globals__, "MODELS_SHA256", hashlib.sha256(data).hexdigest())
    for original in (data, data.replace(b"\n", b"\r\n")):
        changed = patch(original)
        assert b'== ("openai-codex", "codex_responses", "gpt-6.3-astra")' in changed
        assert patch(changed) == changed
        with pytest.raises(RuntimeError, match="models.py"):
            patch(changed + b"# unknown")
