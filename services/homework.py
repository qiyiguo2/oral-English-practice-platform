"""作业布置与完成（issue #16）。

作业是「固定参数的一场练习」：老师选一个练习类型、把这场练习的各项设置
（题量、两轮时长、近似音组等）写死在作业里，学生从作业入口开始练习时
不能改这些值。数据上分三块：

    homework               作业定义（标题、类型、固定参数、起止日期、尝试次数、
                           确认后的成绩计算方式）
    homework_classes       作业发给哪些班级（多对多，可以一次发给数个班）
    practice_sessions      交卷记录仍沿用原来的表，只多一个 homework_id 列；
                           一场练习 = 一次尝试，统计口径全部从这里来

为什么不另建 homework_attempts 表：练习会话本来就有 user_id / 成绩 / 交卷时间，
再抄一份只会让「交卷」和「作业次数」两个状态有机会不一致。attempt 的序号按
会话 id 排出来，天然就是学生尝试的先后顺序。

成绩口径与 issue #16 对齐：
- 「完成作业」= 已交卷的尝试次数 >= min_attempts。未完成的学生不参与平均分。
- 个人成绩 = 所有尝试的平均分（all），或分数最高的 n 次尝试的平均分（best）。
- 达标 = 已完成且个人成绩 >= pass_score。pass_score、n 和计算方法在老师点
  「确认」后写进 homework 表并锁定，之后再次打开看到的就是确认过的那套。
"""
import datetime
import json

import config
from services import classes, practice, xlsx

PRACTICE_LABELS = {
    "listen-spell": "听读写",
    "read-translate": "看读译",
    "vowel": "近似音区分",
}
# 与练习页输入框的边界保持一致（issue #10 把近似音限时的下限从 0.2 提到 1 秒）；
# config.py 只管两轮练习的三段节奏。
VOWEL_TIME_LIMIT = (1.0, 30, 1.0)

PHASE_LABELS = {"active": "进行中", "upcoming": "即将开始", "ended": "已结束"}
STATUS_LABELS = {
    "pending": "未完成",
    "open": "已完成但可继续尝试",
    "done": "已完成且不可继续尝试",
}
STATUS_ORDER = {"pending": 0, "open": 1, "done": 2}
PHASE_ORDER = {"active": 0, "upcoming": 1, "ended": 2}

TABLE_DDL = (
    """
CREATE TABLE IF NOT EXISTS homework (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT    NOT NULL,
    practice_type TEXT    NOT NULL,       -- listen-spell / read-translate / vowel
    params_json   TEXT    NOT NULL,       -- 老师固定下来的练习参数（与练习会话同名同单位）
    start_date    TEXT    NOT NULL,       -- YYYY-MM-DD，含首尾两天
    end_date      TEXT    NOT NULL,
    min_attempts  INTEGER NOT NULL DEFAULT 1,
    max_attempts  INTEGER,                -- NULL = 无上限
    score_method  TEXT,                   -- all / best；确认前为 NULL
    best_n        INTEGER,                -- score_method='best' 时取最高的几次
    pass_score    REAL,                   -- 达标分数（0~100）
    confirmed_at  TIMESTAMP,              -- 老师点「确认」的时间；有值时计算方法锁定
    created_by    INTEGER REFERENCES users(id),
    created_at    TIMESTAMP DEFAULT (datetime('now','localtime'))
);
""",
    """
CREATE TABLE IF NOT EXISTS homework_classes (
    homework_id INTEGER NOT NULL REFERENCES homework(id) ON DELETE CASCADE,
    class_id    INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    PRIMARY KEY (homework_id, class_id)
);
""",
    "CREATE INDEX IF NOT EXISTS ix_homework_classes_class ON homework_classes(class_id);",
    "CREATE INDEX IF NOT EXISTS ix_homework_created_by ON homework(created_by);",
)


