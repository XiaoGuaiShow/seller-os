"""Print a deployment binding after verifying an existing TradeOS association."""
from app.core.config import settings
from app.core.host_access import binding


def main() -> None:
    """Read an existing link only. Display no email, credentials or raw subject."""
    import argparse
    import sqlite3
    from contextlib import closing

    from app.core import tradeos, users

    parser = argparse.ArgumentParser(description="仅对已核实的 SellerOS 数字账号生成主机绑定值")
    parser.add_argument("uid", type=int)
    uid = parser.parse_args().uid
    issuer = settings.tradeos_issuer
    if not tradeos.configured() or not users._DB.is_file() or users._DB.is_symlink():
        raise SystemExit("请先核对 TradeOS 配置和本机关联库")
    with closing(sqlite3.connect(users._DB.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        row = users.read_link(conn, uid, issuer)
    if not row or not tradeos.task_account_active(row[0]):
        raise SystemExit("无法核实有效的统一账号")
    print(binding(uid, issuer, row[0]))  # noqa: T201


if __name__ == "__main__":
    main()
