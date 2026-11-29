"""Issue #11 的后端与运维脚本回归。

覆盖四块：
- /api/* 对异常输入回 400（以前是 500）：题量 1e999、请求体是 JSON 数组、
  非数字题量、交卷的 session_id / 题号乱传。
- 邀请码：用完后注册页必须跟着关、open / closed / invite 三种状态下
  /api/invite/check 的说法；add 撞上已存在的码要报错、revoked 的码要能 restore。
- 扫描以磁盘/词表为准：删掉的近似音题目、句子题、Quiz3000 词都要从库里清掉；
  音频文件没了，words 里的路径要置空。
- 录音配额与孤儿清理脚本：按账号限条数/总量；清理脚本只删「够旧的、没被引用的、
  符合命名规则的」文件。

和 test_accounts_and_invites.py 一样不依赖开发库，全部临时目录自建。

    python -m unittest tests.test_backend_ops -v
"""

import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_accounts_and_invites import FreshDbTestCase, config  # noqa: E402

from scripts import cleanup_recordings, import_audio_package, init_db, manage_invite  # noqa: E402
from services import recordings as recording_files  # noqa: E402
from services import registration  # noqa: E402


def quiet():
    """把脚本里成排的 print 收进 StringIO，测试输出只留结果。"""
    return mock.patch("sys.stdout", new_callable=io.StringIO)


