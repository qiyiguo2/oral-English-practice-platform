"""管理员账户、权限分级与音频管理（issue #15）。

和 test_accounts_and_invites.py 一样不碰开发库：每个用例自己建临时库、临时
static/audio 目录和回收站。权限用 session 直接注入，不走登录接口，避免每个用例
都付一次 scrypt。

    python -m unittest tests.test_admin -v
"""
import contextlib
import io
import json
import os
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
from services import audio_admin  # noqa: E402
from scripts import init_db, manage_admin  # noqa: E402


class AdminTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ep-admin-test-")
        self.db_path = os.path.join(self.tmp, "app.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(init_db.SCHEMA)
        conn.execute("INSERT INTO users(username, password_hash, is_admin) "
                     "VALUES('teacher', 'x', 1)")
        conn.execute("INSERT INTO users(username, password_hash, is_admin) "
                     "VALUES('student', 'x', 0)")
        conn.execute("INSERT INTO words(word, phonetic, meaning_cn) VALUES('abandon', '/əˈbændən/', '放弃')")
        conn.execute("INSERT INTO words(word, phonetic, meaning_cn) VALUES('ability', '/əˈbɪləti/', '能力')")
        conn.execute("INSERT INTO vowel_groups(group_key, label, description, pair_count) "
                     "VALUES('sheep-ship', '/iː/ 与 /ɪ/', '长元音与短元音', 1)")
        gid = conn.execute("SELECT id FROM vowel_groups WHERE group_key='sheep-ship'").fetchone()[0]
        conn.execute("INSERT INTO vowel_items(group_id, item_no, option_no, word, audio_f, audio_m) "
                     "VALUES(?, 1, 1, 'sheep', '', '')", (gid,))
        conn.execute("INSERT INTO vowel_items(group_id, item_no, option_no, word, audio_f, audio_m) "
                     "VALUES(?, 1, 2, 'ship', '', '')", (gid,))
        conn.commit()
        conn.close()

        self.audio_root = os.path.join(self.tmp, "static", "audio")
        for name in ("vowel", "sentence", "word", "word3000"):
            os.makedirs(os.path.join(self.audio_root, name), exist_ok=True)

        self.patches = [
            mock.patch.object(db, "DB_PATH", self.db_path),
            mock.patch.object(config, "APP_MODE", "server"),
            mock.patch.object(config, "RECORDING_DIR", os.path.join(self.tmp, "recordings")),
            mock.patch.object(config, "AUDIO_TRASH_DIR", os.path.join(self.tmp, "data", "audio-trash")),
            mock.patch.object(audio_admin, "BASE_DIR", self.tmp),
            mock.patch.object(audio_admin, "AUDIO_ROOT", self.audio_root),
        ]
        for patch in self.patches:
            patch.start()
        self.app = app_module.app
        self.app.config["TESTING"] = True
        self.admin = self._client(1)
        self.student = self._client(2)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, user_id):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = user_id
        return client

    def query(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def create_group(self, key="test-set", label="/x/ 与 /y/"):
        return self.admin.post("/admin/api/groups", data={
            "group_key": key, "label": label, "description": "测试组"})

    def upload_vowel(self, filename, item_no=1, option_no=1, word="sheep", kind="word",
                     sentence="", force=False, group_key="sheep-ship", client=None,
                     payload=b"RIFF....WAVE"):
        data = {
            "kind": kind, "group_key": group_key, "item_no": str(item_no),
            "option_no": str(option_no), "word": word, "sentence": sentence,
            "audio": (io.BytesIO(payload), filename),
        }
        if force:
            data["force"] = "1"
        return (client or self.admin).post("/admin/api/vowel/audio", data=data,
                                           content_type="multipart/form-data")

    def upload_word(self, word_id, filename, force=False, payload=b"ID3...."):
        data = {"audio": (io.BytesIO(payload), filename)}
        if force:
            data["force"] = "1"
        return self.admin.post("/admin/api/words/%d/audio" % word_id, data=data,
                               content_type="multipart/form-data")


class TestAdminPermission(AdminTestCase):
    def test_anonymous_is_sent_to_login(self):
        res = self.app.test_client().get("/admin")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

    def test_student_cannot_open_pages_or_apis(self):
        res = self.student.get("/admin")
        self.assertEqual(res.status_code, 403)
        for url in ("/admin/words", "/admin/vowel/sheep-ship", "/admin/classes"):
            self.assertEqual(self.student.get(url).status_code, 403, url)
        api = self.student.post("/admin/api/groups", data={"group_key": "x-y", "label": "x"})
        self.assertEqual(api.status_code, 403)
        self.assertIn("管理员", api.get_json()["error"])

    def test_admin_sees_pc_notice_and_tabs(self):
        res = self.admin.get("/admin")
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)
        self.assertIn("建议在电脑上", text)
        self.assertIn("词库", text)
        self.assertIn("/iː/ 与 /ɪ/", text)
        self.assertIn("新建近似音组", text)

    def test_student_nav_has_no_admin_link(self):
        self.assertNotIn("/admin", self.student.get("/").get_data(as_text=True))
        self.assertIn("/admin", self.admin.get("/").get_data(as_text=True))

    def test_local_mode_refuses_admin_even_with_a_session(self):
        with mock.patch.object(config, "APP_MODE", "local"):
            res = self.admin.get("/admin")
            self.assertEqual(res.status_code, 403)
            api = self.admin.post("/admin/api/groups", data={"group_key": "x-y", "label": "x"})
            self.assertEqual(api.status_code, 403)
            self.assertIn("本地模式", api.get_json()["error"])

    def test_admin_sections_are_admin_only(self):
        # 班级管理（issue #17）与作业布置（issue #16）都已经落地。
        classes_page = self.admin.get("/admin/classes").get_data(as_text=True)
        self.assertIn("新建班级", classes_page)
        homework_page = self.admin.get("/admin/homework").get_data(as_text=True)
        self.assertIn("布置作业", homework_page)
        for url in ("/admin/classes", "/admin/homework", "/admin/homework/new"):
            self.assertEqual(self.student.get(url).status_code, 403, url)


