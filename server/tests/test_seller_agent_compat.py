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
