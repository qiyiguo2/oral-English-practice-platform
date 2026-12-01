"""作业布置与完成（issue #16）。

覆盖：老师布置（表单校验、多班）、学生列表分组与首页提醒、开始/继续尝试、
锁定参数不能被前端改掉、次数与时间窗、统计口径（全部 / 最高 n 次、达标人数）、
确认后锁定、Excel 导出、以及老师查看作业结果页的权限边界。

和 test_classes.py 一样不碰开发库：每个用例临时建库。

    python -m unittest tests.test_homework -v
"""
import datetime
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
import db  # noqa: E402
import app as app_module  # noqa: E402
from services import classes, homework  # noqa: E402
from scripts import init_db  # noqa: E402

TODAY = datetime.date.today()


def day(offset):
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


class HomeworkTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ep-homework-test-")
        self.db_path = os.path.join(self.tmp, "app.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(init_db.SCHEMA)
        conn.execute("INSERT INTO users(username, password_hash, nickname, is_admin) "
                     "VALUES('teacher', 'x', '王老师', 1)")
        conn.execute("INSERT INTO users(username, password_hash, nickname, is_admin) "
                     "VALUES('teacher2', 'x', '李老师', 1)")
        for username in ("alice", "bob", "carol", "dave"):
            conn.execute("INSERT INTO users(username, password_hash) VALUES(?, 'x')",
                         (username,))
        for word, meaning in (("apple", "苹果"), ("banana", "香蕉"), ("cherry", "樱桃"),
                              ("pear", "梨"), ("peach", "桃子")):
            conn.execute(
                "INSERT INTO words(word, phonetic, meaning_cn, audio_f, audio_m) "
                "VALUES(?, ?, ?, ?, ?)",
                (word, "/" + word + "/", meaning,
                 "word3000/%s.f.mp3" % word, "word3000/%s.m.mp3" % word))
        group_id = conn.execute(
            "INSERT INTO vowel_groups(group_key, label, description, pair_count) "
            "VALUES('sheep-ship', '/iː/ 与 /ɪ/', '测试组', 1)").lastrowid
        for option, word in ((1, "sheep"), (2, "ship")):
            conn.execute(
                "INSERT INTO vowel_items(group_id, item_no, option_no, word, audio_f, audio_m) "
                "VALUES(?, 1, ?, ?, ?, ?)",
                (group_id, option, word,
                 "vowel/sheep-ship/1.1-%s.f.wav" % word,
                 "vowel/sheep-ship/1.1-%s.m.wav" % word))
        self.class1 = conn.execute(
            "INSERT INTO classes(name, max_students, start_date, end_date, invite_code) "
            "VALUES('语音2班', 10, ?, ?, 'CODE1')", (day(-30), day(30))).lastrowid
        self.class2 = conn.execute(
            "INSERT INTO classes(name, max_students, start_date, end_date, invite_code) "
            "VALUES('语音3班', 10, ?, ?, 'CODE2')", (day(-30), day(30))).lastrowid
        conn.execute(
            "INSERT INTO class_members(class_id, user_id, full_name, student_no, seat_no, department) "
            "VALUES(?, 3, '张三', '2301', 'A1', '城环')", (self.class1,))
        conn.execute(
            "INSERT INTO class_members(class_id, user_id, full_name, student_no, seat_no, department) "
            "VALUES(?, 4, '李四', '2302', 'B2', '城环')", (self.class1,))
        conn.execute(
            "INSERT INTO class_members(class_id, user_id, full_name, student_no, seat_no, department) "
            "VALUES(?, 5, '王五', '2303', 'C3', '城环')", (self.class2,))
        conn.commit()
        conn.close()

        self.patches = [
            mock.patch.object(db, "DB_PATH", self.db_path),
            mock.patch.object(config, "APP_MODE", "server"),
            mock.patch.object(config, "RECORDING_DIR", os.path.join(self.tmp, "recordings")),
        ]
        for patch in self.patches:
            patch.start()
        self.app = app_module.app
        self.app.config["TESTING"] = True
        self.admin = self._client(1)
        self.teacher2 = self._client(2)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 小工具 -------------------------------------------------------
    def _client(self, user_id):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = user_id
        return client

    def conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def query(self, sql, *args):
        conn = self.conn()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def execute(self, sql, *args):
        conn = self.conn()
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def vowel_settings(**overrides):
        settings = {"count": "4", "group_key": "sheep-ship", "mode": "word",
                    "time_limit": "1"}
        settings.update(overrides)
        return settings

    @staticmethod
    def tworounds_settings(**overrides):
        settings = {"count": "3", "round1_seconds": "1.5", "round2_seconds": "5",
                    "round_gap": "0.2", "overlap_record": "1"}
        settings.update(overrides)
        return settings

    def create(self, *, title="第 2 课 近似音作业", practice_type="vowel",
               class_ids=None, start=None, end=None, min_attempts="1",
               max_attempts="3", settings=None, created_by=1):
        conn = self.conn()
        try:
            return homework.create_homework(
                conn,
                title=title,
                practice_type=practice_type,
                start_date=start or day(-1),
                end_date=end or day(7),
                min_attempts=min_attempts,
                max_attempts=max_attempts,
                class_ids=list(class_ids or [self.class1]),
                settings=settings or self.vowel_settings(),
                created_by=created_by,
            )
        finally:
            conn.close()

    def start(self, client, homework_id):
        return client.post("/homework/%d/start" % homework_id)

    def add_finished(self, user_id, homework_id, correct, total=4):
        """插一条已交卷的作业尝试，直接进库，不走完整练习流程。"""
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', ?, ?, ?, 1, ?)",
            user_id, total, correct, total - correct, homework_id)

    def session_id_from(self, response):
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        match = re.search(r"session_id=(\d+)", response.headers["Location"])
        self.assertTrue(match, response.headers["Location"])
        return int(match.group(1))

    # ---- 布置作业 -----------------------------------------------------
    def test_admin_creates_homework_for_multiple_classes(self):
        res = self.admin.post("/admin/homework/new", data={
            "title": "第 2 课 近似音作业",
            "practice_type": "vowel",
            "start_date": day(0),
            "end_date": day(10),
            "min_attempts": "1",
            "max_attempts": "2",
            "count": "4",
            "group_key": "sheep-ship",
            "mode": "word",
            "time_limit": "1",
            "class_ids": [str(self.class1), str(self.class2)],
        })
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        self.assertTrue(res.headers["Location"].endswith("/admin/homework/1"))

        row = self.query("SELECT * FROM homework")[0]
        self.assertEqual(row["title"], "第 2 课 近似音作业")
        self.assertEqual(row["min_attempts"], 1)
        self.assertEqual(row["max_attempts"], 2)
        self.assertEqual(json.loads(row["params_json"])["count"], 4)
        pairs = self.query("SELECT class_id FROM homework_classes ORDER BY class_id")
        self.assertEqual([item["class_id"] for item in pairs], [self.class1, self.class2])

        listing = self.admin.get("/admin/homework").get_data(as_text=True)
        self.assertIn("第 2 课 近似音作业", listing)
        self.assertIn("进行中", listing)
        stats = self.admin.get("/admin/homework/1")
        self.assertEqual(stats.status_code, 200)
        self.assertIn("语音2班", stats.get_data(as_text=True))

    def test_form_rejects_invalid_homework(self):
        base = {
            "title": "作业", "practice_type": "vowel", "start_date": day(0),
            "end_date": day(5), "min_attempts": "1", "max_attempts": "2",
            "count": "4", "group_key": "sheep-ship", "mode": "word",
            "time_limit": "1", "class_ids": [str(self.class1)],
        }
        res = self.admin.post("/admin/homework/new", data={**base, "title": ""})
        self.assertEqual(res.status_code, 400)
        self.assertIn("请填写作业名称", res.get_data(as_text=True))

        res = self.admin.post("/admin/homework/new", data={**base, "class_ids": []})
        self.assertEqual(res.status_code, 400)
        self.assertIn("请至少选择一个班级", res.get_data(as_text=True))

        res = self.admin.post("/admin/homework/new",
                              data={**base, "start_date": day(5), "end_date": day(0)})
        self.assertEqual(res.status_code, 400)
        self.assertIn("截止日期不能早于起始日期", res.get_data(as_text=True))

        res = self.admin.post("/admin/homework/new",
                              data={**base, "min_attempts": "3", "max_attempts": "2"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("最多尝试次数不能小于最少尝试次数", res.get_data(as_text=True))

        res = self.admin.post("/admin/homework/new",
                              data={**base, "group_key": "不存在的组"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("近似音组不存在", res.get_data(as_text=True))
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM homework")[0]["c"], 0)

    def test_vowel_homework_needs_audio_in_the_group(self):
        self.execute("INSERT INTO vowel_groups(group_key, label) VALUES('no-audio', '空组')")
        res = self.admin.post("/admin/homework/new", data={
            "title": "空组作业", "practice_type": "vowel", "start_date": day(0),
            "end_date": day(5), "min_attempts": "1", "max_attempts": "1",
            "count": "4", "group_key": "no-audio", "mode": "word",
            "time_limit": "1", "class_ids": [str(self.class1)],
        })
        self.assertEqual(res.status_code, 400)
        self.assertIn("还没有单词音频", res.get_data(as_text=True))

    def test_sentence_homework_needs_two_options_with_audio(self):
        gid = self.query("SELECT id FROM vowel_groups WHERE group_key='sheep-ship'")[0]["id"]
        self.execute(
            "INSERT INTO sentence_items(group_id, item_no, option_no, word, sentence, "
            "audio_f, audio_m) VALUES(?, 1, 1, 'sheep', 'A sheep is here.', "
            "'static/audio/sentence/sheep-ship/1.1-sheep.f.mp3', NULL)", gid)
        data = {
            "title": "句子作业", "practice_type": "vowel", "start_date": day(0),
            "end_date": day(5), "min_attempts": "1", "max_attempts": "1",
            "count": "4", "group_key": "sheep-ship", "mode": "sentence",
            "time_limit": "1", "class_ids": [str(self.class1)],
        }
        res = self.admin.post("/admin/homework/new", data=data)
        self.assertEqual(res.status_code, 400)
        self.assertIn("完整的句子题", res.get_data(as_text=True))

        self.execute(
            "INSERT INTO sentence_items(group_id, item_no, option_no, word, sentence, "
            "audio_f, audio_m) VALUES(?, 1, 2, 'ship', 'A ship is here.', NULL, "
            "'static/audio/sentence/sheep-ship/1.2-ship.m.mp3')", gid)
        res = self.admin.post("/admin/homework/new", data=data)
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))

    def test_unlimited_attempts_are_stored_as_null(self):
        hw = self.create(max_attempts=None)
        self.assertIsNone(hw["max_attempts"])
        self.assertEqual(hw["max_label"], "无上限")

    # ---- 学生列表与首页 -----------------------------------------------
    def test_student_list_groups_orders_and_homepage_card(self):
        later = self.create(title="晚截止的作业", end=day(6))
        sooner = self.create(title="早截止的作业", end=day(2))
        student = self._client(3)

        page = student.get("/homework").get_data(as_text=True)
        self.assertIn("未完成", page)
        self.assertIn(later["title"], page)
        self.assertIn(sooner["title"], page)
        self.assertLess(page.index(sooner["title"]), page.index(later["title"]))
        self.assertIn("开始第 1 次尝试", page)

        home = student.get("/").get_data(as_text=True)
        self.assertIn("你有作业待完成", home)
        self.assertIn("/homework", home)

        # 达到最少次数后进入「已完成但可继续尝试」，还剩另一份没完成
        self.add_finished(3, sooner["id"], 4)
        page = student.get("/homework").get_data(as_text=True)
        self.assertIn("已完成但可继续尝试", page)
        self.assertIn("开始第 2 次尝试", page)
        home = student.get("/").get_data(as_text=True)
        self.assertIn("你有作业待完成", home)

        self.add_finished(3, later["id"], 4)
        home = student.get("/").get_data(as_text=True)
        self.assertNotIn("你有作业待完成", home)

    def test_student_without_class_is_sent_to_join_page(self):
        student = self._client(6)      # dave 没进班
        res = student.get("/homework")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/join-class"))

    def test_homework_is_invisible_to_other_classes(self):
        hw = self.create(class_ids=[self.class1])
        carol = self._client(5)        # 王五在另一个班
        page = carol.get("/homework").get_data(as_text=True)
        self.assertNotIn(hw["title"], page)
        res = self.start(carol, hw["id"])
        self.assertEqual(res.status_code, 302)
        self.assertIn("error=", res.headers["Location"])
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM practice_sessions")[0]["c"], 0)

    # ---- 开始尝试 -----------------------------------------------------
    def test_start_creates_locked_session_and_resumes_it(self):
        hw = self.create()
        student = self._client(3)
        session_id = self.session_id_from(self.start(student, hw["id"]))

        row = self.query("SELECT * FROM practice_sessions WHERE id = ?", session_id)[0]
        self.assertEqual(row["homework_id"], hw["id"])
        self.assertEqual(row["practice_type"], "vowel")
        self.assertEqual(row["finished"], 0)
        self.assertEqual(json.loads(row["params_json"])["count"], 4)

        # 刷新 / 重新点「开始」不会烧掉一次机会，也不会再建一场
        again = self.session_id_from(self.start(student, hw["id"]))
        self.assertEqual(again, session_id)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM practice_sessions")[0]["c"], 1)

        page = student.get("/practice/vowel?session_id=%d" % session_id).get_data(as_text=True)
        self.assertIn(hw["title"], page)
        self.assertIn('data-session-id="%d"' % session_id, page)
        self.assertIn("开始第 1 次尝试", page)
        self.assertIn("disabled", page)

        # 别人的尝试打不开
        self.assertEqual(self._client(4).get(
            "/practice/vowel?session_id=%d" % session_id).status_code, 404)

    def test_question_apis_use_locked_parameters(self):
        hw = self.create(practice_type="vowel", settings=self.vowel_settings(count="4"))
        student = self._client(3)
        session_id = self.session_id_from(self.start(student, hw["id"]))

        res = student.post("/api/vowel/questions", json={
            "session_id": session_id, "mode": "sentence", "group_key": "other-group",
            "count": 50, "time_limit": 30,
        })
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.assertEqual(data["mode"], "word")
        self.assertEqual(data["time_limit"], 1)
        self.assertEqual(data["requested"], 4)
        self.assertLessEqual(len(data["questions"]), 4)
        self.assertNotIn("answer", data["questions"][0])

        # 同一场作业换一个单词练习类型也不会被放行
        wrong = student.post("/api/words", json={"session_id": session_id, "count": 99})
        self.assertEqual(wrong.status_code, 400)
        self.assertIn("不是看读译或听读写", wrong.get_json()["error"])

    def test_word_homework_locks_count_and_ignores_client_value(self):
        hw = self.create(practice_type="listen-spell", settings=self.tworounds_settings(count="3"))
        student = self._client(4)
        session_id = self.session_id_from(self.start(student, hw["id"]))

        page = student.get("/practice/listen-spell?session_id=%d" % session_id).get_data(as_text=True)
        self.assertIn('data-session-id="%d"' % session_id, page)
        self.assertIn(hw["title"], page)
        self.assertIn("disabled", page)

        res = student.post("/api/words", json={"session_id": session_id, "count": 99})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.assertEqual(data["requested"], 3)
        self.assertEqual(data["actual"], 3)

    def test_refresh_after_questions_issued_redirects_to_fresh_session(self):
        """学生出了题又刷新练习页：删掉旧场、重开一场再跳过去，不算一次尝试。"""
        hw = self.create()
        student = self._client(3)
        first = self.session_id_from(self.start(student, hw["id"]))
        student.post("/api/vowel/questions", json={"session_id": first})

        res = student.get("/practice/vowel?session_id=%d" % first)
        self.assertEqual(res.status_code, 302)
        second = self.session_id_from(res)
        self.assertNotEqual(second, first)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM practice_sessions")[0]["c"], 1)

        page = student.get("/practice/vowel?session_id=%d" % second)
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-session-id="%d"' % second, page.get_data(as_text=True))

    def test_abandoned_question_session_is_replaced_without_burning_attempt(self):
        hw = self.create()
        student = self._client(3)
        first = self.session_id_from(self.start(student, hw["id"]))
        student.post("/api/vowel/questions", json={"session_id": first})

        second = self.session_id_from(self.start(student, hw["id"]))
        self.assertNotEqual(second, first)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM practice_sessions")[0]["c"], 1)
        self.assertEqual(self.query("SELECT id FROM practice_sessions")[0]["id"], second)

    def test_attempt_window_and_max_attempts_are_enforced(self):
        hw = self.create(min_attempts="1", max_attempts="2")
        student = self._client(3)
        self.add_finished(3, hw["id"], 4)
        self.add_finished(3, hw["id"], 3)

        res = self.start(student, hw["id"])
        self.assertEqual(res.status_code, 302)
        self.assertIn("error=", res.headers["Location"])
        page = student.get(res.headers["Location"]).get_data(as_text=True)
        self.assertIn("已达到最多尝试次数（2 次）", page)
        self.assertIn("已完成且不可继续尝试", page)

        # 未来的作业：未开始不能练
        future = self.create(title="下周作业", start=day(3), end=day(9))
        res = self.start(student, future["id"])
        page = student.get(res.headers["Location"]).get_data(as_text=True)
        self.assertIn("作业尚未开始", page)
        self.assertIn("现在不能开始", page)

        # 已截止：不能再练
        past = self.create(title="上周作业", start=day(-9), end=day(-3))
        res = self.start(student, past["id"])
        page = student.get(res.headers["Location"]).get_data(as_text=True)
        self.assertIn("已于", page)
        self.assertIn("截止，不能再尝试", page)

    # ---- 统计 ---------------------------------------------------------
    def test_stats_average_best_n_and_pass_counts(self):
        hw = self.create(min_attempts="2", max_attempts="4")
        self.add_finished(3, hw["id"], 4)      # 张三 100
        self.add_finished(3, hw["id"], 2)      # 张三 50
        self.add_finished(3, hw["id"], 2)      # 张三 50 -> 全部平均 66.7，最高两次 75.0
        self.add_finished(4, hw["id"], 3)      # 李四只交了一次，未完成

        page = self.admin.get("/admin/homework/%d" % hw["id"]).get_data(as_text=True)
        self.assertIn("1 / 2", page)           # 完成 / 期望
        self.assertIn("66.7", page)
        self.assertIn("1 / 1", page)           # 达标 / 已完成

        page = self.admin.get(
            "/admin/homework/%d?method=best&best_n=2&pass_score=80" % hw["id"]
        ).get_data(as_text=True)
        self.assertIn("75.0", page)
        self.assertIn("0 / 1", page)
        self.assertIn("李四", page)            # 未完成名单

        class_page = self.admin.get(
            "/admin/homework/%d/classes/%d?method=best&best_n=2&pass_score=80"
            % (hw["id"], self.class1)).get_data(as_text=True)
        self.assertIn("张三", class_page)
        self.assertIn("李四", class_page)

        member = self.query("SELECT id FROM class_members WHERE user_id = 3")[0]["id"]
        detail = self.admin.get(
            "/admin/homework/%d/students/%d" % (hw["id"], member)).get_data(as_text=True)
        self.assertIn("第 1 次", detail)
        self.assertIn("第 3 次", detail)
        self.assertIn("100.0", detail)
        self.assertIn("50.0", detail)

    def test_confirm_locks_calculation_method(self):
        hw = self.create(min_attempts="1")
        self.add_finished(3, hw["id"], 4)
        res = self.admin.post("/admin/homework/%d/confirm" % hw["id"], data={
            "method": "best", "best_n": "1", "pass_score": "85",
        })
        self.assertEqual(res.status_code, 302)

        row = self.query("SELECT * FROM homework WHERE id = ?", hw["id"])[0]
        self.assertEqual(row["score_method"], "best")
        self.assertEqual(row["best_n"], 1)
        self.assertEqual(row["pass_score"], 85.0)
        self.assertTrue(row["confirmed_at"])

        # 确认后查询参数不再起作用，页面按锁定的那套算
        page = self.admin.get(
            "/admin/homework/%d?method=all&best_n=9&pass_score=10" % hw["id"]
        ).get_data(as_text=True)
        self.assertIn("已确认并锁定", page)
        self.assertIn("最高 1 次尝试的平均分", page)
        self.assertIn("85", page)
        self.assertNotIn("预览计算结果", page)

        again = self.admin.post("/admin/homework/%d/confirm" % hw["id"], data={
            "method": "all", "best_n": "1", "pass_score": "60",
        }, follow_redirects=True)
        self.assertIn("已经确认过了", again.get_data(as_text=True))
        row = self.query("SELECT * FROM homework WHERE id = ?", hw["id"])[0]
        self.assertEqual(row["score_method"], "best")

    def test_class_homework_total_uses_confirmed_calculation(self):
        """班级页「作业总分」与统计页同一口径：确认后才计入，按确认的方法算。"""
        hw = self.create(min_attempts="1")
        self.add_finished(3, hw["id"], 4)      # 100
        self.add_finished(3, hw["id"], 2)      # 50
        self.assertEqual(self.class_total(3), 0.0)      # 未确认，先不计

        self.admin.post("/admin/homework/%d/confirm" % hw["id"], data={
            "method": "best", "best_n": "1", "pass_score": "60"})
        self.assertEqual(self.class_total(3), 100.0)    # 最高 1 次

        second = self.create(title="第二次作业", min_attempts="1")
        self.add_finished(3, second["id"], 2)  # 50
        self.admin.post("/admin/homework/%d/confirm" % second["id"], data={
            "method": "all", "best_n": "1", "pass_score": "60"})
        self.assertEqual(self.class_total(3), 150.0)    # 两次作业个人成绩相加

    def class_total(self, user_id):
        conn = self.conn()
        try:
            roster = classes.class_roster(conn, self.class1)
        finally:
            conn.close()
        return {row["user_id"]: row["homework_total"] for row in roster}[user_id]

    def test_incomplete_homework_is_not_counted_in_class_total(self):
        """次数没到 min_attempts = 未完成，不计入「作业总分」（和统计页同一口径）。"""
        hw = self.create(min_attempts="2")
        self.add_finished(3, hw["id"], 4)      # 只交了 1 次 100 分，还不够最少次数
        self.admin.post("/admin/homework/%d/confirm" % hw["id"], data={
            "method": "all", "best_n": "1", "pass_score": "60"})
        self.assertEqual(self.class_total(3), 0.0)

        self.add_finished(3, hw["id"], 2)      # 补到 2 次：100 和 50
        self.assertEqual(self.class_total(3), 75.0)

    def test_export_xlsx_has_one_sheet_per_class(self):
        hw = self.create(title="导出测试作业", min_attempts="1",
                         class_ids=[self.class1, self.class2])
        self.add_finished(3, hw["id"], 4)
        self.add_finished(3, hw["id"], 3)

        res = self.admin.get("/admin/homework/%d/export.xlsx" % hw["id"])
        self.assertEqual(res.status_code, 200)
        self.assertIn("spreadsheetml", res.headers["Content-Type"])
        self.assertIn(".xlsx", res.headers["Content-Disposition"])

        archive = zipfile.ZipFile(io.BytesIO(res.data))
        workbook = archive.read("xl/workbook.xml").decode("utf-8")
        self.assertIn("语音2班", workbook)
        self.assertIn("语音3班", workbook)
        sheet1 = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        self.assertIn("导出测试作业", sheet1)
        self.assertIn("张三", sheet1)
        self.assertIn("全班平均", sheet1)
        self.assertIn("是否达标", sheet1)
        self.assertIn("第 1 次", sheet1)
        self.assertIn("第 2 次", sheet1)

    def test_other_teacher_cannot_open_or_export_homework(self):
        hw = self.create()
        for url in ("/admin/homework/%d" % hw["id"],
                    "/admin/homework/%d/export.xlsx" % hw["id"],
                    "/admin/homework/%d/classes/%d" % (hw["id"], self.class1)):
            self.assertEqual(self.teacher2.get(url).status_code, 404, url)

    def test_result_page_teacher_access_limited_to_own_homework(self):
        hw = self.create()
        self.add_finished(3, hw["id"], 4)
        session_id = self.query("SELECT id FROM practice_sessions")[0]["id"]

        self.assertEqual(self._client(3).get("/result/%d" % session_id).status_code, 200)
        teacher_view = self.admin.get("/result/%d" % session_id).get_data(as_text=True)
        self.assertEqual(self.teacher2.get("/result/%d" % session_id).status_code, 404)
        self.assertEqual(self._client(4).get("/result/%d" % session_id).status_code, 404)
        # 老师回看学生结果时没有「再次尝试作业」：开始按钮只属于学生本人
        self.assertNotIn("再次尝试此作业", teacher_view)
        self.assertIn("返回账号页", teacher_view)

    def test_teacher_can_play_recordings_of_own_homework(self):
        """老师回看自己布置的作业：结果页上的「我的朗读」不能 404；其他老师仍不行。"""
        hw = self.create()
        self.add_finished(3, hw["id"], 4)
        session_id = self.query("SELECT id FROM practice_sessions")[0]["id"]

        name = "u3_0123456789ab.webm"
        os.makedirs(app_module.recording_dir(), exist_ok=True)
        with open(os.path.join(app_module.recording_dir(), name), "wb") as fh:
            fh.write(b"fake-audio")
        self.execute(
            "INSERT INTO practice_records(session_id, seq, question_json, user_answer, "
            "is_correct, recording_path) VALUES(?, 1, '{}', 'x', 1, ?)",
            session_id, "%s/%s" % (app_module.recording_prefix(), name))

        owner_view = self._client(3).get("/recordings/" + name)
        self.assertEqual(owner_view.status_code, 200)
        owner_view.close()
        teacher_view = self.admin.get("/recordings/" + name)
        self.assertEqual(teacher_view.status_code, 200)
        teacher_view.close()
        self.assertEqual(self.teacher2.get("/recordings/" + name).status_code, 404)
        self.assertEqual(self._client(4).get("/recordings/" + name).status_code, 404)

        # 不属于任何作业的普通练习录音，老师仍然不能听
        plain = "u3_baadf00d1234.webm"
        with open(os.path.join(app_module.recording_dir(), plain), "wb") as fh:
            fh.write(b"fake-audio")
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished) VALUES(3, 'read-translate', 1, 1, 0, 1)")
        plain_session = self.query("SELECT MAX(id) AS id FROM practice_sessions")[0]["id"]
        self.execute(
            "INSERT INTO practice_records(session_id, seq, question_json, user_answer, "
            "is_correct, recording_path) VALUES(?, 1, '{}', 'x', 1, ?)",
            plain_session, "%s/%s" % (app_module.recording_prefix(), plain))
        self.assertEqual(self.admin.get("/recordings/" + plain).status_code, 404)

    def test_result_page_offers_homework_retry_until_the_limit(self):
        hw = self.create(min_attempts="1", max_attempts="2")
        self.add_finished(3, hw["id"], 4)
        session_id = self.query("SELECT id FROM practice_sessions")[0]["id"]
        student = self._client(3)

        html = student.get("/result/%d" % session_id).get_data(as_text=True)
        self.assertIn("再次尝试此作业（第 2 次）", html)
        self.assertIn('action="/homework/%d/start"' % hw["id"], html)
        self.assertIn("返回我的作业", html)

        # 按钮提交的就是学生列表页同一个开始接口
        res = student.post("/homework/%d/start" % hw["id"])
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        self.assertIn("/practice/vowel?session_id=", res.headers["Location"])

        # 达到最多尝试次数后，结算页不再给入口，只保留返回作业列表
        self.add_finished(3, hw["id"], 3)
        latest = self.query("SELECT id FROM practice_sessions "
                            "WHERE finished = 1 ORDER BY id DESC")[0]["id"]
        html = student.get("/result/%d" % latest).get_data(as_text=True)
        self.assertNotIn("再次尝试此作业", html)
        self.assertIn("返回我的作业", html)

    def test_result_page_offers_retry_for_normal_practice(self):
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished) VALUES(3, 'listen-spell', 2, 1, 1, 1)")
        session_id = self.query("SELECT id FROM practice_sessions")[0]["id"]
        html = self._client(3).get("/result/%d" % session_id).get_data(as_text=True)
        self.assertIn("再次尝试此练习", html)
        self.assertIn('href="/practice/listen-spell"', html)
        self.assertIn("换个练习", html)
        self.assertNotIn("再次尝试此作业", html)

    def test_missing_tables_do_not_crash_admin_or_student_pages(self):
        self.execute("DROP TABLE homework_classes")
        self.execute("DROP TABLE homework")
        page = self.admin.get("/admin/homework")
        self.assertEqual(page.status_code, 200)
        self.assertIn("数据库还没升级", page.get_data(as_text=True))
        self.assertIn("scripts/init_db.py", page.get_data(as_text=True))

        student = self._client(3)
        page = student.get("/homework")
        self.assertEqual(page.status_code, 200)
        self.assertIn("数据库还没升级", page.get_data(as_text=True))

    def test_migration_adds_homework_id_to_old_sessions_table(self):
        path = os.path.join(self.tmp, "old.db")
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE practice_sessions (id INTEGER PRIMARY KEY, user_id INTEGER)")
        conn.commit()
        init_db.migrate_sessions_homework_column(conn)
        init_db.migrate_sessions_homework_column(conn)      # 幂等
        columns = {row[1] for row in conn.execute("PRAGMA table_info(practice_sessions)")}
        conn.close()
        self.assertIn("homework_id", columns)


if __name__ == "__main__":
    unittest.main()
