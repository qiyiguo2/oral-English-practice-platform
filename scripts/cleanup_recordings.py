# scripts/cleanup_recordings.py
"""清理没有被任何练习记录引用的录音文件（孤儿录音）。

孤儿怎么来的：练习做到一半关掉页面、刷新、或者交卷请求失败 —— 录音已经传到
服务器，但 practice_records 里没有那一行，这个文件以后不会被任何页面访问到。
长期不清理，录音目录只会一直变大。

安全规则（宁可漏删，不可错删）：
- 只动文件名符合 services/recordings.NAME_RE 的文件（u<uid>_<12 位 hex>.<ext>）；
  其他文件一律不删，只列出来，比如手工放进目录的说明文件。
- 库里 practice_records.recording_path 引用到的文件不删。按文件名比对，
  所以历史遗留的绝对路径、Windows 反斜杠路径也能认出来。
- 比 --days 天新的孤儿不删（默认 7 天）：练习做到一半的录音可能还没交卷，
  也可能学生正准备接着做。
- 默认只报告，不动手；加 --delete 才真删。

用法（在项目根目录）：
    python scripts/cleanup_recordings.py                 # 只报告
    python scripts/cleanup_recordings.py --days 3        # 3 天前的孤儿才算
    python scripts/cleanup_recordings.py --delete        # 真删

部署机上用 englishapp 身份跑（数据库和录音目录都归它）：
    sudo -u englishapp /opt/english-practice/venv/bin/python \\
        /opt/english-practice/app/scripts/cleanup_recordings.py
"""
import argparse
import os
import sqlite3
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from db import connect, resolve_db_path, resolve_recording_dir  # noqa: E402
from services import recordings as recording_files  # noqa: E402


def referenced_names(conn):
    """库里还引用着的录音文件名集合。

    存的是相对路径（data/recordings/u1_xxx.webm），但老库可能有绝对路径，
    统一取最后一段再比。
    """
    try:
        rows = conn.execute(
            "SELECT DISTINCT recording_path FROM practice_records "
            "WHERE recording_path IS NOT NULL AND recording_path != ''"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        raise SystemExit("读不到 practice_records 表（%s），请先执行 scripts/init_db.py" % exc)
    names = set()
    for (path,) in rows:
        name = str(path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if name:
            names.add(name)
    return names


def plan(directory, referenced, days=7.0, now=None):
    """把录音目录里的文件分成四类，返回 {类别: [(文件名, 字节数), ...]}。

    deletable  符合命名规则、库里没引用、且够旧的 —— 清理候选
    fresh      符合命名规则、没被引用，但太新（可能还没交卷）
    referenced 库里引用着，无论多旧都不删
    unknown    不符合命名规则，一律不碰
    """
    now = time.time() if now is None else now
    cutoff = now - max(0.0, float(days)) * 86400
    result = {"deletable": [], "fresh": [], "referenced": [], "unknown": []}

    if not os.path.isdir(directory):
        return result

    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_file():
                    result["unknown"].append((entry.name, 0))
                    continue
                size = entry.stat(follow_symlinks=False).st_size
                mtime = entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                # 刚被其它进程删掉、或权限不够读 stat：不认识就不碰
                result["unknown"].append((entry.name, 0))
                continue

            if not recording_files.NAME_RE.match(entry.name):
                result["unknown"].append((entry.name, size))
            elif entry.name in referenced:
                result["referenced"].append((entry.name, size))
            elif mtime > cutoff:
                result["fresh"].append((entry.name, size))
            else:
                result["deletable"].append((entry.name, size))
    return result


def _human(size):
    """给运维看的体积，KB/MB 够用了。"""
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1024.0 / 1024.0)
    if size >= 1024:
        return "%.1f KB" % (size / 1024.0)
    return "%d B" % size


def _total(files):
    return sum(size for _, size in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description="清理没有被练习记录引用的孤儿录音")
    parser.add_argument("--days", type=float, default=7.0,
                        help="只清理这么多天以前的孤儿录音（默认 7）")
    parser.add_argument("--delete", action="store_true",
                        help="真的删除；不加这个参数只报告")
    args = parser.parse_args(argv)

    directory = resolve_recording_dir()
    if not os.path.isdir(directory):
        print("录音目录不存在，没什么可清理：%s" % directory)
        return 0

    conn = connect(resolve_db_path())
    try:
        referenced = referenced_names(conn)
    finally:
        conn.close()

    result = plan(directory, referenced, days=args.days)
    print("录音目录：%s" % directory)
    print("库里引用：%d 个文件" % len(result["referenced"]))
    print("可清理：%d 个文件，共 %s（%s 天前、未被引用）"
          % (len(result["deletable"]), _human(_total(result["deletable"])),
             ("%g" % args.days)))
    print("太新保留：%d 个文件，共 %s（%g 天内，可能还没交卷）"
          % (len(result["fresh"]), _human(_total(result["fresh"])), args.days))
    if result["unknown"]:
        print("不认识的文件：%d 个，一律不碰（不是后端生成的命名）"
              % len(result["unknown"]))
        for name, size in result["unknown"][:10]:
            print("  %s（%s）" % (name, _human(size)))
        if len(result["unknown"]) > 10:
            print("  ……其余 %d 个省略" % (len(result["unknown"]) - 10))

    if not result["deletable"]:
        return 0
    if not args.delete:
        print("只报告，没删任何文件。确认无误后加 --delete 再跑一次。")
        return 0

    deleted = freed = 0
    failed = []
    for name, size in result["deletable"]:
        try:
            os.remove(os.path.join(directory, name))
        except OSError as exc:
            failed.append((name, exc))
            continue
        deleted += 1
        freed += size
    print("已删除 %d 个文件，释放 %s" % (deleted, _human(freed)))
    if failed:
        print("删除失败 %d 个：" % len(failed))
        for name, exc in failed[:10]:
            print("  %s：%s" % (name, exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