class TestGroupManagement(AdminTestCase):
    def test_create_group_makes_database_row_and_folders(self):
        res = self.create_group()
        self.assertEqual(res.status_code, 200, res.get_json())
        key = res.get_json()["group_key"]
        rows = self.query("SELECT label, description FROM vowel_groups WHERE group_key = ?", key)
        self.assertEqual(rows, [("/x/ 与 /y/", "测试组")])
        self.assertTrue(os.path.isdir(os.path.join(self.audio_root, "vowel", key)))
        self.assertTrue(os.path.isdir(os.path.join(self.audio_root, "sentence", key)))
        self.assertEqual(self.admin.get("/admin/vowel/" + key).status_code, 200)

    def test_create_group_accepts_the_json_the_admin_page_sends(self):
        """admin.js 的 fetch 发的是 JSON，不是表单；空表单会让老师只看到「组名格式不对」。"""
        res = self.admin.post("/admin/api/groups", json={
            "group_key": "json-set", "label": "/ɑː/ 与 /ʌ/", "description": "来自页面"},
            headers={"Origin": "http://localhost"})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()["group_key"], "json-set")
        self.assertEqual(
            self.query("SELECT label FROM vowel_groups WHERE group_key='json-set'"),
            [("/ɑː/ 与 /ʌ/",)])

    def test_duplicate_and_invalid_group_keys_are_refused(self):
        self.assertEqual(self.create_group("dup-set").status_code, 200)
        dup = self.create_group("dup-set")
        self.assertEqual(dup.status_code, 400)
        self.assertIn("已经有", dup.get_json()["error"])
        bad = self.create_group("Bad Key")
        self.assertEqual(bad.status_code, 400)

    def test_delete_group_moves_files_and_cascades(self):
        self.assertEqual(self.create_group("gone-set").status_code, 200)
        self.assertEqual(
            self.upload_vowel("1.1-live.f.wav", item_no=1, option_no=1, word="live",
                              group_key="gone-set").status_code, 200)
        self.assertEqual(
            self.upload_vowel("1.1-live.f.mp3", item_no=1, option_no=1, word="live",
                              kind="sentence", sentence="They live here.",
                              group_key="gone-set").status_code, 200)
        res = self.admin.post("/admin/api/groups/gone-set/delete")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.query("SELECT COUNT(*) FROM vowel_groups WHERE group_key='gone-set'"), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM vowel_items WHERE word='live'"), [(0,)])
        self.assertFalse(os.path.isdir(os.path.join(self.audio_root, "vowel", "gone-set")))
        trash = os.path.join(self.tmp, "data", "audio-trash")
        found = []
        for root, _, files in os.walk(trash):
            found.extend(files)
        self.assertTrue(any(name.endswith("live.f.wav") for name in found), found)
        self.assertTrue(any(name.endswith("live.f.mp3") for name in found), found)

    def test_unknown_group_is_404(self):
        self.assertEqual(self.admin.get("/admin/vowel/nope-set").status_code, 404)
        self.assertEqual(self.admin.post("/admin/api/groups/nope-set/delete").status_code, 404)


