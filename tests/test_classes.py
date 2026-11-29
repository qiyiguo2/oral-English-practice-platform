"""班级管理（issue #17）：建班发码、学生加入、名单成绩与删班。

和 test_admin.py 一样不碰开发库：每个用例临时建库。权限用 session 直接注入，
只有端到端的「注册 → 加入班级」那条链路真的走一次注册接口（会付一次 scrypt）。

    python -m unittest tests.test_classes -v
"""
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
import db  # noqa: E402
import app as app_module  # noqa: E402
from services import classes  # noqa: E402
from scripts import init_db  # noqa: E402

PASSWORD = "secret-pass-1"


class ClassTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ep-classes-test-")
        self.db_path = os.path.join(self.tmp, "app.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(init_db.SCHEMA)
        conn.execute("INSERT INTO users(username, password_hash, nickname, is_admin) "
                     "VALUES('teacher', 'x', '王老师', 1)")
        conn.execute("INSERT INTO users(username, password_hash) VALUES('alice', 'x')")
        conn.execute("INSERT INTO users(username, password_hash) VALUES('bob', 'x')")
        conn.commit()
        conn.close()

        self.patches = [
            mock.patch.object(db, "DB_PATH", self.db_path),
            mock.patch.object(config, "APP_MODE", "server"),
            mock.patch.object(config, "REGISTER_MODE", "invite"),
            mock.patch.object(config, "RECORDING_DIR", os.path.join(self.tmp, "recordings")),
        ]
        for patch in self.patches:
            patch.start()
        self.app = app_module.app
        self.app.config["TESTING"] = True
        self.admin = self._client(1)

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

    def query(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def execute(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def create_class(self, name="2026秋美国英语语音与听说词汇2班", max_students=28,
                     start_date="2026-09-01", end_date="2027-01-15"):
        res = self.admin.post("/admin/classes", data={
            "name": name,
            "max_students": str(max_students),
            "start_date": start_date,
            "end_date": end_date,
        })
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        match = re.search(r"/admin/classes/(\d+)$", res.headers["Location"])
        self.assertTrue(match, res.headers["Location"])
        class_id = int(match.group(1))
        row = self.query("SELECT * FROM classes WHERE id = ?", class_id)[0]
        return class_id, dict(row)

    def register(self, username, code):
        client = self.app.test_client()
        res = client.post("/register", data={
            "username": username, "password": PASSWORD, "confirm": PASSWORD,
            "nickname": "", "invite_code": code,
        })
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        user_id = self.query("SELECT id FROM users WHERE username = ?", username)[0]["id"]
        return client, user_id

    def join(self, client, full_name="张三", student_no="2300012345",
             seat_no="D4", department="城市与环境学院"):
        return client.post("/join-class", data={
            "full_name": full_name, "student_no": student_no,
            "seat_no": seat_no, "department": department,
        })

    def add_pending(self, user_id, code):
        """给直接插库的账号补一条「注册时用了这个班级码」的记录。"""
        self.execute(
            "INSERT INTO invite_uses(code_id, user_id) "
            "SELECT id, ? FROM invite_codes WHERE code = ?", user_id, code)

    # ---- 建班与权限 ---------------------------------------------------
    def test_create_class_generates_invite_code_for_class_size(self):
        class_id, cls = self.create_class(max_students=28)
        self.assertEqual(cls["name"], "2026秋美国英语语音与听说词汇2班")
        self.assertEqual(cls["max_students"], 28)
        self.assertTrue(cls["invite_code"])

        code = self.query("SELECT * FROM invite_codes WHERE id = ?", cls["invite_code_id"])[0]
        self.assertEqual(code["max_uses"], 28)
        self.assertEqual(code["use_count"], 0)
        self.assertIn(cls["name"], code["note"])

        page = self.admin.get("/admin/classes").get_data(as_text=True)
        self.assertIn(cls["name"], page)
        self.assertIn(cls["invite_code"], page)
        detail = self.admin.get("/admin/classes/%d" % class_id)
        self.assertEqual(detail.status_code, 200)
        self.assertIn(cls["invite_code"], detail.get_data(as_text=True))

    def test_invalid_class_input_is_refused(self):
        res = self.admin.post("/admin/classes", data={
            "name": "测试班", "max_students": "0",
            "start_date": "2026-09-01", "end_date": "2027-01-15",
        })
        self.assertEqual(res.status_code, 200)
        self.assertIn("1~200", res.get_data(as_text=True))

        res = self.admin.post("/admin/classes", data={
            "name": "测试班", "max_students": "20",
            "start_date": "2027-01-15", "end_date": "2026-09-01",
        })
        self.assertEqual(res.status_code, 200)
        self.assertIn("结束日期不能早于开始日期", res.get_data(as_text=True))
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM classes")[0]["c"], 0)

    def test_non_admin_cannot_open_class_management(self):
        student = self._client(2)
        self.assertEqual(student.get("/admin/classes").status_code, 403)
        anonymous = self.app.test_client()
        res = anonymous.get("/admin/classes")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

    def test_local_mode_has_no_classes(self):
        with mock.patch.object(config, "APP_MODE", "local"):
            self.assertEqual(self.admin.get("/admin/classes").status_code, 403)
            student = self._client(2)
            res = student.get("/join-class")
            self.assertEqual(res.status_code, 302)
            self.assertTrue(res.headers["Location"].endswith("/"))

    # ---- 学生加入 -----------------------------------------------------
    def test_register_with_class_code_then_join(self):
        class_id, cls = self.create_class(max_students=28)
        client, user_id = self.register("zhangsan", cls["invite_code"])

        page = client.get("/join-class").get_data(as_text=True)
        self.assertIn("你即将加入", page)
        self.assertIn(cls["name"], page)
        self.assertIn("请确认，如有误，请联系老师", page)

        # 小写座位号也接受，入库统一转大写
        res = self.join(client, seat_no="d4")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/my-class"))

        member = self.query("SELECT * FROM class_members WHERE user_id = ?", user_id)[0]
        self.assertEqual(member["class_id"], class_id)
        self.assertEqual(member["seat_no"], "D4")
        self.assertEqual(member["full_name"], "张三")

        page = client.get("/my-class").get_data(as_text=True)
        self.assertIn(cls["name"], page)
        self.assertIn("D4", page)
        self.assertIn("2300012345", page)

        # 首页与导航从「加入班级」变成「我的班级」
        home = client.get("/").get_data(as_text=True)
        self.assertIn("我的班级", home)
        self.assertNotIn("补全姓名、学号、座位号和院系就能进班", home)

        # 老师侧人数与邀请码使用次数
        detail = self.admin.get("/admin/classes/%d" % class_id).get_data(as_text=True)
        self.assertIn("张三", detail)
        self.assertIn("已用 1 / 28", detail)

    def test_join_requires_a_class_linked_to_the_account(self):
        client = self._client(2)      # alice 没有 invite_uses，凭空进不来
        page = client.get("/join-class").get_data(as_text=True)
        self.assertIn("没有找到与你账号关联的班级", page)
        res = self.join(client)
        self.assertEqual(res.status_code, 400)
        self.assertIn("没有找到与你账号关联的班级", res.get_data(as_text=True))
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM class_members")[0]["c"], 0)

    def test_seat_and_student_number_are_unique_in_class(self):
        _, cls = self.create_class(max_students=5)
        alice, alice_id = self.register("alice2", cls["invite_code"])
        bob, bob_id = self.register("bob2", cls["invite_code"])
        self.assertEqual(self.join(alice).status_code, 302)

        res = self.join(bob, student_no="2300099999", seat_no="D4")
        self.assertEqual(res.status_code, 409)
        self.assertIn("座位 D4 已经有人了", res.get_data(as_text=True))

        res = self.join(bob, student_no="2300012345", seat_no="E2")
        self.assertEqual(res.status_code, 409)
        self.assertIn("学号已经在本班名单里", res.get_data(as_text=True))

        self.assertEqual(self.join(bob, student_no="2300099999", seat_no="E2").status_code, 302)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM class_members")[0]["c"], 2)

    def test_seat_format_and_capacity_are_enforced(self):
        _, cls = self.create_class(max_students=1)
        client, user_id = self.register("zhangsan", cls["invite_code"])

        res = self.join(client, seat_no="H9")
        self.assertEqual(res.status_code, 400)
        self.assertIn("座位号格式应为一个大写字母（A~G）+ 1~4 的数字", res.get_data(as_text=True))

        # 班级满员：另一个账号（直接插库 + 补 invite_uses）进不来
        self.execute("INSERT INTO users(username, password_hash) VALUES('carol', 'x')")
        carol_id = self.query("SELECT id FROM users WHERE username = 'carol'")[0]["id"]
        self.add_pending(carol_id, cls["invite_code"])
        self.assertEqual(self.join(client).status_code, 302)      # 座位 1/1
        carol = self._client(carol_id)
        res = self.join(carol, full_name="李四", student_no="2300088888", seat_no="A1")
        self.assertEqual(res.status_code, 409)
        self.assertIn("班级人数已满", res.get_data(as_text=True))

    def test_student_cannot_join_a_second_class(self):
        _, first = self.create_class(name="第一个班", max_students=5)
        second_id, _ = self.create_class(name="第二个班", max_students=5)
        client, user_id = self.register("zhangsan", first["invite_code"])
        self.assertEqual(self.join(client).status_code, 302)

        # 页面层面：再进 /join-class 会直接回「我的班级」
        res = client.get("/join-class")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/my-class"))

        # 服务层：即使绕过页面直接提交，也拒绝
        with self.app.app_context():
            with self.assertRaises(classes.ClassError) as ctx:
                classes.join_class(db.get_db(), second_id, user_id,
                                   "张三", "2300012345", "A1", "城市与环境学院")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM class_members")[0]["c"], 1)

    # ---- 成绩 ---------------------------------------------------------
    def test_roster_and_student_profile_show_scores(self):
        class_id, cls = self.create_class(max_students=10)
        client, user_id = self.register("zhangsan", cls["invite_code"])
        self.assertEqual(self.join(client).status_code, 302)
        member_id = self.query("SELECT id FROM class_members WHERE user_id = ?", user_id)[0]["id"]

        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished) VALUES(?, 'vowel', 4, 3, 1, 1)", user_id)
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished) VALUES(?, 'read-translate', 2, 2, 0, 1)", user_id)
        # 未交卷的场次不计入
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished) VALUES(?, 'vowel', 10, 0, 10, 0)", user_id)

        page = self.admin.get("/admin/classes/%d" % class_id).get_data(as_text=True)
        self.assertIn("83.3%", page)          # 5 / 6
        self.assertIn("张三", page)

        profile = self.admin.get(
            "/admin/classes/%d/students/%d" % (class_id, member_id)).get_data(as_text=True)
        self.assertIn("近似音区分", profile)
        self.assertIn("看读译", profile)
        self.assertIn("83.3%", profile)
        self.assertIn("累计作答题数", profile)

    def test_homework_total_appears_once_homework_id_exists(self):
        """#16：作业总分按确认的计算方法算，未确认的作业不参与。"""
        class_id, cls = self.create_class(max_students=10)
        client, user_id = self.register("zhangsan", cls["invite_code"])
        self.assertEqual(self.join(client).status_code, 302)

        # 作业 1：全部尝试平均（80 + 60）/ 2 = 70；作业 2：最高 1 次 = 100
        self.execute(
            "INSERT INTO homework(id, title, practice_type, params_json, start_date, end_date, "
            "min_attempts, score_method, best_n, pass_score, confirmed_at, created_by) "
            "VALUES(1, '作业一', 'vowel', '{}', '2026-09-01', '2026-09-30', "
            "1, 'all', NULL, 60, '2026-09-10 12:00:00', 1)")
        self.execute(
            "INSERT INTO homework(id, title, practice_type, params_json, start_date, end_date, "
            "min_attempts, score_method, best_n, pass_score, confirmed_at, created_by) "
            "VALUES(2, '作业二', 'vowel', '{}', '2026-09-01', '2026-09-30', "
            "1, 'best', 1, 60, '2026-09-10 12:00:00', 1)")
        # 作业 3 还没确认计算方法，学生成绩不参与总成绩
        self.execute(
            "INSERT INTO homework(id, title, practice_type, params_json, start_date, end_date, "
            "min_attempts, created_by) "
            "VALUES(3, '作业三', 'vowel', '{}', '2026-09-01', '2026-09-30', 1, 1)")

        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 10, 8, 2, 1, 1)", user_id)
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 10, 6, 4, 1, 1)", user_id)
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 5, 5, 0, 1, 2)", user_id)
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 5, 2, 3, 1, 2)", user_id)
        # 未确认作业的尝试、以及非作业场次都不计入
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 5, 5, 0, 1, 3)", user_id)
        self.execute(
            "INSERT INTO practice_sessions(user_id, practice_type, total, correct_count, "
            "wrong_count, finished, homework_id) VALUES(?, 'vowel', 5, 0, 5, 1, NULL)", user_id)

        page = self.admin.get("/admin/classes/%d" % class_id).get_data(as_text=True)
        self.assertIn("170.0", page)

    # ---- 删班 ---------------------------------------------------------
    def test_delete_class_revokes_code_but_keeps_student_account(self):
        class_id, cls = self.create_class(max_students=10)
        client, user_id = self.register("zhangsan", cls["invite_code"])
        self.assertEqual(self.join(client).status_code, 302)

        res = self.admin.post("/admin/classes/%d/delete" % class_id)
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/admin/classes"))

        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM classes")[0]["c"], 0)
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM class_members")[0]["c"], 0)
        self.assertIsNotNone(
            self.query("SELECT revoked_at FROM invite_codes WHERE code = ?",
                       cls["invite_code"])[0]["revoked_at"])
        # 学生账号还在，但已经不在班里
        self.assertEqual(self.query("SELECT COUNT(*) AS c FROM users WHERE id = ?",
                                    user_id)[0]["c"], 1)
        res = client.get("/my-class")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers["Location"].endswith("/join-class"))
        page = client.get("/join-class").get_data(as_text=True)
        self.assertIn("没有找到与你账号关联的班级", page)

        self.assertEqual(self.admin.get("/admin/classes/%d" % class_id).status_code, 404)

    def test_missing_tables_show_migration_hint(self):
        self.execute("DROP TABLE class_members")
        self.execute("DROP TABLE classes")
        res = self.admin.get("/admin/classes")
        self.assertEqual(res.status_code, 200)
        self.assertIn("数据库还没升级", res.get_data(as_text=True))
        self.assertIn("scripts/init_db.py", res.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
