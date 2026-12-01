# services/classes.py
"""班级、成员名单与老师视角的班级成绩（issue #17）。

这里刻意把「班级」和「邀请码」绑在一起：老师建班时同一个事务里生成一个
`max_uses = 班级最大人数` 的邀请码，学生注册时消耗的就是它。注册记录
（invite_uses）因此天然回答了「这个账号是拿哪个班的码注册的」，学生进
「加入班级」页时不需要再输一次码，也不会串到别的班。

一个学生只属于一个班（class_members.user_id UNIQUE）。issue 现在只要求
「我的班级」单数；以后要支持一人多班，把唯一索引换成 (class_id, user_id)
即可，这里的查询都带 class_id。

成绩口径：
- 平均正确率 = 所有已交卷练习的 SUM(correct_count) / SUM(total)，不是各场
  正确率的简单平均（短练习和长练习权重一样才奇怪）。
- 作业总分 = 已确认作业的个人成绩之和。每份作业的个人成绩按老师确认时锁定的
  口径算（全部尝试平均，或最高 n 次平均）；还没确认计算方法的作业不参与总成绩，
  这与确认页上的提示一致。#16 之前 practice_sessions 没有 homework_id 列，
  这里直接返回 0；加了列之后自动开始统计，调用方不用改。
"""
import datetime
import re
import sqlite3

from services import registration

# 教室座位：A-G 行 + 1-4 列，例如 D4。服务端统一转大写后再验。
SEAT_RE = re.compile(r"^[A-G][1-4]$")
STUDENT_NO_RE = re.compile(r"^[A-Za-z0-9-]{2,32}$")
MAX_CLASS_SIZE = 200
DEFAULT_CLASS_SIZE = 28

TABLE_DDL = (
    """
CREATE TABLE IF NOT EXISTS classes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT    NOT NULL,
    max_students   INTEGER NOT NULL DEFAULT 28,
    start_date     TEXT    NOT NULL,       -- YYYY-MM-DD
    end_date       TEXT    NOT NULL,       -- YYYY-MM-DD
    -- 建班时生成的班级邀请码。code 另存一份明文快照：即使码后来被 purge，
    -- 班级页仍然能显示「当时发的是哪个码」，invite_code_id 只用于统计使用次数。
    invite_code    TEXT    NOT NULL,
    invite_code_id INTEGER REFERENCES invite_codes(id) ON DELETE SET NULL,
    created_by     INTEGER REFERENCES users(id),
    created_at     TIMESTAMP DEFAULT (datetime('now','localtime'))
);
""",
    """
CREATE TABLE IF NOT EXISTS class_members (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id    INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    full_name   TEXT    NOT NULL,
    student_no  TEXT    NOT NULL,
    seat_no     TEXT    NOT NULL,
    department  TEXT    NOT NULL,
    joined_at   TIMESTAMP DEFAULT (datetime('now','localtime')),
    UNIQUE(class_id, seat_no),
    UNIQUE(class_id, student_no)
);
""",
    "CREATE INDEX IF NOT EXISTS ix_class_members_class ON class_members(class_id);",
)


class ClassError(ValueError):
    """可以直接展示给老师/学生的班级操作失败。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ 建表

def ensure_schema(conn):
    """幂等建表；老库在 init_db 之前访问班级页时也可由脚本调用。"""
    registration.ensure_schema(conn)
    for ddl in TABLE_DDL:
        conn.execute(ddl)
    conn.commit()


# ------------------------------------------------------------------ 小工具

def _actor_name(conn, user_id):
    if not user_id:
        return ""
    row = conn.execute("SELECT nickname, username FROM users WHERE id = ?",
                       (user_id,)).fetchone()
    if not row:
        return ""
    return row["nickname"] or row["username"]


def _date(value, field):
    raw = (value or "").strip()
    try:
        parsed = datetime.date.fromisoformat(raw)
    except ValueError:
        raise ClassError("%s 必须是 YYYY-MM-DD 格式的日期" % field)
    return parsed.isoformat()


def _text(value, field, limit, required=True):
    text = (value or "").strip()
    if required and not text:
        raise ClassError("请填写%s" % field)
    if len(text) > limit:
        raise ClassError("%s最多 %d 个字符" % (field, limit))
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ClassError("%s里不能有控制字符" % field)
    return text


def _homework_column(conn):
    """#16 是否已经给 practice_sessions 加了 homework_id。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(practice_sessions)")}
    return "homework_id" in columns