class TestVowelAudio(AdminTestCase):
    def test_upload_word_audio_creates_row_and_file(self):
        res = self.upload_vowel("2.1-live.f.wav", item_no=2, option_no=1, word="live")
        self.assertEqual(res.status_code, 200, res.get_json())
        body = res.get_json()
        self.assertTrue(body["path"].endswith("vowel/sheep-ship/2.1-live.f.wav"), body)
        self.assertTrue(os.path.isfile(os.path.join(self.audio_root, "vowel", "sheep-ship",
                                                    "2.1-live.f.wav")))
        rows = self.query("SELECT word, audio_f, audio_m FROM vowel_items "
                          "WHERE item_no=2 AND option_no=1")
        self.assertEqual(rows, [("live", "static/audio/vowel/sheep-ship/2.1-live.f.wav", "")])
        self.assertEqual(
            self.query("SELECT pair_count FROM vowel_groups WHERE group_key='sheep-ship'"), [(2,)])

        res = self.upload_vowel("2.1-live.m.mp3", item_no=2, option_no=1, word="live")
        self.assertEqual(res.status_code, 200, res.get_json())
        rows = self.query("SELECT audio_f, audio_m FROM vowel_items WHERE item_no=2 AND option_no=1")
        self.assertTrue(rows[0][0].endswith(".wav"))
        self.assertTrue(rows[0][1].endswith("2.1-live.m.mp3"))

    def test_misspelled_filename_is_refused_until_force(self):
        res = self.upload_vowel("2.1-lve.f.wav", item_no=2, option_no=1, word="live")
        self.assertEqual(res.status_code, 409, res.get_json())
        body = res.get_json()
        self.assertTrue(body["needs_force"])
        self.assertIn("live", body["suggestions"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM vowel_items WHERE item_no=2"), [(0,)])

        res = self.upload_vowel("2.1-lve.f.wav", item_no=2, option_no=1, word="live", force=True)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith("2.1-live.f.wav"))
        self.assertTrue(os.path.isfile(os.path.join(self.audio_root, "vowel", "sheep-ship",
                                                    "2.1-live.f.wav")))
        self.assertEqual(self.query("SELECT word FROM vowel_items WHERE item_no=2"), [("live",)])

    def test_item_number_mismatch_is_refused_and_force_renames(self):
        res = self.upload_vowel("9.9-live.f.wav", item_no=2, option_no=1, word="live")
        self.assertEqual(res.status_code, 409)
        self.assertTrue(res.get_json()["needs_force"])
        res = self.upload_vowel("9.9-live.f.wav", item_no=2, option_no=1, word="live", force=True)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith("2.1-live.f.wav"))

    def test_bad_filename_and_bad_extension_are_refused(self):
        self.assertEqual(self.upload_vowel("live.wav").status_code, 400)
        self.assertEqual(self.upload_vowel("1.1-sheep.f.ogg").status_code, 400)
        self.assertEqual(self.upload_vowel("", item_no="x").status_code, 400)

    def test_delete_voice_clears_column_and_moves_to_trash(self):
        self.assertEqual(self.upload_vowel("1.1-sheep.f.wav").status_code, 200)
        res = self.admin.post("/admin/api/vowel/audio/delete", json={
            "kind": "word", "group_key": "sheep-ship", "item_no": 1,
            "option_no": 1, "voice": "f"})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.query(
            "SELECT audio_f FROM vowel_items WHERE item_no=1 AND option_no=1"), [("",)])
        self.assertFalse(os.path.isfile(os.path.join(self.audio_root, "vowel", "sheep-ship",
                                                     "1.1-sheep.f.wav")))
        trash = os.path.join(self.tmp, "data", "audio-trash")
        names = [name for _, _, files in os.walk(trash) for name in files]
        self.assertIn("1.1-sheep.f.wav", names)

    def test_sentence_question_can_start_without_a_word_item(self):
        """句子题可以独立新建：不必先在单词题库里传同一个题号。"""
        res = self.upload_vowel("2.1-live.f.mp3", item_no=2, option_no=1, word="live",
                                kind="sentence", sentence="They live here.")
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith(
            "sentence/sheep-ship/2.1-live.f.mp3"))
        self.assertEqual(self.query("SELECT COUNT(*) FROM vowel_items WHERE item_no=2"), [(0,)])
        self.assertEqual(
            self.query("SELECT word, sentence, audio_f, audio_m FROM sentence_items"),
            [("live", "They live here.",
              "static/audio/sentence/sheep-ship/2.1-live.f.mp3", None)])

        # 补另一个性别时单词框可以留空，沿用这道句子题已有的词
        res = self.upload_vowel("2.1-live.m.mp3", item_no=2, option_no=1, word="",
                                kind="sentence", sentence="They live here.")
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(
            self.query("SELECT word, audio_f, audio_m FROM sentence_items WHERE item_no=2"),
            [("live", "static/audio/sentence/sheep-ship/2.1-live.f.mp3",
              "static/audio/sentence/sheep-ship/2.1-live.m.mp3")])

        # 只传了一个选项时还不能算一组句子题
        from services import practice
        with self.app.test_request_context():
            counts = {row["group_key"]: row["sentence_pair_count"]
                      for row in practice.list_vowel_groups()}
        self.assertEqual(counts["sheep-ship"], 0)

        # 第二个选项按同样方式新建；随后这道题应该能真的出出来
        res = self.upload_vowel("2.2-leave.m.mp3", item_no=2, option_no=2, word="leave",
                                kind="sentence", sentence="They leave here.")
        self.assertEqual(res.status_code, 200, res.get_json())

        with self.app.test_request_context():
            counts = {row["group_key"]: row["sentence_pair_count"]
                      for row in practice.list_vowel_groups()}
            questions = practice.build_sentence_questions("sheep-ship", 2)
        self.assertEqual(counts["sheep-ship"], 1)
        self.assertEqual(len(questions), 2)
        for question in questions:
            self.assertEqual(len(question["options"]), 2)
            self.assertTrue(all(option["sentence"] for option in question["options"]))

        page = self.admin.get("/admin/vowel/sheep-ship").get_data(as_text=True)
        self.assertIn("They live here.", page)
        self.assertIn("They leave here.", page)

        # 新题号必须填选项单词；已有单词题的题号可以留空沿用
        res = self.upload_vowel("3.1-any.f.mp3", item_no=3, option_no=1, word="",
                                kind="sentence", sentence="Any sentence.")
        self.assertEqual(res.status_code, 400)
        self.assertIn("请填写选项单词", res.get_json()["error"])

        res = self.upload_vowel("1.1-sheep.f.mp3", item_no=1, option_no=1, word="",
                                kind="sentence", sentence="A sheep is here.")
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(
            self.query("SELECT word, sentence FROM sentence_items WHERE item_no=1"),
            [("sheep", "A sheep is here.")])

    def test_sentence_text_is_required_and_voice_delete_removes_empty_row(self):
        res = self.upload_vowel("2.1-live.f.mp3", item_no=2, option_no=1, word="live",
                                kind="sentence", sentence="")
        self.assertEqual(res.status_code, 400)
        self.assertIn("整句文本", res.get_json()["error"])

        res = self.upload_vowel("1.1-ship.f.mp3", item_no=1, option_no=1, word="ship",
                                kind="sentence", sentence="A ship is here.")
        self.assertEqual(res.status_code, 400)
        self.assertIn("不一致", res.get_json()["error"])

        self.assertEqual(self.upload_vowel("2.1-live.f.mp3", item_no=2, option_no=1,
                                           word="live", kind="sentence",
                                           sentence="They live here.").status_code, 200)
        res = self.upload_vowel("2.1-leave.m.mp3", item_no=2, option_no=1, word="leave",
                                kind="sentence", sentence="They live here.")
        self.assertEqual(res.status_code, 400)
        self.assertIn("已有的句子题", res.get_json()["error"])

        # 删掉唯一一个性别后，整行消失（没有音频的句子出不了题）
        res = self.admin.post("/admin/api/vowel/audio/delete", json={
            "kind": "sentence", "group_key": "sheep-ship", "item_no": 2,
            "option_no": 1, "voice": "f"})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.query("SELECT COUNT(*) FROM sentence_items"), [(0,)])


