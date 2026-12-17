"""备份 / 校验 / 恢复。

这批守的是"数据真的拿得回来"，以及三条容易被忽略的：
  · WAL 里还没落盘的事务不能丢（所以必须用在线备份而不是 cp）；
  · 备份包里不能有可用的明文凭据（老装机盘上可能还是明文）；
  · 别人给的备份包里的 ``../`` 不能解压穿越出去。
"""
from __future__ import annotations

import json
import sqlite3
import zipfile

import pytest

from app.core import backup, secrets

SECRET = "sk-livekey1234567890ABCDEFghij"
PASSPHRASE = "correct horse battery staple"


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    conn = sqlite3.connect(tmp_path / "biz.sqlite3")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, asin TEXT)")
    conn.executemany("INSERT INTO orders(asin) VALUES(?)", [("B01",), ("B02",), ("B03",)])
    conn.commit()
    conn.close()

    (tmp_path / "hub_settings.json").write_text(
        json.dumps({"deepseek_api_key": SECRET, "hermes_base_url": "http://x"}),
        encoding="utf-8")
    (tmp_path / "imagegen-jobs").mkdir()
    (tmp_path / "imagegen-jobs" / "big.png").write_bytes(b"x" * 2048)
    return tmp_path


def _names(path):
    with zipfile.ZipFile(path) as zf:
        return set(zf.namelist())


# ── 备份内容 ────────────────────────────────────────────────────────────

def test_backup_contains_databases_and_config(data_dir):
    names = _names(backup.create(data_dir=data_dir))
    assert "db/biz.sqlite3" in names
    assert "files/hub_settings.json" in names
    assert backup.MANIFEST in names


def test_wal_and_shm_are_not_included(data_dir):
    """在线备份产出的是一致快照，包里不该有 -wal/-shm（带了反而会造成不一致）。"""
    (data_dir / "biz.sqlite3-wal").write_bytes(b"junk")
    (data_dir / "biz.sqlite3-shm").write_bytes(b"junk")
    names = _names(backup.create(data_dir=data_dir))
    assert not any(n.endswith(("-wal", "-shm")) for n in names)


def test_media_is_excluded_by_default(data_dir):
    """data 目录实测 429MB，其中大头是可再生的图片 —— 默认不收。"""
    assert not any("imagegen-jobs" in n for n in _names(backup.create(data_dir=data_dir)))
    assert any("imagegen-jobs" in n
               for n in _names(backup.create(data_dir=data_dir, include_media=True)))


def test_backup_never_swallows_other_backups_or_itself(data_dir):
    """备份包默认就落在 data/backups。如果那个目录被当成普通媒体目录收进去，
    开了 include_media 之后每个新包都会装进此前所有的包（体积滚雪球），还会把
    **正在写的这个包自己**的半成品读进去 —— 压缩流已经开着，文件就在磁盘上长。
    """
    old = data_dir / "backups"
    old.mkdir(exist_ok=True)
    (old / "seller-os-backup-20200101-000000.zip").write_bytes(b"P" * 5000)

    names = _names(backup.create(data_dir=data_dir, include_media=True))
    assert any(n.startswith("files/imagegen-jobs/") for n in names)   # 媒体确实收了
    assert not [n for n in names if "backups/" in n], f"备份把备份收进去了：{names}"


def test_backup_excludes_its_own_output_dir_even_when_relocated(data_dir):
    """用户可以把输出目录指到 data_dir 里的别处，同样不能收自己。"""
    out = data_dir / "exports"
    names = _names(backup.create(out, data_dir=data_dir, include_media=True))
    assert not [n for n in names if "files/exports/" in n]


def test_backup_never_carries_plaintext_credentials(data_dir):
    """老装机盘上可能还是明文；直接塞进备份等于把密钥随备份一起发出去。"""
    path = backup.create(data_dir=data_dir)
    assert SECRET.encode() not in path.read_bytes()

    with zipfile.ZipFile(path) as zf:
        cfg = json.loads(zf.read("files/hub_settings.json").decode("utf-8"))
    assert cfg["deepseek_api_key"].startswith("enc:v1:")
    assert cfg["hermes_base_url"] == "http://x"       # 非凭据保持可读