def homework_totals(conn, user_ids):
    """user_id → 作业总分（已确认作业的个人成绩之和）。

    个人成绩按确认时锁定的口径：score_method='best' 取最高的 best_n 次尝试的
    平均分，否则取全部尝试的平均分。未确认的作业不参与总成绩；已交卷次数没到
    homework.min_attempts 的按「未完成」处理，也不计入 —— 和作业统计页
    （homework.build_stats 的 final=None）保持同一口径。
    老库只有 homework_id 列、作业表还没建时，退回原来的「全部尝试平均」。
    """
    if not user_ids or not _homework_column(conn):
        return {}
    placeholders = ",".join("?" for _ in user_ids)
    try:
        rows = conn.execute(
            "SELECT s.user_id, s.homework_id, s.total, s.correct_count, "
            "       h.score_method, h.best_n, h.min_attempts "
            "FROM practice_sessions s JOIN homework h ON h.id = s.homework_id "
            "WHERE s.finished = 1 AND h.confirmed_at IS NOT NULL "
            "  AND s.user_id IN (%s)" % placeholders,
            list(user_ids),
        ).fetchall()
    except sqlite3.OperationalError:
        # 只有列、没有表（升级只跑了一半）：仍按旧口径出数，不让班级页 500
        rows = conn.execute(
            "SELECT user_id, homework_id, "
            "       AVG(CASE WHEN total > 0 THEN correct_count * 100.0 / total ELSE 0 END) AS avg_score "
            "FROM practice_sessions "
            "WHERE finished = 1 AND homework_id IS NOT NULL AND user_id IN (%s) "
            "GROUP BY user_id, homework_id" % placeholders,
            list(user_ids),
        ).fetchall()
        totals = {}
        for row in rows:
            totals[row["user_id"]] = totals.get(row["user_id"], 0.0) + (row["avg_score"] or 0.0)
        return {uid: round(score, 1) for uid, score in totals.items()}

    buckets = {}
    for row in rows:
        total = row["total"] or 0
        score = row["correct_count"] * 100.0 / total if total else 0.0
        bucket = buckets.setdefault(
            (row["user_id"], row["homework_id"]),
            {"scores": [], "method": row["score_method"], "best_n": row["best_n"],
             "min_attempts": row["min_attempts"]})
        bucket["scores"].append(score)

    totals = {}
    for (user_id, _), bucket in buckets.items():
        scores = bucket["scores"]
        if len(scores) < int(bucket["min_attempts"] or 1):
            continue        # 次数不够 = 未完成，不计入总分（见 build_stats 的 final=None）
        if bucket["method"] == "best" and bucket["best_n"]:
            scores = sorted(scores, reverse=True)[:int(bucket["best_n"])]
        if scores:
            totals[user_id] = totals.get(user_id, 0.0) + sum(scores) / len(scores)
    return {uid: round(score, 1) for uid, score in totals.items()}


def _practice_stats(conn, user_ids):
    """user_id → {sessions, correct, total, recordings}。只算已交卷的场次。"""
    if not user_ids:
        return {}
    placeholders = ",".join("?" for _ in user_ids)
    rows = conn.execute(
        "SELECT s.user_id, COUNT(*) AS sessions, "
        "       SUM(s.correct_count) AS correct, SUM(s.total) AS total "
        "FROM practice_sessions s "
        "WHERE s.finished = 1 AND s.user_id IN (%s) "
        "GROUP BY s.user_id" % placeholders,
        list(user_ids),
    ).fetchall()
    stats = {row["user_id"]: dict(row) for row in rows}
    recording_rows = conn.execute(
        "SELECT s.user_id, COUNT(*) AS recordings "
        "FROM practice_records r JOIN practice_sessions s ON s.id = r.session_id "
        "WHERE s.finished = 1 AND r.recording_path IS NOT NULL AND s.user_id IN (%s) "
        "GROUP BY s.user_id" % placeholders,
        list(user_ids),
    ).fetchall()
    for row in recording_rows:
        stats.setdefault(row["user_id"], {})["recordings"] = row["recordings"]
    return stats


# ------------------------------------------------------------------ 建班 / 删班