class TestWordBank(AdminTestCase):
    def word_id(self, word="abandon"):
        return self.query("SELECT id FROM words WHERE word = ?", word)[0][0]

    def test_search_finds_word_and_shows_meaning_editor(self):
        res = self.admin.get("/admin/words?q=aband")
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)
        self.assertIn("abandon", text)
        self.assertNotIn("ability", text)
        self.assertIn("释义", text)

    def test_upload_female_male_and_single_tracks(self):
        wid = self.word_id()
        res = self.upload_word(wid, "abandon.f.mp3")
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith("word3000/abandon.f.mp3"))
        self.assertTrue(os.path.isfile(os.path.join(self.audio_root, "word3000", "abandon.f.mp3")))

        res = self.upload_word(wid, "abandon.mp3")
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith("word/abandon.mp3"))
        rows = self.query("SELECT audio_f, audio_path FROM words WHERE id = ?", wid)
        self.assertTrue(rows[0][0].endswith("abandon.f.mp3"))
        self.assertTrue(rows[0][1].endswith("word/abandon.mp3"))

    def test_misspelled_word_audio_is_refused_until_force(self):
        wid = self.word_id()
        res = self.upload_word(wid, "abandno.f.mp3")
        self.assertEqual(res.status_code, 409, res.get_json())
        self.assertTrue(res.get_json()["needs_force"])
        self.assertIn("abandon", res.get_json()["suggestions"])
        self.assertEqual(self.query("SELECT audio_f FROM words WHERE id = ?", wid), [(None,)])

        res = self.upload_word(wid, "abandno.f.mp3", force=True)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()["path"].endswith("abandon.f.mp3"))
        self.assertTrue(os.path.isfile(os.path.join(self.audio_root, "word3000", "abandon.f.mp3")))
        self.assertEqual(self.query("SELECT audio_f FROM words WHERE id = ?", wid),
                         [("static/audio/word3000/abandon.f.mp3",)])

    def test_edit_meaning_and_reject_blank(self):
        wid = self.word_id()
        res = self.admin.post("/admin/api/words/%d/meaning" % wid,
                              json={"meaning_cn": "放弃；抛弃"})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.query("SELECT meaning_cn FROM words WHERE id = ?", wid),
                         [("放弃；抛弃",)])
        blank = self.admin.post("/admin/api/words/%d/meaning" % wid, json={"meaning_cn": "  "})
        self.assertEqual(blank.status_code, 400)

    def test_delete_word_audio_moves_file_to_trash(self):
        wid = self.word_id()
        self.assertEqual(self.upload_word(wid, "abandon.f.mp3").status_code, 200)
        res = self.admin.post("/admin/api/words/%d/audio/delete" % wid, json={"slot": "f"})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.query("SELECT audio_f FROM words WHERE id = ?", wid), [(None,)])
        self.assertFalse(os.path.isfile(os.path.join(self.audio_root, "word3000", "abandon.f.mp3")))
        names = [name for _, _, files in os.walk(os.path.join(self.tmp, "data", "audio-trash"))
                 for name in files]
        self.assertIn("abandon.f.mp3", names)

    def test_unknown_word_and_bad_slot(self):
        self.assertEqual(self.upload_word(9999, "abandon.f.mp3").status_code, 404)
        res = self.admin.post("/admin/api/words/%d/audio/delete" % self.word_id(),
                              json={"slot": "bogus"})
        self.assertEqual(res.status_code, 400)

    def test_create_word_appears_immediately_with_audio_slots(self):
        res = self.admin.post("/admin/words/new", data={
            "word": "benefit", "phonetic": "/ˈbenɪfɪt/",
            "meaning_cn": "益处；受益", "example": "It will benefit everyone.",
        })
        self.assertEqual(res.status_code, 302, res.get_data(as_text=True))
        self.assertIn("q=benefit", res.headers["Location"])
        self.assertIn("created=benefit", res.headers["Location"])
        self.assertEqual(
            self.query("SELECT word, phonetic, meaning_cn, example, audio_f, audio_m "
                       "FROM words WHERE word = 'benefit'"),
            [("benefit", "/ˈbenɪfɪt/", "益处；受益", "It will benefit everyone.", None, None)])

        page = self.admin.get(res.headers["Location"]).get_data(as_text=True)
        self.assertIn("已新增「benefit」", page)
        self.assertIn("benefit", page)
        self.assertIn("女 缺失", page)

        # 大小写不同也算重复；空白释义和非法拼写都退回页面并说明原因
        dup = self.admin.post("/admin/words/new", data={
            "word": "Benefit", "meaning_cn": "好处"})
        self.assertEqual(dup.status_code, 302)
        page = self.admin.get(dup.headers["Location"]).get_data(as_text=True)
        self.assertIn("已经有「benefit」", page)
        self.assertEqual(self.query("SELECT COUNT(*) FROM words WHERE lower(word)='benefit'"),
                         [(1,)])

        blank = self.admin.post("/admin/words/new", data={"word": "usable", "meaning_cn": " "})
        self.assertIn("中文释义不能为空",
                      self.admin.get(blank.headers["Location"]).get_data(as_text=True))
        bad = self.admin.post("/admin/words/new", data={"word": "123abc", "meaning_cn": "数字"})
        self.assertIn("英文字母", self.admin.get(bad.headers["Location"]).get_data(as_text=True))
        self.assertEqual(self.query("SELECT COUNT(*) FROM words WHERE word IN ('usable','123abc')"),
                         [(0,)])

    def test_word_pager_is_at_top_and_bottom_and_supports_jump(self):
        rows = [("word%03d" % i, "释义 %d" % i) for i in range(1, 121)]
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executemany("INSERT INTO words(word, meaning_cn) VALUES(?, ?)", rows)
            conn.commit()
        finally:
            conn.close()

        page = self.admin.get("/admin/words?page=2&q=word").get_data(as_text=True)
        self.assertEqual(page.count('aria-label="词库翻页（顶部）"'), 1)
        self.assertEqual(page.count('aria-label="词库翻页（底部）"'), 1)
        self.assertEqual(page.count('id="page-jump-top"'), 1)
        self.assertEqual(page.count('id="page-jump-bottom"'), 1)
        self.assertIn("第 2 / 3 页", page)
        for position in ("顶部", "底部"):
            nav = page.split('aria-label="词库翻页（%s）"' % position, 1)[1].split("</nav>", 1)[0]
            self.assertIn('name="q" value="word"', nav)
            self.assertIn('name="page"', nav)
        self.assertIn("word051", page)      # 每页 50 条，第 2 页从 51 开始
        self.assertNotIn("word001", page)

        # 越界页码收口到最后一页，不会出现空白页
        page = self.admin.get("/admin/words?q=word&page=999").get_data(as_text=True)
        self.assertIn("第 3 / 3 页", page)
        self.assertIn("word101", page)

    def test_global_search_returns_vowel_sentence_and_word_hits(self):
        self.assertEqual(self.upload_vowel("1.1-sheep.f.wav").status_code, 200)
        self.assertEqual(self.upload_vowel("1.1-sheep.f.mp3", kind="sentence",
                                           sentence="A sheep is here.").status_code, 200)
        res = self.admin.get("/admin?q=sheep")
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)
        self.assertIn("搜索结果：sheep", text)
        self.assertIn("近似音单词", text)
        self.assertIn("近似音整句", text)
        self.assertIn("A sheep is here.", text)
        # 词库没有 sheep，搜索结果里就不该冒出一个假的词库条目
        self.assertNotIn("在词库中打开", text)