class HomeworkError(ValueError):
    """可以直接展示给老师/学生的作业操作失败。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ 建表与迁移

def ensure_schema(conn):
    """幂等建表（init_db 调用；老库未升级时路由会给出提示）。"""
    classes.ensure_schema(conn)
    for ddl in TABLE_DDL:
        conn.execute(ddl)
    conn.commit()


# ------------------------------------------------------------------ 小工具

def today():
    return datetime.date.today().isoformat()


def _text(value, field, limit, required=True):
    text = (value or "").strip()
    if required and not text:
        raise HomeworkError("请填写%s" % field)
    if len(text) > limit:
        raise HomeworkError("%s最多 %d 个字符" % (field, limit))
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise HomeworkError("%s里不能有控制字符" % field)
    return text


def _date(value, field):
    raw = (value or "").strip()
    try:
        return datetime.date.fromisoformat(raw).isoformat()
    except ValueError:
        raise HomeworkError("%s必须是 YYYY-MM-DD 格式的日期" % field)


def _int(value, field, minimum=1, maximum=None):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise HomeworkError("%s必须是整数" % field)
    if number < minimum:
        raise HomeworkError("%s不能小于 %d" % (field, minimum))
    if maximum is not None and number > maximum:
        raise HomeworkError("%s不能大于 %d" % (field, maximum))
    return number


def _float(value, field, bounds):
    lo, hi, default = bounds
    raw = str(value).strip() if value is not None else ""
    if raw == "":
        number = default
    else:
        try:
            number = float(raw)
        except ValueError:
            raise HomeworkError("%s必须是数字" % field)
    if not (lo <= number <= hi):
        raise HomeworkError("%s必须在 %s~%s 之间" % (field, lo, hi))
    return number


def _bool(value):
    return str(value or "").strip().lower() in ("1", "true", "on", "yes")


def _seconds_to_ms(value, field, bounds):
    return int(round(_float(value, field, bounds) * 1000))


def _dump(params):
    return json.dumps(params, ensure_ascii=False)


def load_params(row):
    try:
        params = json.loads(row["params_json"] or "{}")
    except (TypeError, ValueError):
        params = {}
    return params if isinstance(params, dict) else {}


def describe_params(practice_type, params):
    """老师/学生页上「固定了哪些参数」的中文摘要。"""
    if practice_type == "vowel":
        return [
            ("近似音组", params.get("group_key") or "—"),
            ("题型", "句子练习" if params.get("mode") == "sentence" else "单词练习"),
            ("题目数量", params.get("count", "—")),
            ("每题限时（秒）", _fmt(params.get("time_limit"))),
        ]
    out = [("题目数量", params.get("count", "—"))]
    if params.get("round1_ms") is not None:
        out.append(("第一轮（秒）", _fmt_ms(params["round1_ms"])))
    if params.get("round2_ms") is not None:
        out.append(("第二轮（秒）", _fmt_ms(params["round2_ms"])))
    if params.get("round_gap_ms") is not None:
        out.append(("题间停顿（秒）", _fmt_ms(params["round_gap_ms"])))
    if practice_type == "listen-spell" and "overlap_record" in params:
        out.append(("第一轮录音方式", "边播边录" if params["overlap_record"] else "先听后录"))
    return out


def _fmt(value):
    try:
        return "%g" % float(value)
    except (TypeError, ValueError):
        return value if value is not None else "—"


def _fmt_ms(value):
    try:
        return "%g" % round(float(value) / 1000, 2)
    except (TypeError, ValueError):
        return value


def _decorate(row):
    item = dict(row)
    item["params"] = load_params(row)
    item["param_list"] = describe_params(item["practice_type"], item["params"])
    item["practice_label"] = PRACTICE_LABELS.get(item["practice_type"], item["practice_type"])
    item["phase"] = phase(item)
    item["phase_label"] = PHASE_LABELS[item["phase"]]
    item["max_label"] = "无上限" if item.get("max_attempts") is None else str(item["max_attempts"])
    return item


def phase(hw, day=None):
    current = day or today()
    if current < hw["start_date"]:
        return "upcoming"
    if current > hw["end_date"]:
        return "ended"
    return "active"


# ------------------------------------------------------------------ 老师：布置作业

def _normalize_settings(conn, practice_type, settings):
    """把表单里的秒数/选项收成与会话 params 同名的毫秒结构。"""
    count = _int(settings.get("count"), "题目数量", 1, config.MAX_QUESTION_COUNT)
    if practice_type == "vowel":
        group_key = _text(settings.get("group_key"), "近似音组", 40)
        mode = (settings.get("mode") or "word").strip()
        if mode not in practice.VOWEL_MODES:
            raise HomeworkError("近似音题型只能是单词练习或句子练习")
        group = conn.execute(
            "SELECT id FROM vowel_groups WHERE group_key = ?", (group_key,)).fetchone()
        if not group:
            raise HomeworkError("近似音组不存在，请重新选择")
        if mode == "sentence":
            # 一个题号要有两个带音频的选项才成题；只传了一半的句子题不能拿来布置作业，
            # 否则学生开始后才会在出题接口遇到「没有完整的对立对题目」。
            available = conn.execute(
                "SELECT 1 FROM sentence_items WHERE group_id = ? "
                "AND (audio_f IS NOT NULL OR audio_m IS NOT NULL) "
                "GROUP BY item_no HAVING COUNT(*) >= 2 LIMIT 1",
                (group["id"],)).fetchone()
            if not available:
                raise HomeworkError("这组近似音还没有完整的句子题（两个选项都要有音频），"
                                    "请改选单词练习或换一组")
        else:
            available = conn.execute(
                "SELECT 1 FROM vowel_items WHERE group_id = ? LIMIT 1",
                (group["id"],)).fetchone()
            if not available:
                raise HomeworkError("这组近似音还没有单词音频，请先让管理员上传")
        return {
            "group_key": group_key,
            "mode": mode,
            "count": count,
            "time_limit": _float(settings.get("time_limit"), "每题限时", VOWEL_TIME_LIMIT),
        }

    if practice_type not in ("read-translate", "listen-spell"):
        raise HomeworkError("未知的练习类型")
    params = {
        "count": count,
        "round1_ms": _seconds_to_ms(settings.get("round1_seconds"), "第一轮时长",
                                    config.ROUND1_SECONDS),
        "round2_ms": _seconds_to_ms(settings.get("round2_seconds"), "第二轮时长",
                                    config.ROUND2_SECONDS),
        "round_gap_ms": _seconds_to_ms(settings.get("round_gap"), "题间停顿",
                                       config.ROUND_GAP_SECONDS),
    }
    if practice_type == "listen-spell":
        params["overlap_record"] = _bool(settings.get("overlap_record"))
    return params


def _class_ids(conn, raw_ids):
    ids = []
    for raw in raw_ids or []:
        try:
            class_id = int(str(raw).strip())
        except (TypeError, ValueError):
            raise HomeworkError("班级编号不正确")
        if class_id not in ids:
            ids.append(class_id)
    if not ids:
        raise HomeworkError("请至少选择一个班级")
    marks = ",".join("?" * len(ids))
    found = {row["id"] for row in conn.execute(
        "SELECT id FROM classes WHERE id IN (%s)" % marks, ids)}
    missing = [str(class_id) for class_id in ids if class_id not in found]
    if missing:
        raise HomeworkError("班级不存在或已被删除：%s" % "、".join(missing))
    return ids


def create_homework(conn, *, title, practice_type, start_date, end_date,
                    min_attempts, max_attempts, class_ids, settings, created_by=None):
    title = _text(title, "作业名称", 120)
    if practice_type not in PRACTICE_LABELS:
        raise HomeworkError("未知的练习类型")
    start = _date(start_date, "起始日期")
    end = _date(end_date, "截止日期")
    if end < start:
        raise HomeworkError("截止日期不能早于起始日期")
    minimum = _int(min_attempts, "最少尝试次数", 1, 999)
    unlimited = max_attempts is None or str(max_attempts).strip().lower() in ("", "none", "unlimited")
    maximum = None if unlimited else _int(max_attempts, "最多尝试次数", 1, 999)
    if maximum is not None and maximum < minimum:
        raise HomeworkError("最多尝试次数不能小于最少尝试次数")
    ids = _class_ids(conn, class_ids)
    params = _normalize_settings(conn, practice_type, settings)

    cur = conn.execute(
        "INSERT INTO homework(title, practice_type, params_json, start_date, end_date, "
        "min_attempts, max_attempts, created_by) VALUES(?,?,?,?,?,?,?,?)",
        (title, practice_type, _dump(params), start, end, minimum, maximum, created_by),
    )
    homework_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO homework_classes(homework_id, class_id) VALUES(?,?)",
        [(homework_id, class_id) for class_id in ids],
    )
    conn.commit()
    return get_homework(conn, homework_id)


def get_homework(conn, homework_id):
    row = conn.execute("SELECT * FROM homework WHERE id = ?", (homework_id,)).fetchone()
    return _decorate(row) if row else None


def get_for_teacher(conn, homework_id, teacher_id):
    hw = get_homework(conn, homework_id)
    if not hw or hw.get("created_by") != teacher_id:
        raise HomeworkError("作业不存在（可能已被删除，或不是你布置的）", status=404)
    return hw


def list_for_teacher(conn, teacher_id):
    rows = conn.execute(
        "SELECT h.*, "
        "       (SELECT COUNT(*) FROM homework_classes hc WHERE hc.homework_id = h.id) "
        "           AS class_count, "
        "       (SELECT COUNT(DISTINCT m.user_id) FROM homework_classes hc "
        "          JOIN class_members m ON m.class_id = hc.class_id "
        "         WHERE hc.homework_id = h.id) AS student_count "
        "FROM homework h WHERE h.created_by = ?",
        (teacher_id,),
    ).fetchall()
    items = [_decorate(row) for row in rows]
    items.sort(key=lambda h: (PHASE_ORDER[h["phase"]], h["end_date"], h["id"]))
    return items


def classes_for_homework(conn, homework_id):
    return [dict(row) for row in conn.execute(
        "SELECT c.id, c.name, c.max_students, "
        "       (SELECT COUNT(*) FROM class_members m WHERE m.class_id = c.id) AS expected "
        "FROM classes c JOIN homework_classes hc ON hc.class_id = c.id "
        "WHERE hc.homework_id = ? ORDER BY c.created_at, c.id",
        (homework_id,),
    ).fetchall()]


# ------------------------------------------------------------------ 学生：作业列表与开始

def _assigned_homework(conn, homework_id, user_id):
    row = conn.execute(
        "SELECT DISTINCT h.* FROM homework h "
        "JOIN homework_classes hc ON hc.homework_id = h.id "
        "JOIN class_members m ON m.class_id = hc.class_id "
        "WHERE h.id = ? AND m.user_id = ?",
        (homework_id, user_id),
    ).fetchone()
    return _decorate(row) if row else None


def get_for_student(conn, homework_id, user_id):
    hw = _assigned_homework(conn, homework_id, user_id)
    if not hw:
        raise HomeworkError("作业不存在，或没有发给你所在的班级", status=404)
    return hw


def _attempt_rows(conn, homework_id, user_id):
    rows = conn.execute(
        "SELECT id, total, correct_count, wrong_count, created_at "
        "FROM practice_sessions "
        "WHERE homework_id = ? AND user_id = ? AND finished = 1 ORDER BY id",
        (homework_id, user_id),
    ).fetchall()
    attempts = []
    for index, row in enumerate(rows, start=1):
        total = row["total"] or 0
        score = round(row["correct_count"] * 100.0 / total, 1) if total else 0.0
        attempts.append({
            "attempt_no": index,
            "session_id": row["id"],
            "total": total,
            "correct": row["correct_count"],
            "wrong": row["wrong_count"],
            "score": score,
            "created_at": row["created_at"],
        })
    return attempts


def status_of(hw, attempts, day=None):
    """学生这份作业的状态：pending / open / done。"""
    current = day or today()
    minimum = hw["min_attempts"] or 1
    maximum = hw.get("max_attempts")
    if attempts < minimum:
        return "pending"
    if maximum is not None and attempts >= maximum:
        return "done"
    if current < hw["start_date"] or current > hw["end_date"]:
        return "done"
    return "open"


def start_block_reason(hw, attempts, day=None):
    current = day or today()
    if current < hw["start_date"]:
        return "作业尚未开始（%s 开放），开放后可以开始尝试" % hw["start_date"]
    if current > hw["end_date"]:
        return "作业已于 %s 截止，不能再尝试" % hw["end_date"]
    maximum = hw.get("max_attempts")
    if maximum is not None and attempts >= maximum:
        return "已达到最多尝试次数（%d 次）" % maximum
    return None


def retry_info(conn, hw, user_id, day=None):
    """结果页用：这份作业现在还能不能再开一次，能开的话是第几次。

    和「开始作业」按钮共用 `start_block_reason` 这一套判断，避免结果页放行了、
    点下去又被 409 拦回来。次数只算已交卷的会话，未交卷的不占机会。
    """
    attempts = len(_attempt_rows(conn, hw["id"], user_id))
    reason = start_block_reason(hw, attempts, day=day)
    return {
        "attempt_no": attempts + 1,
        "can_start": reason is None,
        "blocked_reason": reason,
    }


def pending_count(conn, user_id, day=None):
    """首页提醒用：还没达到最少尝试次数、且还没到截止日期的作业数。"""
    current = day or today()
    total = 0
    for hw in student_homeworks(conn, user_id, day=current):
        if hw["status"] == "pending" and hw["end_date"] >= current:
            total += 1
    return total


def student_homeworks(conn, user_id, day=None):
    current = day or today()
    rows = conn.execute(
        "SELECT DISTINCT h.* FROM homework h "
        "JOIN homework_classes hc ON hc.homework_id = h.id "
        "JOIN class_members m ON m.class_id = hc.class_id "
        "WHERE m.user_id = ?",
        (user_id,),
    ).fetchall()
    items = []
    for row in rows:
        hw = _decorate(row)
        attempts = _attempt_rows(conn, hw["id"], user_id)
        hw["attempts"] = attempts
        hw["attempt_count"] = len(attempts)
        hw["status"] = status_of(hw, len(attempts), day=current)
        hw["status_label"] = STATUS_LABELS[hw["status"]]
        hw["blocked_reason"] = start_block_reason(hw, len(attempts), day=current)
        hw["can_start"] = hw["blocked_reason"] is None
        items.append(hw)
    items.sort(key=lambda h: (STATUS_ORDER[h["status"]], h["end_date"], h["id"]))
    return items


def start_attempt(conn, hw, user_id, day=None):
    """开始（或继续）一次作业尝试，返回 {session_id, attempt_no, resumed}。

    只有已交卷的会话才算「尝试次数」；上一场没交卷的会话直接接着用，
    不会因为刷新页面或中途退出就白烧一次机会。
    """
    current = day or today()
    attempts = _attempt_rows(conn, hw["id"], user_id)
    reason = start_block_reason(hw, len(attempts), day=current)
    if reason:
        raise HomeworkError(reason, status=409)

    open_row = conn.execute(
        "SELECT id, questions_json FROM practice_sessions "
        "WHERE homework_id = ? AND user_id = ? AND finished = 0 ORDER BY id DESC LIMIT 1",
        (hw["id"], user_id),
    ).fetchone()
    if open_row:
        if open_row["questions_json"] is None:
            return {"session_id": open_row["id"],
                    "attempt_no": len(attempts) + 1, "resumed": True}
        # 已经出过题但没交卷（多半是刷新/退出）：题目的前端状态没法恢复，
        # 又不该占用尝试次数，删掉它重新开一场。
        conn.execute("DELETE FROM practice_sessions WHERE id = ? AND finished = 0",
                     (open_row["id"],))

    cur = conn.execute(
        "INSERT INTO practice_sessions(user_id, practice_type, params_json, homework_id) "
        "VALUES(?,?,?,?)",
        (user_id, hw["practice_type"], _dump(hw["params"]), hw["id"]),
    )
    conn.commit()
    return {"session_id": cur.lastrowid, "attempt_no": len(attempts) + 1,
            "resumed": False}


# ------------------------------------------------------------------ 成绩统计

def resolve_config(hw, args=None):
    """确认后用库里锁定的那套；确认前用页面传来的草稿。"""
    args = args or {}
    if hw.get("confirmed_at"):
        method = hw.get("score_method") or "all"
        best_n = hw.get("best_n") or 1
        pass_score = hw.get("pass_score")
        return {
            "method": method,
            "best_n": int(best_n),
            "pass_score": float(pass_score if pass_score is not None else 60),
            "locked": True,
            "method_label": "所有尝试的平均分" if method == "all"
                            else "最高 %d 次尝试的平均分" % int(best_n),
        }
    method = "best" if str(args.get("method") or "").strip() == "best" else "all"
    try:
        best_n = max(1, min(100, int(str(args.get("best_n") or "1").strip())))
    except (TypeError, ValueError):
        best_n = 1
    try:
        pass_score = float(str(args.get("pass_score") or "60").strip())
    except (TypeError, ValueError):
        pass_score = 60.0
    pass_score = max(0.0, min(100.0, pass_score))
    return {
        "method": method,
        "best_n": best_n,
        "pass_score": pass_score,
        "locked": False,
        "method_label": "所有尝试的平均分" if method == "all"
                        else "最高 %d 次尝试的平均分" % best_n,
    }


def confirm_config(conn, homework_id, teacher_id, args):
    """老师点「确认」：把计算方法写进作业并锁定。"""
    hw = get_for_teacher(conn, homework_id, teacher_id)
    if hw.get("confirmed_at"):
        raise HomeworkError("这次作业的计算方法已经确认过了，不能再修改", status=409)
    config_row = resolve_config({**hw, "confirmed_at": None}, args)
    conn.execute(
        "UPDATE homework SET score_method = ?, best_n = ?, pass_score = ?, "
        "confirmed_at = datetime('now','localtime') WHERE id = ? AND confirmed_at IS NULL",
        (config_row["method"],
         config_row["best_n"] if config_row["method"] == "best" else None,
         round(config_row["pass_score"], 1), homework_id),
    )
    conn.commit()
    return get_homework(conn, homework_id)


def _member_rows(conn, homework_id):
    return [dict(row) for row in conn.execute(
        "SELECT m.id, m.class_id, m.user_id, m.full_name, m.student_no, m.seat_no, "
        "       m.department, c.name AS class_name "
        "FROM class_members m "
        "JOIN homework_classes hc ON hc.class_id = m.class_id "
        "JOIN classes c ON c.id = m.class_id "
        "WHERE hc.homework_id = ? ORDER BY m.class_id, m.seat_no, m.full_name",
        (homework_id,),
    ).fetchall()]


def build_stats(conn, hw, config_row):
    """返回总体 + 逐班的完成情况、平均分、达标人数与逐人明细。"""
    classes_rows = classes_for_homework(conn, hw["id"])
    members = _member_rows(conn, hw["id"])
    user_ids = sorted({member["user_id"] for member in members})
    attempts_by_user = {user_id: _attempt_rows(conn, hw["id"], user_id)
                        for user_id in user_ids}

    method = config_row["method"]
    best_n = config_row["best_n"]
    pass_score = config_row["pass_score"]

    by_class = {cls["id"]: [] for cls in classes_rows}
    for member in members:
        attempts = attempts_by_user.get(member["user_id"], [])
        scores = [attempt["score"] for attempt in attempts]
        completed = len(attempts) >= (hw["min_attempts"] or 1)
        if method == "best":
            selected = sorted(scores, reverse=True)[:best_n]
        else:
            selected = scores
        final = (sum(selected) / len(selected)) if completed and selected else None
        passed = bool(completed and final is not None and final >= pass_score)
        member.update({
            "attempts": attempts,
            "attempt_count": len(attempts),
            "completed": completed,
            "final": round(final, 1) if final is not None else None,
            "final_raw": final,
            "passed": passed,
            "status": status_of(hw, len(attempts)),
            "status_label": STATUS_LABELS[status_of(hw, len(attempts))],
        })
        by_class.setdefault(member["class_id"], []).append(member)

    def summarize(rows):
        completed_rows = [row for row in rows if row["completed"]]
        finals = [row["final_raw"] for row in completed_rows if row["final_raw"] is not None]
        return {
            "expected": len(rows),
            "completed": len(completed_rows),
            "average": round(sum(finals) / len(finals), 1) if finals else None,
            "pass_count": sum(1 for row in completed_rows if row["passed"]),
        }

    class_items = []
    all_members = []
    for cls in classes_rows:
        rows = by_class.get(cls["id"], [])
        all_members.extend(rows)
        item = dict(cls)
        item.update(summarize(rows))
        item["members"] = rows
        class_items.append(item)

    overall = summarize(all_members)
    incomplete = [row for row in all_members if not row["completed"]]
    incomplete.sort(key=lambda row: (row["class_name"], row["seat_no"], row["full_name"]))
    return {
        "overall": overall,
        "classes": class_items,
        "members": all_members,
        "incomplete": incomplete,
        "config": config_row,
    }


def student_attempts(conn, homework_id, member_id):
    """老师查看某个学生在这份作业里的全部尝试。"""
    row = conn.execute(
        "SELECT m.*, c.name AS class_name, u.username "
        "FROM class_members m "
        "JOIN homework_classes hc ON hc.class_id = m.class_id "
        "JOIN classes c ON c.id = m.class_id "
        "JOIN users u ON u.id = m.user_id "
        "WHERE m.id = ? AND hc.homework_id = ?",
        (member_id, homework_id),
    ).fetchone()
    if not row:
        raise HomeworkError("学生不在这次作业的班级里", status=404)
    member = dict(row)
    member["attempts"] = _attempt_rows(conn, homework_id, member["user_id"])
    member["attempt_count"] = len(member["attempts"])
    return member


# ------------------------------------------------------------------ Excel 导出

def build_export(conn, hw, config_row):
    """一个班级一个 sheet；成绩列按学生实际尝试次数展开。"""
    stats = build_stats(conn, hw, config_row)
    sheets = []
    for cls in stats["classes"]:
        members = sorted(cls["members"], key=lambda row: (row["seat_no"], row["full_name"]))
        columns = max([member["attempt_count"] for member in members] or [0])
        columns = max(1, columns)
        header = ["座位号", "姓名"] + ["第 %d 次" % i for i in range(1, columns + 1)] \
                 + ["平均成绩", "是否达标"]
        rows = [
            ["作业：%s" % hw["title"]],
            ["日期：%s 至 %s" % (hw["start_date"], hw["end_date"])],
            ["班级：%s" % cls["name"]],
            ["统计方法：%s；达标分数：%s" % (config_row["method_label"], _fmt(config_row["pass_score"]))],
            header,
        ]
        for member in members:
            scores = [attempt["score"] for attempt in member["attempts"]]
            scores += [None] * (columns - len(scores))
            rows.append([member["seat_no"], member["full_name"]] + scores
                        + [member["final"], 1 if member["passed"] else 0])
        rows.append(["", "全班平均"] + [None] * columns
                    + [cls["average"], cls["pass_count"]])
        sheets.append({
            "name": cls["name"] or ("班级 %d" % cls["id"]),
            "rows": rows,
            "bold_rows": {0, 4, len(rows) - 1},
            "widths": [10, 18] + [9] * columns + [12, 10],
        })
    return xlsx.build(sheets)