def create_class(conn, name, max_students, start_date, end_date, created_by=None):
    """建班 + 生成班级邀请码（同一个事务）。

    邀请码的可使用次数就是班级最大人数；note 写班级名，老师以后在
    manage_invite.py list 里一眼能看出这个码是给哪个班的。
    """
    name = _text(name, "班级名称", 120)
    try:
        max_students = int(max_students)
    except (TypeError, ValueError):
        raise ClassError("班级最大人数必须是整数")
    if not 1 <= max_students <= MAX_CLASS_SIZE:
        raise ClassError("班级最大人数需在 1~%d 之间" % MAX_CLASS_SIZE)
    start = _date(start_date, "课程开始日期")
    end = _date(end_date, "课程结束日期")
    if end < start:
        raise ClassError("课程结束日期不能早于开始日期")

    ensure_schema(conn)
    code = None
    for _ in range(20):
        candidate = registration.new_code()
        try:
            cur = conn.execute(
                "INSERT INTO invite_codes(code, note, max_uses) VALUES(?,?,?)",
                (candidate, "班级：%s" % name, max_students),
            )
            code_id = cur.lastrowid
            code = candidate
            break
        except sqlite3.IntegrityError:
            continue
    if code is None:
        raise ClassError("生成邀请码失败，请重试", status=500)

    try:
        cur = conn.execute(
            "INSERT INTO classes(name, max_students, start_date, end_date, "
            "invite_code, invite_code_id, created_by) VALUES(?,?,?,?,?,?,?)",
            (name, max_students, start, end, code, code_id, created_by),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "id": cur.lastrowid,
        "name": name,
        "max_students": max_students,
        "start_date": start,
        "end_date": end,
        "invite_code": code,
        "invite_code_id": code_id,
    }


def list_classes(conn):
    """老师班级列表：人数、邀请码使用次数一起带出来。"""
    return conn.execute(
        "SELECT c.*, "
        "       (SELECT COUNT(*) FROM class_members m WHERE m.class_id = c.id) AS member_count, "
        "       i.use_count AS code_use_count, i.max_uses AS code_max_uses, "
        "       i.revoked_at AS code_revoked_at "
        "FROM classes c LEFT JOIN invite_codes i ON i.id = c.invite_code_id "
        "ORDER BY c.start_date DESC, c.id DESC"
    ).fetchall()


def require_class(conn, class_id):
    row = conn.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if not row:
        raise ClassError("班级不存在（可能已经被删除）", status=404)
    return row


def class_summary(conn, class_id):
    """班级页顶部要用的那几项：人数与邀请码使用次数一起带出来。"""
    row = conn.execute(
        "SELECT c.*, "
        "       (SELECT COUNT(*) FROM class_members m WHERE m.class_id = c.id) AS member_count, "
        "       i.use_count AS code_use_count, i.max_uses AS code_max_uses, "
        "       i.revoked_at AS code_revoked_at "
        "FROM classes c LEFT JOIN invite_codes i ON i.id = c.invite_code_id "
        "WHERE c.id = ?",
        (class_id,),
    ).fetchone()
    if not row:
        raise ClassError("班级不存在（可能已经被删除）", status=404)
    return row


def delete_class(conn, class_id):
    """删班：邀请码软吊销，成员关系与班级记录删除；学生账号和练习记录不动。"""
    row = require_class(conn, class_id)
    if row["invite_code_id"]:
        conn.execute(
            "UPDATE invite_codes SET revoked_at = datetime('now','localtime') "
            "WHERE id = ? AND revoked_at IS NULL", (row["invite_code_id"],))
    conn.execute("DELETE FROM class_members WHERE class_id = ?", (class_id,))
    conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    conn.commit()
    return row


# ------------------------------------------------------------------ 学生加入