def test_master_key_only_travels_when_a_passphrase_is_given(data_dir):
    secrets.master_key()          # 生成 .master.key

    plain = backup.create(data_dir=data_dir)
    assert "secrets/master.key.enc" not in _names(plain)
    assert backup.inspect(plain)["master_key_included"] is False

    sealed = backup.create(data_dir=data_dir, passphrase=PASSPHRASE)
    assert "secrets/master.key.enc" in _names(sealed)
    # 主密钥即使带上也必须是密文
    raw_key = (data_dir / ".master.key").read_bytes()
    assert raw_key not in sealed.read_bytes()


# ── 校验 ────────────────────────────────────────────────────────────────

def test_inspect_accepts_a_good_backup(data_dir):
    report = backup.inspect(backup.create(data_dir=data_dir, passphrase=PASSPHRASE))
    assert report["ok"] is True
    assert report["manifest"]["format"] == backup.FORMAT_VERSION


def test_missing_master_key_is_a_warning_not_a_failure(data_dir):
    """没带密钥仍然是个可用的备份 —— 只是恢复后要重填 key。"""
    report = backup.inspect(backup.create(data_dir=data_dir))
    assert report["ok"] is True
    assert any("主密钥" in p for p in report["problems"])


def test_inspect_detects_tampering(data_dir, tmp_path):
    path = backup.create(data_dir=data_dir)
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(broken, "w") as dst:
        for name in src.namelist():
            blob = src.read(name)
            if name == "files/hub_settings.json":
                blob = b'{"tampered": true}'
            dst.writestr(name, blob)
    report = backup.inspect(broken)
    assert report["ok"] is False
    assert any("损坏" in p for p in report["problems"])


def test_inspect_rejects_a_non_backup_zip(tmp_path):
    junk = tmp_path / "junk.zip"
    with zipfile.ZipFile(junk, "w") as zf:
        zf.writestr("hello.txt", "hi")
    assert backup.inspect(junk)["ok"] is False


# ── 恢复 ────────────────────────────────────────────────────────────────

def test_restore_roundtrip_preserves_every_row(data_dir, tmp_path):
    path = backup.create(data_dir=data_dir, passphrase=PASSPHRASE)

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    report = backup.restore(path, passphrase=PASSPHRASE, dry_run=False, data_dir=fresh)
    assert report["ok"] and report["restored"] >= 2

    conn = sqlite3.connect(fresh / "biz.sqlite3")
    rows = [r[0] for r in conn.execute("SELECT asin FROM orders ORDER BY id")]
    conn.close()
    assert rows == ["B01", "B02", "B03"], "恢复后数据对不上"


def test_restore_recovers_secrets_when_the_passphrase_is_supplied(data_dir, tmp_path):
    from app.core import hub_settings

    hub_settings.save({"deepseek_api_key": SECRET})
    path = backup.create(data_dir=data_dir, passphrase=PASSPHRASE)

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    backup.restore(path, passphrase=PASSPHRASE, dry_run=False, data_dir=fresh)

    from app.core.config import settings
    settings.data_dir = fresh
    assert hub_settings.get("deepseek_api_key") == SECRET, "带口令的备份必须能完整恢复"


def test_dry_run_is_the_default_and_changes_nothing(data_dir, tmp_path):
    path = backup.create(data_dir=data_dir)
    fresh = tmp_path / "fresh"
    fresh.mkdir()

    report = backup.restore(path, data_dir=fresh)       # 不传 dry_run
    assert report["dry_run"] is True
    assert report["restored"] == 0
    assert list(fresh.iterdir()) == [], "干跑不该写任何文件"


