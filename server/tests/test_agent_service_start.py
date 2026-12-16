"""The web backend starts a separate, locally installed Agent service."""
from app.services import ivyea_agent_service as svc


def test_service_start_does_not_capture_through_pipes():
    """启动 agent 的那条命令**不能用管道捕获输出**。

    `ivyea self service-start` 会起一个守护进程，而 Windows 上守护进程会继承管道的
    写端 —— `subprocess.run` 的 reader 线程永远等不到 EOF，连它自己 18 秒的 timeout
    都会越过去，调用方永久卡死。

    实测代价：Windows CI 上整个测试作业挂了 25 分钟（堆栈停在 `_readerthread`），
    而 GitHub 的日志要等作业结束才可读，挂着的时候什么线索都拿不到。
    对真实用户就是"点一下，页面再也不响应"。

    正解是落临时文件：守护进程照样可以持有文件句柄，但这边不必等任何人。
    """
    import inspect

    src = inspect.getsource(svc.start_local_service)
    assert "capture_output=True" not in src, "启动命令不能用 capture_output（Windows 会挂死）"
    assert "subprocess.PIPE" not in src, "启动命令不能接管道（Windows 会挂死）"
    assert "tempfile" in src or "TemporaryFile" in src, "输出应落临时文件"


def test_start_only_launches_installed_service(monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return svc.subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(svc, "_service_bind", lambda: ("127.0.0.1", 18765))
    monkeypatch.setattr(svc, "_find_ivyea_cli", lambda: "/test/ivyea")
    monkeypatch.setattr(svc, "_token", lambda: "")
    monkeypatch.setattr(svc.subprocess, "run", run)
    assert svc.start_local_service()["ok"]
    assert calls == [["/test/ivyea", "self", "service-start", "--host", "127.0.0.1", "--port", "18765"]]


def test_bundled_cli_takes_priority_over_other_installs(tmp_path, monkeypatch):
    """安装时校验的副本必须也是本机服务、会话和审计实际选中的副本。"""
    from app.agents import ivyea_driver
    from app.services.agent_backends import locate

    binary = tmp_path / ("ivyea.exe" if locate.sys.platform == "win32" else "ivyea")
    binary.touch(mode=0o755)
    monkeypatch.setattr(locate.sysconfig, "get_path", lambda key: str(tmp_path))
    monkeypatch.setattr(locate.shutil, "which", lambda *a, **kw: "/other/ivyea")
    assert locate.find("ivyea") == str(binary)
    assert ivyea_driver._ivyea_bin() == str(binary)
    assert svc._find_ivyea_cli() == str(binary)
    binary.unlink()
    assert svc._find_ivyea_cli() == "/other/ivyea"