class ApiUserTestCase(FreshDbTestCase):
    """带一个已登录 alice 的夹具。"""

    def signed_in_client(self, username="alice"):
        client = self.app.test_client()
        with mock.patch.object(config, "REGISTER_MODE", "open"):
            self.assertEqual(self.register(username, client=client).status_code, 302)
        return client

    def post_raw(self, url, raw, client=None):
        return (client or self.alice).post(url, data=raw,
                                           content_type="application/json")

    def execute(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------- 接口健壮性

class TestInvalidInputs(ApiUserTestCase):

    def setUp(self):
        super().setUp()
        self.alice = self.signed_in_client()
        self.sid = self.alice.post("/api/practice/session",
                                   json={"practice_type": "vowel", "params": {}}).get_json()["session_id"]

    def test_json_array_body_is_400_everywhere(self):
        for url in ("/api/words", "/api/vowel/questions", "/api/vowel/answer",
                    "/api/practice/session", "/api/practice/finish"):
            res = self.post_raw(url, "[1, 2]")
            self.assertEqual(res.status_code, 400, url)
            self.assertIn("JSON 对象", res.get_json()["error"], url)

    def test_bad_counts_are_400_not_500(self):
        cases = [
            ('{"count": 1e999}', "超出范围"),
            ('{"count": [3]}', "必须是数字"),
            ('{"count": "many"}', "必须是数字"),
            ('{"count": null}', "null"),
        ]
        for raw, expected in cases:
            res = self.post_raw("/api/words", raw)
            self.assertEqual(res.status_code, 400, raw)
            self.assertIn(expected, res.get_json()["error"], raw)

        # 近似音接口同一条 as_count：session_id 在，题量是无穷大
        res = self.post_raw("/api/vowel/questions",
                            '{"group_key": "sheep-ship", "count": 1e999, "session_id": %d}' % self.sid)
        self.assertEqual(res.status_code, 400, res.get_data(as_text=True))
        self.assertIn("超出范围", res.get_json()["error"])

    def test_finish_rejects_non_integer_session_id(self):
        for value in ("1e999", "[1]", '"x"', "null"):
            res = self.post_raw("/api/practice/finish",
                                '{"session_id": %s, "records": []}' % value)
            self.assertEqual(res.status_code, 400, value)
            self.assertIn("session_id", res.get_json()["error"], value)

    def test_finish_rejects_non_list_records(self):
        res = self.alice.post("/api/practice/finish",
                              json={"session_id": self.sid, "records": {"a": 1}})
        self.assertEqual(res.status_code, 400)
        self.assertIn("records", res.get_json()["error"])

    def test_finish_rejects_infinite_seq(self):
        # 绕过出题步骤，直接给会话一份快照：只为让请求走到题号校验那一行
        self.execute("UPDATE practice_sessions SET questions_json = ? WHERE id = ?",
                     json.dumps([{"seq": 1, "type": "vowel", "options": [], "answer": 1}]),
                     self.sid)
        res = self.post_raw("/api/practice/finish",
                            '{"session_id": %d, "records": [{"seq": 1e999, "user_answer": 1}]}'
                            % self.sid)
        self.assertEqual(res.status_code, 400)
        self.assertIn("题号不是数字", res.get_json()["error"])


# ---------------------------------------------------------------- 邀请码状态

class TestInviteAvailability(FreshDbTestCase):

    def execute(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def state(self):
        with self.app.app_context():
            return registration.state()

    def check(self, code):
        return self.client.post("/api/invite/check", json={"code": code})

    def test_used_up_code_closes_the_registration_form(self):
        self.add_code("one-shot", max_uses=1)
        self.assertEqual(self.register("alice", "one-shot").status_code, 302)

        gate = self.state()
        self.assertEqual(gate["hint"], registration.EXHAUSTED_HINT)
        self.assertFalse(gate["form_open"])
        self.assertEqual(gate["codes_configured"], 0)

        html = self.client.get("/register").get_data(as_text=True)
        self.assertIn(registration.EXHAUSTED_HINT, html)
        self.assertNotIn("注 册", html, "码用完了就不该再给表单")

    def test_no_codes_and_closed_mode_have_their_own_hints(self):
        gate = self.state()
        self.assertEqual(gate["hint"], registration.NOT_CONFIGURED_HINT)
        self.assertFalse(gate["form_open"])

        with mock.patch.object(config, "REGISTER_MODE", "closed"):
            gate = self.state()
            self.assertEqual(gate["hint"], registration.CLOSED_HINT)
            self.assertFalse(gate["form_open"])
            self.assertIn(registration.CLOSED_HINT,
                          self.client.get("/register").get_data(as_text=True))

    def test_open_mode_keeps_the_form_without_an_invite_field(self):
        with mock.patch.object(config, "REGISTER_MODE", "open"):
            gate = self.state()
            self.assertTrue(gate["form_open"])
            self.assertFalse(gate["invite_required"])
            html = self.client.get("/register").get_data(as_text=True)
            self.assertIn("注 册", html)
            self.assertNotIn("邀请码（任课老师发放）", html)

    def test_check_endpoint_answers_like_the_register_gate(self):
        self.add_code("class-a")
        res = self.check("  CLASS-A ").get_json()
        self.assertEqual(res, {"ok": True, "mode": "invite", "message": "邀请码可用"})

        res = self.check("class-b").get_json()
        self.assertFalse(res["ok"])
        self.assertIn("不正确", res["message"])

        res = self.check("").get_json()
        self.assertFalse(res["ok"])
        self.assertIn("请输入", res["message"])

    def test_check_knows_a_used_up_code(self):
        self.add_code("one-shot", max_uses=1)
        self.assertEqual(self.register("alice", "one-shot").status_code, 302)
        res = self.check("one-shot").get_json()
        self.assertFalse(res["ok"])
        self.assertIn("用完", res["message"])

    def test_check_in_open_and_closed_modes(self):
        with mock.patch.object(config, "REGISTER_MODE", "open"):
            res = self.check("").get_json()
            self.assertEqual((res["ok"], res["mode"]), (True, "open"))
        with mock.patch.object(config, "REGISTER_MODE", "closed"):
            res = self.check("whatever").get_json()
            self.assertFalse(res["ok"])
            self.assertEqual(res["message"], registration.CLOSED_HINT)

    def test_check_requires_a_string_code(self):
        res = self.client.post("/api/invite/check", json={"code": 3})
        self.assertEqual(res.status_code, 400)
        self.assertIn("code", res.get_json()["error"])

    def test_add_refuses_existing_codes_and_restore_brings_one_back(self):
        self.add_code("pku2026")
        with self.assertRaises(ValueError) as ctx:
            self.add_code("pku2026")
        self.assertIn("已存在", str(ctx.exception))

        self.revoke_code("pku2026")
        with self.assertRaises(ValueError) as ctx:
            self.add_code("pku2026")
        self.assertIn("restore", str(ctx.exception), "吊销过的码要指向恢复操作")

        with self.app.app_context():
            row = registration.restore("pku2026")
        self.assertIsNone(row["revoked_at"])

        with self.assertRaises(ValueError) as ctx:
            self.add_code("pku2026")
        self.assertIn("已存在且有效", str(ctx.exception))

    def test_restore_refuses_unknown_and_active_codes(self):
        self.add_code("still-good")
        with self.app.app_context():
            with self.assertRaises(ValueError):
                registration.restore("still-good")
            with self.assertRaises(ValueError):
                registration.restore("never-existed")

    def test_count_active_skips_used_up_codes(self):
        self.add_code("one-shot", max_uses=1)
        self.add_code("shared")
        self.execute("UPDATE invite_codes SET use_count = 1 WHERE code = 'one-shot'")
        with self.app.app_context():
            self.assertEqual(registration.count_active(), 1)


class TestPurgeConfirmation(unittest.TestCase):

    def test_non_interactive_needs_yes(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=False), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertFalse(manage_invite._confirm_purge("x", assume_yes=False))
        self.assertTrue(manage_invite._confirm_purge("x", assume_yes=True))

    def test_interactive_needs_the_exact_word(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            for typed, expected in [("PURGE", True), (" PURGE ", True),
                                    ("purge", False), ("y", False)]:
                with mock.patch("builtins.input", return_value=typed):
                    self.assertEqual(manage_invite._confirm_purge("x", False), expected)
            with mock.patch("builtins.input", side_effect=EOFError):
                self.assertFalse(manage_invite._confirm_purge("x", False))


# ---------------------------------------------------------------- 扫描式清理

class ScanTestCase(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ep-scan-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.vowel_dir = os.path.join(self.root, "vowel")
        self.sentence_dir = os.path.join(self.root, "sentence")
        self.word_dir = os.path.join(self.root, "word")
        self.word3000_dir = os.path.join(self.root, "word3000")
        self.words_json = os.path.join(self.root, "quiz3000_words.json")
        for path in (self.vowel_dir, self.sentence_dir, self.word_dir, self.word3000_dir):
            os.makedirs(path)

        from db import connect
        self.db_path = os.path.join(self.root, "app.db")
        conn = connect(self.db_path)
        conn.executescript(init_db.SCHEMA)
        conn.commit()
        conn.close()

        self.patches = [
            mock.patch.object(init_db, "BASE_DIR", self.root),
            mock.patch.object(init_db, "VOWEL_AUDIO_DIR", self.vowel_dir),
            mock.patch.object(init_db, "SENTENCE_AUDIO_DIR", self.sentence_dir),
            mock.patch.object(init_db, "WORD_AUDIO_DIR", self.word_dir),
            mock.patch.object(init_db, "WORD3000_AUDIO_DIR", self.word3000_dir),
            mock.patch.object(init_db, "QUIZ3000_WORDS", self.words_json),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def conn(self):
        from db import connect
        conn = connect(self.db_path)
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        return conn

    def make_file(self, *parts, data=b"RIFF"):
        path = os.path.join(*parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path


class TestVowelAndSentencePruning(ScanTestCase):

    def test_deleted_audio_takes_the_db_rows_with_it(self):
        group_dir = os.path.join(self.vowel_dir, "sheep-ship")
        for option, word in ((1, "sheep"), (2, "ship")):
            for voice in ("f", "m"):
                self.make_file(group_dir, f"1.{option}-{word}.{voice}.wav")

        conn = self.conn()
        with quiet():
            init_db.scan_vowel_audio(conn)

        # 男女声合并成一行：两个选项各一行
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM vowel_items").fetchone()[0], 2)
        group_id = conn.execute("SELECT id FROM vowel_groups").fetchone()[0]
        for option, word in ((1, "sheep"), (2, "ship")):
            conn.execute(
                "INSERT INTO sentence_items(group_id, item_no, option_no, word, sentence, "
                "audio_f, audio_m) VALUES(?,?,?,?,?,?,?)",
                (group_id, 1, option, word, "A sentence.",
                 f"static/audio/sentence/sheep-ship/1.{option}-{word}.f.mp3",
                 f"static/audio/sentence/sheep-ship/1.{option}-{word}.m.mp3"))
        conn.commit()

        # 删掉选项 2 的两个音频：它的单词题和句子题都要跟着消失，选项 1 不动
        os.remove(os.path.join(group_dir, "1.2-ship.f.wav"))
        os.remove(os.path.join(group_dir, "1.2-ship.m.wav"))
        with quiet():
            init_db.scan_vowel_audio(conn)

        items = conn.execute("SELECT item_no, option_no, word FROM vowel_items").fetchall()
        self.assertEqual([tuple(r) for r in items], [(1, 1, "sheep")])
        sentences = conn.execute("SELECT item_no, option_no FROM sentence_items").fetchall()
        self.assertEqual([tuple(r) for r in sentences], [(1, 1)])

        # 整组目录删掉：组和它剩下的题都不该留在库里
        shutil.rmtree(group_dir)
        with quiet():
            init_db.scan_vowel_audio(conn)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM vowel_groups").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM vowel_items").fetchone()[0], 0)


class TestAdminSentenceSurvivesScan(ScanTestCase):
    """老师新建的句子题只存在库里，init_db 按磁盘重建时不能把它扫掉。"""

    def test_sentence_text_and_word_fall_back_to_the_database(self):
        conn = self.conn()
        gid = conn.execute(
            "INSERT INTO vowel_groups(group_key, label) VALUES('admin-set', '老师新开')"
        ).lastrowid
        conn.execute(
            "INSERT INTO sentence_items(group_id, item_no, option_no, word, sentence, "
            "audio_f, audio_m) VALUES(?, 7, 1, 'live', 'They live here.', "
            "'static/audio/sentence/admin-set/7.1-live.f.mp3', NULL)",
            (gid,))
        conn.commit()
        self.make_file(os.path.join(self.sentence_dir, "admin-set"), "7.1-live.f.mp3")

        with quiet(), mock.patch.object(init_db, "load_sentence_texts", return_value={}):
            registered, missing = init_db.scan_sentence_audio(conn)
        self.assertEqual((registered, missing), (1, 0))
        row = conn.execute("SELECT word, sentence, audio_f, audio_m FROM sentence_items").fetchone()
        self.assertEqual(tuple(row), ("live", "They live here.",
                                      "static/audio/sentence/admin-set/7.1-live.f.mp3", None))

        # 以后补上男声，扫描会把两轨合成同一行；整句文本仍取库里的
        self.make_file(os.path.join(self.sentence_dir, "admin-set"), "7.1-live.m.mp3")
        with quiet(), mock.patch.object(init_db, "load_sentence_texts", return_value={}):
            init_db.scan_sentence_audio(conn)
        row = conn.execute("SELECT word, sentence, audio_f, audio_m FROM sentence_items").fetchone()
        self.assertEqual(row["sentence"], "They live here.")
        self.assertTrue(row["audio_f"].endswith("7.1-live.f.mp3"))
        self.assertTrue(row["audio_m"].endswith("7.1-live.m.mp3"))

        # 音频删了，句子题也要跟着消失，不留下永远播不出声的行
        os.remove(os.path.join(self.sentence_dir, "admin-set", "7.1-live.f.mp3"))
        os.remove(os.path.join(self.sentence_dir, "admin-set", "7.1-live.m.mp3"))
        with quiet(), mock.patch.object(init_db, "load_sentence_texts", return_value={}):
            init_db.scan_sentence_audio(conn)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sentence_items").fetchone()[0], 0)


class TestQuiz3000Pruning(ScanTestCase):

    def write_word_list(self, *words):
        entries = [{"word": w, "phonetic": "/x/", "meaning_cn": "释义-" + w} for w in words]
        with open(self.words_json, "w", encoding="utf-8") as fh:
            json.dump({"words": entries}, fh, ensure_ascii=False)

    def quiz_words(self, conn):
        return [r[0] for r in conn.execute(
            "SELECT word FROM words WHERE category = 'quiz3000' ORDER BY word")]

    def test_words_follow_the_list_and_the_disk(self):
        self.write_word_list("alpha", "beta")
        self.make_file(self.word3000_dir, "alpha.f.mp3")
        self.make_file(self.word3000_dir, "beta.f.mp3")

        conn = self.conn()
        with quiet():
            init_db.scan_quiz3000_audio(conn)
        self.assertEqual(self.quiz_words(conn), ["alpha", "beta"])

        # 音频文件删了但词还在词表里：库里也要删，否则听读写会抽到一道没声音的题
        os.remove(os.path.join(self.word3000_dir, "beta.f.mp3"))
        with quiet():
            init_db.scan_quiz3000_audio(conn)
        self.assertEqual(self.quiz_words(conn), ["alpha"])

        # 词表里删掉（音频还在）：同样从词库移除；不归词表管的手写词一个都不能动
        conn.execute("INSERT INTO words(word, meaning_cn, category) VALUES('gamma','丙','vocabulary')")
        self.write_word_list("beta")
        with quiet():
            init_db.scan_quiz3000_audio(conn)
        self.assertEqual(self.quiz_words(conn), [])
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM words WHERE word='gamma'").fetchone()[0], 1)


class TestClearMissingAudioPaths(ScanTestCase):

    def test_paths_to_vanished_files_are_nulled(self):
        self.make_file(self.root, "static", "audio", "word", "kept.mp3")
        conn = self.conn()
        conn.execute(
            "INSERT INTO words(word, meaning_cn, audio_path, audio_f, audio_m) "
            "VALUES('kept-word','留着','static/audio/word/kept.mp3',"
            "'static/audio/word/kept.mp3','static/audio/word/gone.mp3')")
        conn.execute(
            "INSERT INTO words(word, meaning_cn, audio_path) "
            "VALUES('gone-word','没了','static/audio/word/gone.mp3')")
        conn.commit()

        with quiet():
            cleared = init_db.clear_missing_audio_paths(conn)
        self.assertEqual(cleared, 2)
        kept = conn.execute("SELECT audio_path, audio_f, audio_m FROM words "
                            "WHERE word='kept-word'").fetchone()
        self.assertEqual(tuple(kept), ("static/audio/word/kept.mp3",
                                       "static/audio/word/kept.mp3", None))
        gone = conn.execute("SELECT audio_path FROM words WHERE word='gone-word'").fetchone()
        self.assertIsNone(gone[0])


# ---------------------------------------------------------------- 句子清单合并

class TestSentenceTextMerge(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ep-sentence-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.texts = os.path.join(self.root, "sentence_texts.json")
        self.audio_dir = os.path.join(self.root, "sentence-audio")
        os.makedirs(self.audio_dir)
        src_f = self.make_src("a_f.mp3")
        src_m = self.make_src("a_m.mp3")
        self.manifest = os.path.join(self.root, "manifest.json")
        with open(self.manifest, "w", encoding="utf-8") as fh:
            json.dump({"items": [{
                "group_key": "group-a", "item_no": 1, "option_no": 1, "word": "sheep",
                "sentence": "A sheep is here.", "src_f": src_f, "src_m": src_m,
            }]}, fh)

        self.patches = [
            mock.patch.object(import_audio_package, "SENTENCE_TEXTS_JSON", self.texts),
            mock.patch.object(import_audio_package, "SENTENCE_AUDIO_DIR", self.audio_dir),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def make_src(self, name):
        path = os.path.join(self.root, name)
        with open(path, "wb") as fh:
            fh.write(b"mp3")
        return path

    def read_texts(self):
        with open(self.texts, encoding="utf-8") as fh:
            return json.load(fh)

    def test_partial_import_only_replaces_groups_in_the_manifest(self):
        with open(self.texts, "w", encoding="utf-8") as fh:
            json.dump({"group-b": {"1.1": "Keep me."}}, fh)

        box = {"bytes": 0, "copied": 0, "skipped": 0}
        with quiet():
            kept = import_audio_package.import_sentences(box, False, self.manifest)
        self.assertEqual(kept, 2)
        self.assertTrue(os.path.isfile(os.path.join(
            self.audio_dir, "group-a", "1.1-sheep.f.mp3")))

        texts = self.read_texts()
        self.assertEqual(texts["group-b"], {"1.1": "Keep me."})
        self.assertEqual(texts["group-a"], {"1.1": "A sheep is here."})

    def test_dry_run_writes_nothing(self):
        with open(self.texts, "w", encoding="utf-8") as fh:
            json.dump({"group-a": {"1.1": "Old sentence."}}, fh)
        box = {"bytes": 0, "copied": 0, "skipped": 0}
        with quiet():
            import_audio_package.import_sentences(box, True, self.manifest)
        self.assertEqual(self.read_texts(), {"group-a": {"1.1": "Old sentence."}})
        self.assertFalse(os.path.exists(os.path.join(self.audio_dir, "group-a")))


# ---------------------------------------------------------------- 录音配额

class TestRecordingQuota(ApiUserTestCase):

    def setUp(self):
        super().setUp()
        self.alice = self.signed_in_client()
        self.uid = self.query("SELECT id FROM users WHERE username='alice'")[0][0]
        self.rec_dir = os.path.join(self.tmp, "recordings")
        os.makedirs(self.rec_dir)

    def upload(self, payload=b"RIFF....WAVE", name="a.webm"):
        return self.alice.post("/api/recording",
                               data={"audio": (io.BytesIO(payload), name)},
                               content_type="multipart/form-data")

    def stored_names(self):
        return sorted(os.listdir(self.rec_dir))

    def test_count_quota_refuses_before_writing(self):
        with open(os.path.join(self.rec_dir, "u%d_0123456789ab.webm" % self.uid), "wb") as fh:
            fh.write(b"x")
        with mock.patch.object(config, "RECORDING_MAX_FILES", 1), \
                mock.patch.object(config, "RECORDING_MAX_MB", 100):
            res = self.upload()
        self.assertEqual(res.status_code, 429)
        self.assertIn("上限", res.get_json()["error"])
        self.assertEqual(len(self.stored_names()), 1, "配额挡下的上传不能落盘")

    def test_byte_quota_counts_existing_files_and_this_request(self):
        with open(os.path.join(self.rec_dir, "u%d_0123456789ab.webm" % self.uid), "wb") as fh:
            fh.write(b"x" * 600)
        with mock.patch.object(config, "RECORDING_MAX_FILES", 100), \
                mock.patch.object(config, "RECORDING_MAX_MB", 0.001):   # 约 1 KB
            res = self.upload(payload=b"x" * 4096)
        self.assertEqual(res.status_code, 429)
        self.assertIn("MB", res.get_json()["error"])

    def test_successful_upload_uses_the_shared_name_rule(self):
        with mock.patch.object(config, "RECORDING_MAX_FILES", 100), \
                mock.patch.object(config, "RECORDING_MAX_MB", 10):
            res = self.upload()
        self.assertEqual(res.status_code, 200, res.get_json())
        name = res.get_json()["path"].replace("\\", "/").rsplit("/", 1)[-1]
        self.assertEqual(recording_files.owner(name), self.uid)
        self.assertTrue(os.path.isfile(os.path.join(self.rec_dir, name)))


# ---------------------------------------------------------------- 孤儿录音清理

class TestCleanupRecordings(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ep-cleanup-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.rec_dir = os.path.join(self.root, "recordings")
        os.makedirs(self.rec_dir)
        self.db_path = os.path.join(self.root, "app.db")
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE practice_records (id INTEGER PRIMARY KEY, recording_path TEXT)")
        conn.executemany("INSERT INTO practice_records(recording_path) VALUES(?)",
                         [("data/recordings/u1_aaaaaaaaaaaa.webm",),
                          ("data\\recordings\\u2_bbbbbbbbbbbb.webm",),
                          (None,), ("",)])
        conn.commit()
        conn.close()

    def make_file(self, name, age_days, size=10):
        path = os.path.join(self.rec_dir, name)
        with open(path, "wb") as fh:
            fh.write(b"x" * size)
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def names(self, files):
        return sorted(name for name, _ in files)

    def test_plan_classifies_but_never_widens_the_delete_set(self):
        self.make_file("u1_aaaaaaaaaaaa.webm", 30)      # 被引用：多旧都留
        self.make_file("u2_bbbbbbbbbbbb.webm", 30)      # 旧孤儿：可删
        self.make_file("u3_cccccccccccc.webm", 0)       # 刚录完：算新的
        self.make_file("notes.txt", 30)                 # 陌生文件：不碰
        self.make_file("u1_bad.webm", 30)               # 不符合命名：不碰

        conn = sqlite3.connect(self.db_path)
        try:
            referenced = cleanup_recordings.referenced_names(conn)
        finally:
            conn.close()
        self.assertEqual(referenced, {"u1_aaaaaaaaaaaa.webm", "u2_bbbbbbbbbbbb.webm"})

        result = cleanup_recordings.plan(self.rec_dir, {"u1_aaaaaaaaaaaa.webm"}, days=7)
        self.assertEqual(self.names(result["deletable"]), ["u2_bbbbbbbbbbbb.webm"])
        self.assertEqual(self.names(result["referenced"]), ["u1_aaaaaaaaaaaa.webm"])
        self.assertEqual(self.names(result["fresh"]), ["u3_cccccccccccc.webm"])
        self.assertEqual(self.names(result["unknown"]), ["notes.txt", "u1_bad.webm"])

    def test_main_deletes_only_when_asked(self):
        old_orphan = self.make_file("u2_bbbbbbbbbbbb.webm", 30)
        referenced = self.make_file("u1_aaaaaaaaaaaa.webm", 30)
        fresh = self.make_file("u3_cccccccccccc.webm", 0)
        unknown = self.make_file("notes.txt", 30)

        # setUp 里 u2 那条记录只为测路径归一化；跑 main 之前去掉，让它成为真正的孤儿
        conn = sqlite3.connect(self.db_path)
        conn.execute("DELETE FROM practice_records WHERE recording_path LIKE '%u2%'")
        conn.commit()
        conn.close()

        patches = [
            mock.patch.object(cleanup_recordings, "resolve_recording_dir", lambda: self.rec_dir),
            mock.patch.object(cleanup_recordings, "resolve_db_path", lambda: self.db_path),
            mock.patch.object(cleanup_recordings, "connect", lambda path: sqlite3.connect(path)),
        ]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])

        with quiet():
            self.assertEqual(cleanup_recordings.main([]), 0)
        self.assertTrue(os.path.exists(old_orphan), "不加 --delete 只报告")

        with quiet():
            self.assertEqual(cleanup_recordings.main(["--days", "7", "--delete"]), 0)
        self.assertFalse(os.path.exists(old_orphan))
        for path in (referenced, fresh, unknown):
            self.assertTrue(os.path.exists(path), path)

    def test_owner_reads_the_whole_number_and_ignores_foreign_names(self):
        self.assertEqual(recording_files.owner("u10_aaaaaaaaaaaa.webm"), 10)
        self.assertEqual(recording_files.owner("u1_aaaaaaaaaaaa.webm"), 1)
        self.assertIsNone(recording_files.owner("u1_bad.webm"))
        self.assertIsNone(recording_files.owner("../../etc/passwd"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