def test_dry_run_reports_what_would_be_overwritten(data_dir):
    path = backup.create(data_dir=data_dir)
    report = backup.restore(path, data_dir=data_dir)
    assert not report["ok"] and "biz.sqlite3" in report["will_overwrite"]


def test_wrong_passphrase_fails_closed(data_dir, tmp_path):
    path = backup.create(data_dir=data_dir, passphrase=PASSPHRASE)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    report = backup.restore(path, passphrase="猜错的口令", dry_run=False, data_dir=fresh)
    assert report["ok"] is False
    assert any("口令" in p for p in report["problems"])
    assert list(fresh.iterdir()) == [], "口令不对时不该写进去一半"


def test_sealed_backup_without_passphrase_is_refused(data_dir, tmp_path):
    path = backup.create(data_dir=data_dir, passphrase=PASSPHRASE)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    report = backup.restore(path, dry_run=False, data_dir=fresh)
    assert report["ok"] is False


def test_restore_blocks_zip_path_traversal(data_dir, tmp_path):
    """别人给的备份包不能无条件信 —— ../ 是经典的解压穿越写法。"""
    path = backup.create(data_dir=data_dir)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(evil, "w") as dst:
        manifest = json.loads(src.read(backup.MANIFEST).decode("utf-8"))
        payload = b"pwned"
        import hashlib
        manifest["entries"].append({
            "path": "files/../../escaped.txt", "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest()})
        for name in src.namelist():
            if name != backup.MANIFEST:
                dst.writestr(name, src.read(name))
        dst.writestr("files/../../escaped.txt", payload)
        dst.writestr(backup.MANIFEST, json.dumps(manifest))

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    backup.restore(evil, dry_run=False, data_dir=fresh)
    assert not (tmp_path.parent / "escaped.txt").exists()
    assert not (tmp_path / "escaped.txt").exists()


# ── 保留策略 ────────────────────────────────────────────────────────────

def test_daily_rotation_keeps_published_even_if_old_file_is_dated_ahead(data_dir):
    import os

    manual = backup.create(passphrase=PASSPHRASE)
    old = [backup.create(daily=True) for _ in range(7)]
    new = backup.create(daily=True)
    os.utime(old[0], (new.stat().st_mtime + 3600,) * 2)
    assert backup.prune(keep=1, daily=True, published=new) == 7
    assert set(new.parent.iterdir()) == {new, manual}
    assert backup.inspect(new)["ok"]


@pytest.mark.parametrize("missing", [True, False])
def test_daily_rotation_keeps_previous_if_new_unavailable(data_dir, missing):
    old = [backup.create(daily=True) for _ in range(2)]
    new = backup.create(daily=True)
    if missing:
        new.unlink()
    else:
        new.write_bytes(b"truncated")
    with pytest.raises(RuntimeError, match="停止轮换"):
        backup.prune(keep=1, daily=True, published=new)
    assert all(backup.inspect(p)["ok"] for p in old)


def test_daily_rotation_reports_unlink_failure(data_dir, monkeypatch):
    old = backup.create(daily=True)
    new = backup.create(daily=True)
    unlink = type(old).unlink

    def fail_old(path, *args, **kwargs):
        if path == old:
            raise PermissionError("read only")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(type(old), "unlink", fail_old)
    with pytest.raises(RuntimeError, match="删除旧备份失败"):
        backup.prune(keep=1, daily=True, published=new)
    assert backup.inspect(old)["ok"] and backup.inspect(new)["ok"]


def test_prune_keeps_the_newest_n_in_group_only(data_dir):
    import os

    complete = backup.create(passphrase=PASSPHRASE)
    manual = backup.create()
    legacy = complete.with_name("seller-os-backup-20260101-000000.zip")
    legacy.write_bytes(complete.read_bytes())
    made = [backup.create(daily=True) for _ in range(6)]
    for i, p in enumerate(made):
        os.utime(p, (100 + i,) * 2)
    made[-1].write_bytes(b"truncated")
    assert backup.prune(keep=0, daily=True) == 0
    assert backup.prune(keep=2, daily=True) == 3
    assert set(complete.parent.iterdir()) == {complete, legacy, manual, *made[-3:]}
    assert backup.inspect(legacy)["ok"]
    assert backup.prune(keep=1) == 0
    assert complete.read_bytes() == legacy.read_bytes()


def test_same_second_cannot_overwrite_an_earlier_package(data_dir, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    monkeypatch.setattr(backup, "datetime", Mock(now=Mock(return_value=datetime(2026, 1, 1))))
    first = backup.create()
    original = first.read_bytes()
    (data_dir / "new.txt").write_text("updated")
    second = backup.create()
    assert first != second and first.read_bytes() == original
    assert "files/new.txt" in _names(second)


@pytest.mark.parametrize("suffix", [".db", ".sqlite3", ".sqlite"])
def test_nested_databases_have_independent_committed_snapshots(data_dir, suffix):
    from contextlib import ExitStack, closing

    with ExitStack() as stack:
        for user in ("one", "two"):
            folder = data_dir / "users" / user
            folder.mkdir(parents=True)
            db = stack.enter_context(closing(sqlite3.connect(folder / ("history" + suffix))))
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE history(value TEXT)")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("INSERT INTO history VALUES(?)", (user,))
            db.commit()
            db.execute("INSERT INTO history VALUES('uncommitted')")
        archive = backup.create(dest_dir=data_dir / "users" / "archives")
    fresh = data_dir / "restored"
    assert backup.restore(archive, dry_run=False, data_dir=fresh)["ok"]
    for user in ("one", "two"):
        with closing(sqlite3.connect(fresh / "users" / user / ("history" + suffix))) as db:
            assert db.execute("SELECT value FROM history").fetchall() == [(user,)]


@pytest.mark.parametrize("failure", ["database", "settings", "encryption", "publish", "verify"])
def test_faults_do_not_publish_or_prune(data_dir, monkeypatch, failure):
    from app.routers import health

    old = backup.create()
    original = old.read_bytes()

    def stop(*args, **kwargs):
        raise OSError("simulated I/O failure")

    if failure == "database":
        nested = data_dir / "users"
        nested.mkdir()
        (nested / "bad.db").write_bytes(b"not a SQLite file")
    elif failure == "settings":
        (data_dir / "hub_settings.json").write_text("{")
    elif failure == "encryption":
        monkeypatch.setattr(secrets, "encrypt_mapping", stop)
    elif failure == "publish":
        monkeypatch.setattr(backup.os, "replace", stop)
    else:
        monkeypatch.setattr(backup, "inspect", lambda path: {"ok": False})
    monkeypatch.setattr(backup, "prune", lambda **kw: pytest.fail("失败时不应轮换"))
    with pytest.raises(health.HTTPException) as caught:
        health.backup_create(health.BackupBody(keep=1), _admin="admin")
    assert caught.value.status_code == 500
    assert list(old.parent.iterdir()) == [old] and old.read_bytes() == original


def test_encrypted_settings_must_not_get_a_replacement_key(data_dir):
    config = data_dir / "hub_settings.json"
    config.write_text(json.dumps({"api_key": secrets.encrypt(SECRET)}))
    key = data_dir / ".master.key"
    key.unlink()
    with pytest.raises(RuntimeError, match="hub_settings"):
        backup.create(passphrase=PASSPHRASE)
    assert not key.exists()
    assert not list((data_dir / "backups").iterdir())


@pytest.mark.parametrize("fault", ["no_key", "key_cut", "duplicate", "bad_size", "unlisted", "stale_wal"])
def test_inconsistent_manifests_stop_before_writing(data_dir, fault):
    src = backup.create(passphrase=PASSPHRASE)
    bad = data_dir / "bad.zip"
    with zipfile.ZipFile(src) as original, zipfile.ZipFile(bad, "w") as modified:
        manifest = json.loads(original.read(backup.MANIFEST))
        for name in original.namelist():
            if name == backup.MANIFEST:
                continue
            payload = original.read(name)
            if name == "secrets/master.key.enc":
                if fault == "no_key":
                    continue
                if fault == "key_cut":
                    payload = payload[:12]
            modified.writestr(name, payload)
        if fault == "duplicate":
            manifest["entries"].append(manifest["entries"][0])
        if fault == "bad_size":
            manifest["total_bytes"] += 1
        if fault == "unlisted":
            modified.writestr("files/extra", b"x")
        if fault == "stale_wal":
            import hashlib
            modified.writestr("files/biz.sqlite3-wal", b"x")
            manifest["entries"].append({"path": "files/biz.sqlite3-wal", "bytes": 1,
                                        "sha256": hashlib.sha256(b"x").hexdigest()})
            manifest["total_bytes"] += 1
        modified.writestr(backup.MANIFEST, json.dumps(manifest))
    target = data_dir / "new"
    assert not backup.inspect(bad)["ok"]
    assert not backup.restore(bad, passphrase=PASSPHRASE, dry_run=False, data_dir=target)["ok"]
    assert not target.exists()


def test_restore_rejects_even_a_lone_stale_wal(data_dir):
    path = backup.create()
    target = data_dir / "other"
    target.mkdir()
    stale = target / "biz.sqlite3-wal"
    stale.write_bytes(b"old")
    for dry in (True, False):
        result = backup.restore(path, data_dir=target, dry_run=dry)
        assert not result["ok"] and any("空目录" in p for p in result["problems"])
        assert list(target.iterdir()) == [stale] and stale.read_bytes() == b"old"


def test_interrupted_restore_exposes_no_partial_data(data_dir, monkeypatch):
    from pathlib import Path

    path = backup.create()
    target = data_dir / "other"
    target.mkdir()
    original_open = Path.open
    interrupted = []

    def fail_second(self, mode="r", *args, **kwargs):
        if mode == "xb" and self.name == "hub_settings.json":
            assert (self.parent / "biz.sqlite3").is_file()
            interrupted.append(self.name)
            raise OSError("disk full")
        return original_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_second)
    result = backup.restore(path, data_dir=target, dry_run=False)
    assert interrupted == ["hub_settings.json"]
    assert not result["ok"] and result["restored"] == 0
    assert not list(target.iterdir()) and not list(data_dir.glob(".restore-*"))


# ── 接口 ────────────────────────────────────────────────────────────────

def test_backup_endpoints_require_admin():
    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    assert c.post("/api/admin/backup", json={}).status_code in (401, 403)
    assert c.get("/api/admin/backups").status_code in (401, 403)
    assert c.post("/api/admin/restore", json={"path": "x"}).status_code in (401, 403)


def test_restore_endpoint_refuses_to_execute_without_confirm(data_dir):
    """恢复不可逆：干跑报告和执行之间必须隔着一次有意识的确认。"""
    from fastapi.testclient import TestClient

    from app.core import security as sec
    from app.main import app

    from app import main as main_mod

    path = backup.create(data_dir=data_dir)
    app.dependency_overrides[sec.require_admin] = lambda: "admin"
    # POST 到 /api/ 会先过 CSRF Origin 守卫；不带 Origin 会被它 403 掉，
    # 那样测出来的就不是"确认开关"而是守卫本身。
    origin = next(iter(main_mod._ALLOWED), "http://testserver")
    hdr = {"Origin": origin}
    try:
        c = TestClient(app)
        r = c.post("/api/admin/restore", json={"path": str(path), "dry_run": False}, headers=hdr)
        assert r.status_code == 400, r.text
        assert "confirm" in r.text

        ok = c.post("/api/admin/restore", json={"path": str(path)}, headers=hdr)  # 默认干跑
        assert ok.status_code == 200, ok.text
        assert ok.json()["dry_run"] is True
    finally:
        app.dependency_overrides.pop(sec.require_admin, None)