class TestAdminMigration(unittest.TestCase):
    OLD = """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL, nickname TEXT, created_at TIMESTAMP);
    INSERT INTO users(username, password_hash) VALUES('old-student', 'x');
    """

    def test_old_users_table_gets_is_admin_default_zero(self):
        tmp = tempfile.mkdtemp(prefix="ep-admin-migrate-")
        try:
            conn = sqlite3.connect(os.path.join(tmp, "app.db"))
            conn.executescript(self.OLD)
            init_db.migrate_users_admin_column(conn)
            init_db.migrate_users_admin_column(conn)      # 幂等
            columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            self.assertIn("is_admin", columns)
            self.assertEqual(conn.execute(
                "SELECT username, is_admin FROM users").fetchall(), [("old-student", 0)])
            conn.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestManageAdminCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ep-manage-admin-")
        self.db_path = os.path.join(self.tmp, "app.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(init_db.SCHEMA)
        conn.execute("INSERT INTO users(username, password_hash, is_admin) VALUES('teacher', 'x', 1)")
        conn.execute("INSERT INTO users(username, password_hash, is_admin) VALUES('alice', 'x', 0)")
        conn.commit()
        conn.close()
        self.patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            manage_admin.main(argv)
        return out.getvalue()

    def is_admin(self, username):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute("SELECT is_admin FROM users WHERE username=?", (username,)).fetchone()[0]
        finally:
            conn.close()

    def test_grant_list_revoke(self):
        self.assertIn("已升为管理员", self.run_cli(["grant", "alice"]))
        self.assertEqual(self.is_admin("alice"), 1)
        listing = self.run_cli(["list"])
        self.assertIn("管理员 2 个", listing)
        self.assertIn("alice", listing)
        self.assertIn("已收回", self.run_cli(["revoke", "alice"]))
        self.assertEqual(self.is_admin("alice"), 0)

    def test_cannot_revoke_the_last_admin_or_unknown_user(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(["revoke", "teacher"])
        self.assertIn("最后一个管理员", str(ctx.exception))
        self.assertEqual(self.is_admin("teacher"), 1)
        with self.assertRaises(SystemExit):
            self.run_cli(["grant", "nobody"])

    def test_old_database_gets_the_column_before_grant(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("ALTER TABLE users DROP COLUMN is_admin")
        conn.commit()
        conn.close()
        self.assertIn("已为老库补上 is_admin", self.run_cli(["grant", "alice"]))
        self.assertEqual(self.is_admin("alice"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
