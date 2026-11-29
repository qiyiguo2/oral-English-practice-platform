# scripts/manage_admin.py
"""管理员账户管理：查看、授予、收回 /admin 的访问权限。

用法（项目根目录）：
    python scripts/manage_admin.py list                # 谁是管理员、一共有几个账号
    python scripts/manage_admin.py grant teacher       # 把 teacher 升为管理员
    python scripts/manage_admin.py revoke teacher      # 收回权限（至少保留一个管理员）

线上（部署机）要以服务账号跑，否则写不进 /opt/english-practice/app/data/app.db：
    sudo -u englishapp /opt/english-practice/venv/bin/python \
        /opt/english-practice/app/scripts/manage_admin.py grant teacher

is_admin 只是 users 表里的一列，改完**不需要重启服务**：每个请求都现查账号。
第一次在有老数据的库上跑这个脚本会顺手补上 is_admin 列（和 init_db.py 的迁移等价），
所以「先 grant、后跑 init_db」也不会踩到 no such column。
"""
import argparse
import os
import sqlite3
import sys

# Windows 控制台默认 GBK，和 manage_invite.py / init_db.py 保持一致
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import db                                              # noqa: E402


def _connect():
    path = db.DB_PATH
    if not os.path.isfile(path):
        sys.exit("数据库不存在：%s\n先跑 scripts/init_db.py 建库。" % path)
    conn = db.connect(path)
    conn.row_factory = sqlite3.Row
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if not columns:
        conn.close()
        sys.exit("users 表不存在：%s\n先跑 scripts/init_db.py 建库。" % path)
    if "is_admin" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        conn.commit()
        print("已为老库补上 is_admin 列（等价于 init_db.py 的迁移）")
    return conn


def _find(conn, username):
    return conn.execute(
        "SELECT id, username, nickname, is_admin FROM users WHERE username = ?",
        ((username or "").strip(),),
    ).fetchone()


def cmd_list(args):
    conn = _connect()
    total = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    admins = conn.execute("SELECT COUNT(*) AS c FROM users WHERE is_admin = 1").fetchone()["c"]
    print("数据库：%s" % db.DB_PATH)
    print("账号 %d 个，其中管理员 %d 个\n" % (total, admins))
    rows = conn.execute(
        "SELECT id, username, nickname, is_admin, created_at FROM users "
        "ORDER BY is_admin DESC, id"
    ).fetchall()
    for row in rows:
        print("  %-6s %-20s %-20s %s" % (
            "管理员" if row["is_admin"] else "学生",
            row["username"], row["nickname"] or "", row["created_at"] or ""))
    conn.close()


def cmd_grant(args):
    conn = _connect()
    row = _find(conn, args.username)
    if not row:
        conn.close()
        sys.exit("没有这个账号：%s" % args.username)
    if row["is_admin"]:
        print("%s 已经是管理员了，不需要重复设置。" % row["username"])
    else:
        conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (row["id"],))
        conn.commit()
        print("%s 已升为管理员：登录后导航栏会出现「管理」，入口是 /admin。" % row["username"])
    conn.close()


def cmd_revoke(args):
    conn = _connect()
    row = _find(conn, args.username)
    if not row:
        conn.close()
        sys.exit("没有这个账号：%s" % args.username)
    if not row["is_admin"]:
        print("%s 本来就不是管理员。" % row["username"])
    else:
        admins = conn.execute("SELECT COUNT(*) AS c FROM users WHERE is_admin = 1").fetchone()["c"]
        if admins <= 1:
            conn.close()
            sys.exit("这是最后一个管理员，收回后就没人能进 /admin 了；"
                     "先 grant 另一个账号，再 revoke 这个。")
        conn.execute("UPDATE users SET is_admin = 0 WHERE id = ?", (row["id"],))
        conn.commit()
        print("已收回 %s 的管理员权限。" % row["username"])
    conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="管理员账户管理（/admin 权限）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出所有账号及管理员标记")
    p_list.set_defaults(func=cmd_list)

    p_grant = sub.add_parser("grant", help="把某个账号升为管理员")
    p_grant.add_argument("username")
    p_grant.set_defaults(func=cmd_grant)

    p_revoke = sub.add_parser("revoke", help="收回某个账号的管理员权限")
    p_revoke.add_argument("username")
    p_revoke.set_defaults(func=cmd_revoke)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except sqlite3.Error as exc:
        sys.exit("数据库操作失败：%s\n  路径：%s\n  部署机上要用服务账号跑（rocky 对它没写权限）：\n"
                 "    sudo -u englishapp /opt/english-practice/venv/bin/python "
                 "/opt/english-practice/app/scripts/manage_admin.py ..." % (exc, db.DB_PATH))


if __name__ == "__main__":
    main()