def pending_class_for_user(conn, user_id):
    """这个账号注册时用的班级邀请码对应的班级；没有就返回 None。

    取最近一条 invite_uses。学生只可能拿一个班的码注册（码是一次注册消耗一次），
    所以正常情况下最多一条能连上 classes。
    """
    try:
        return conn.execute(
            "SELECT c.*, i.code AS current_code, i.max_uses, i.use_count, i.revoked_at "
            "FROM invite_uses u "
            "JOIN invite_codes i ON i.id = u.code_id "
            "JOIN classes c ON c.invite_code_id = i.id "
            "WHERE u.user_id = ? ORDER BY u.id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def membership_for_user(conn, user_id):
    """学生当前的班级成员记录（连带班级信息）；没加入返回 None。"""
    try:
        return conn.execute(
            "SELECT m.*, c.name AS class_name, c.max_students, c.start_date, c.end_date, "
            "       c.created_by, t.nickname AS teacher_nickname, t.username AS teacher_username "
            "FROM class_members m "
            "JOIN classes c ON c.id = m.class_id "
            "LEFT JOIN users t ON t.id = c.created_by "
            "WHERE m.user_id = ?",
            (user_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _validate_member(full_name, student_no, seat_no, department):
    full_name = _text(full_name, "全名", 50)
    student_no = _text(student_no, "学号", 32)
    if not STUDENT_NO_RE.match(student_no):
        raise ClassError("学号只能是 2~32 位字母、数字或连字符")
    seat_no = (seat_no or "").strip().upper()
    if not SEAT_RE.match(seat_no):
        raise ClassError("座位号格式应为一个大写字母（A~G）+ 1~4 的数字，例如 D4")
    department = _text(department, "院系", 100)
    return full_name, student_no, seat_no, department


def join_class(conn, class_id, user_id, full_name, student_no, seat_no, department):
    """学生加入班级。人数上限用带条件的 INSERT 兜住并发。"""
    row = require_class(conn, class_id)
    full_name, student_no, seat_no, department = _validate_member(
        full_name, student_no, seat_no, department)

    existing = conn.execute(
        "SELECT c.name FROM class_members m JOIN classes c ON c.id = m.class_id "
        "WHERE m.user_id = ?", (user_id,)).fetchone()
    if existing:
        raise ClassError("你已经加入了「%s」，不能重复加入" % existing["name"], status=409)

    if conn.execute("SELECT 1 FROM class_members WHERE class_id = ? AND student_no = ?",
                    (class_id, student_no)).fetchone():
        raise ClassError("这个学号已经在本班名单里了；如果不对，请联系老师", status=409)
    if conn.execute("SELECT 1 FROM class_members WHERE class_id = ? AND seat_no = ?",
                    (class_id, seat_no)).fetchone():
        raise ClassError("座位 %s 已经有人了；如果不对，请联系老师" % seat_no, status=409)

    try:
        cur = conn.execute(
            "INSERT INTO class_members(class_id, user_id, full_name, student_no, seat_no, department) "
            "SELECT ?,?,?,?,?,? "
            "WHERE (SELECT COUNT(*) FROM class_members WHERE class_id = ?) < ?",
            (class_id, user_id, full_name, student_no, seat_no, department,
             class_id, row["max_students"]),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise ClassError("班级人数已满（%d 人），请联系老师" % row["max_students"], status=409)
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ClassError("学号或座位号刚刚被别的同学占了；如果不对，请联系老师", status=409)
    return membership_for_user(conn, user_id)


# ------------------------------------------------------------------ 成绩

def class_roster(conn, class_id):
    """班级名单 + 作业总分 + 平均正确率，按座位号排序。"""
    require_class(conn, class_id)
    rows = conn.execute(
        "SELECT m.*, u.username, u.nickname "
        "FROM class_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.class_id = ? ORDER BY m.seat_no, m.id",
        (class_id,),
    ).fetchall()
    user_ids = [row["user_id"] for row in rows]
    stats = _practice_stats(conn, user_ids)
    homework = homework_totals(conn, user_ids)
    roster = []
    for row in rows:
        item = dict(row)
        stat = stats.get(row["user_id"], {})
        total = stat.get("total") or 0
        correct = stat.get("correct") or 0
        item["sessions"] = stat.get("sessions") or 0
        item["accuracy"] = round(correct * 100.0 / total, 1) if total else None
        item["homework_total"] = homework.get(row["user_id"], 0.0)
        item["recordings"] = stat.get("recordings") or 0
        roster.append(item)
    return roster


def student_profile(conn, class_id, member_id):
    """老师点某个学生看到的个人主页数据。"""
    member = conn.execute(
        "SELECT m.*, u.username, u.nickname "
        "FROM class_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.id = ? AND m.class_id = ?", (member_id, class_id),
    ).fetchone()
    if not member:
        raise ClassError("这个学生不在本班名单里", status=404)

    sessions = conn.execute(
        "SELECT id, practice_type, total, correct_count, wrong_count, created_at "
        "FROM practice_sessions WHERE user_id = ? AND finished = 1 "
        "ORDER BY id DESC LIMIT 30", (member["user_id"],),
    ).fetchall()
    totals = conn.execute(
        "SELECT COUNT(*) AS sessions, SUM(correct_count) AS correct, SUM(total) AS total "
        "FROM practice_sessions WHERE user_id = ? AND finished = 1",
        (member["user_id"],),
    ).fetchone()
    total = totals["total"] or 0
    correct = totals["correct"] or 0
    homework = homework_totals(conn, [member["user_id"]]).get(member["user_id"], 0.0)
    return {
        "member": dict(member),
        "sessions": sessions,
        "session_count": totals["sessions"] or 0,
        "correct": correct,
        "total": total,
        "accuracy": round(correct * 100.0 / total, 1) if total else None,
        "homework_total": homework,
    }
