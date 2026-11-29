# services/recordings.py
"""录音文件的命名规则、按账号的磁盘用量统计 —— 应用和清理脚本共用一份。

为什么单独拎出来：上传接口（app.py）、交卷时的归属校验（app.own_recording_path）
和 scripts/cleanup_recordings.py 必须对「什么算一条后端生成的录音」用同一个正则。
以前只有 app.py 里一份；清理脚本如果自己抄一份，日后改命名规则时漏改一边，
就会出现「刚生成的录音被当成陌生人留下不动」或者更糟的「真录音被误删」。
"""
import os
import re

# 后端生成的录音文件名：u<用户 id>_<12 位十六进制>.<扩展名>。用户 id 后面紧跟
# 下划线，所以 u1_ 不会匹配到 u10_ 的文件。
NAME_RE = re.compile(r"^u(\d+)_[0-9a-f]{12}\.[A-Za-z0-9]{1,8}$")

# 浏览器 MediaRecorder 在不同浏览器上给的容器类型；不认识的一律按 webm 存
EXTENSIONS = {"webm", "ogg", "wav", "mp4", "m4a", "mp3", "mpeg"}


def owner(filename):
    """从文件名里取出后端当初登记的归属 id；文件名不合规则返回 None。"""
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    match = NAME_RE.match(name)
    return int(match.group(1)) if match else None


def usage(directory, user_id):
    """这个账号在录音目录里占了多少：(文件数, 总字节)。

    只看文件名归它的文件，不查库 —— 练习中途上传、还没交卷的录音也必须算进去，
    不然一次练习没交卷就能反复传，配额形同虚设。目录不存在算 0。
    """
    uid = int(user_id)
    count = total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.is_file() or owner(entry.name) != uid:
                    continue
                count += 1
                total += entry.stat().st_size
    except FileNotFoundError:
        pass
    return count, total
