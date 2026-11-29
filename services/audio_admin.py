# services/audio_admin.py
"""管理员音频面板的读写层：组、单词音频、句子音频、词库音频与释义。

界面在 app.py 的 /admin 路由和 templates/admin/ 里，这里只做三件事：
  1. 把网页上传的文件按平台约定落到 static/audio/ 下的正确位置（文件名统一重写成
     规范格式，前端传来的文件名只用来判断「有没有拼错」）；
  2. 同步更新 vowel_items / sentence_items / words，让页面立刻生效，不必跑 init_db；
  3. 删除音频时**不真删**，挪进 config.AUDIO_TRASH_DIR（默认 data/audio-trash），
     老师误删还能从服务器上找回。

命名约定（页面上也会写给老师看）：
  近似音单词   <题号>.<选项>-<单词>.<f|m>.<wav|mp3>   如 3.1-live.f.wav
  近似音句子   同上，放在 static/audio/sentence/<组名>/，需同时填整句文本
  词库单词     <单词>.<f|m>.<wav|mp3>（存 word3000/）或 <单词>.<wav|mp3>（存 word/）

拼写检查：上传文件名里的单词和表单/词库里的单词不一致时，先给最接近的几个词，
拒绝保存（needs_force=True）；老师确认「就是要传」再带 force=1 重传一次，
这时按表单里的正确单词改名保存 —— 强行上传也不会把拼错的文件名留在磁盘上。
"""
import difflib
import os
import re
import shutil
import sqlite3
import time

import config

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIO_ROOT = os.path.join(BASE_DIR, "static", "audio")

AUDIO_EXTENSIONS = ("wav", "mp3")
VOICES = ("f", "m")

# 组名就是 static/audio/vowel 下的目录名，也是学生端 URL 里的参数
GROUP_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
# 近似音单词/句子：n.m-word.f.wav / n.m-word.m.mp3
ITEM_AUDIO_RE = re.compile(r"^(\d{1,4})\.(\d{1,2})-(.+?)\.([fm])\.(wav|mp3)$", re.IGNORECASE)
# 词库单词：word.f.mp3 / word.m.mp3 / word.mp3
WORD_AUDIO_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9' \-]*?)(?:\.([fm]))?\.(wav|mp3)$", re.IGNORECASE)
WORD_TEXT_RE = re.compile(r"^[A-Za-z][A-Za-z' \-]{0,63}$")


class AdminAudioError(ValueError):
    """可以直接展示给老师看的失败原因。

    needs_force=True 表示「文件名看着像拼错了」，前端据此弹一次确认；
    老师确认后带 force=1 重传，就按表单里的单词存成规范文件名。
    """

    def __init__(self, message, status=400, suggestions=None, needs_force=False):
        super().__init__(message)
        self.status = status
        self.suggestions = list(suggestions or [])
        self.needs_force = needs_force


# ------------------------------------------------------------------ 路径

def _audio_subdir(name):
    return os.path.join(AUDIO_ROOT, name)


def vowel_dir():
    return _audio_subdir("vowel")


def sentence_dir():
    return _audio_subdir("sentence")


def word_dir():
    return _audio_subdir("word")


def word3000_dir():
    return _audio_subdir("word3000")


def trash_root():
    raw = (config.AUDIO_TRASH_DIR or "data/audio-trash").replace("\\", "/")
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return os.path.normpath(os.path.join(BASE_DIR, raw))


def static_rel(path):
    """绝对路径 → 库里存的 static/audio/... 相对路径。"""
    rel = os.path.relpath(path, BASE_DIR).replace("\\", "/")
    if not rel.startswith("static/audio/"):
        raise AdminAudioError("内部路径不在 static/audio 下：%s" % rel, status=500)
    return rel


def audio_abs(rel):
    """库里的相对路径 → 绝对路径，并挡住 .. 之类的越界。"""
    rel = str(rel or "").replace("\\", "/")
    parts = rel.split("/")
    if ".." in parts or not rel.startswith("static/audio/"):
        raise AdminAudioError("音频路径不合法：%s" % rel)
    full = os.path.join(BASE_DIR, *parts)
    root = os.path.realpath(AUDIO_ROOT)
    if not os.path.realpath(full).startswith(root + os.sep):
        raise AdminAudioError("音频路径越界：%s" % rel)
    return full


def _prune_empty_dirs(start):
    """删完文件后把空目录往上收，但不要越过 static/audio。"""
    root = os.path.normpath(AUDIO_ROOT)
    current = os.path.normpath(start)
    while current.startswith(root + os.sep):
        try:
            os.rmdir(current)
        except OSError:
            return
        current = os.path.dirname(current)


def move_to_trash(rel):
    """把 static/audio 下的文件挪到回收站，返回回收站里的相对路径（没有文件则 None）。"""
    if not rel:
        return None
    full = audio_abs(rel)
    if not os.path.isfile(full):
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(trash_root(), stamp, *rel.replace("\\", "/").split("/"))
    if os.path.exists(dest):
        stem, ext = os.path.splitext(dest)
        index = 1
        while os.path.exists("%s-%d%s" % (stem, index, ext)):
            index += 1
        dest = "%s-%d%s" % (stem, index, ext)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(full, dest)
    _prune_empty_dirs(os.path.dirname(full))
    return os.path.relpath(dest, BASE_DIR).replace("\\", "/")


def save_upload(file_storage, dest_abs):
    """把上传文件存到 dest_abs（同名旧文件先挪回收站），返回相对路径。"""
    original = (file_storage.filename or "").replace("\\", "/")
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in AUDIO_EXTENSIONS:
        raise AdminAudioError(
            "只接受 %s 音频；你上传的是「%s」" % (" / ".join(AUDIO_EXTENSIONS), original or "空文件名"))
    if os.path.exists(dest_abs):
        move_to_trash(static_rel(dest_abs))
    os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
    tmp = dest_abs + ".part"
    file_storage.save(tmp)
    if os.path.getsize(tmp) == 0:
        os.remove(tmp)
        raise AdminAudioError("上传的文件是空的，请检查后重传")
    os.replace(tmp, dest_abs)
    return static_rel(dest_abs)


# ------------------------------------------------------------------ 文件名解析

def parse_item_audio(filename):
    match = ITEM_AUDIO_RE.match(os.path.basename((filename or "").replace("\\", "/")))
    if not match:
        return None
    return {
        "item_no": int(match.group(1)),
        "option_no": int(match.group(2)),
        "word": match.group(3),
        "voice": match.group(4).lower(),
        "ext": match.group(5).lower(),
    }


def parse_word_audio(filename):
    match = WORD_AUDIO_RE.match(os.path.basename((filename or "").replace("\\", "/")))
    if not match:
        return None
    return {
        "word": match.group(1).strip(),
        "voice": (match.group(2) or "").lower() or None,
        "ext": match.group(3).lower(),
    }


def suggest_words(conn, word, limit=3):
    """词库里和 word 最接近的几个写法；大小写只有一个字母之差时也认。"""
    word = (word or "").strip()
    if not word:
        return []
    exact = conn.execute(
        "SELECT word FROM words WHERE lower(word) = lower(?) LIMIT 5", (word,)
    ).fetchall()
    if exact:
        return [row["word"] for row in exact]
    pool = [row["word"] for row in conn.execute("SELECT word FROM words").fetchall()]
    return difflib.get_close_matches(word, pool, n=limit, cutoff=0.72)


def _with_expected(expected, suggestions):
    out = [expected]
    seen = {expected.lower()}
    for item in suggestions or []:
        if item and item.lower() not in seen:
            out.append(item)
            seen.add(item.lower())
    return out


# ------------------------------------------------------------------ 组与音频

def require_group(conn, group_key):
    row = conn.execute(
        "SELECT * FROM vowel_groups WHERE group_key = ?", ((group_key or "").strip(),)
    ).fetchone()
    if not row:
        raise AdminAudioError("近似音组不存在：%s" % group_key, status=404)
    return row


def list_groups(conn):
    return conn.execute(
        "SELECT g.*, "
        " (SELECT COUNT(DISTINCT v.item_no) FROM vowel_items v WHERE v.group_id = g.id) AS pairs, "
        " (SELECT COUNT(*) FROM ("
        "   SELECT s.item_no FROM sentence_items s WHERE s.group_id = g.id "
        "   AND (s.audio_f IS NOT NULL OR s.audio_m IS NOT NULL) "
        "   GROUP BY s.item_no HAVING COUNT(*) >= 2"
        " )) AS sentence_pairs "
        "FROM vowel_groups g ORDER BY g.group_key"
    ).fetchall()


def word_stats(conn):
    total = conn.execute("SELECT COUNT(*) AS c FROM words").fetchone()["c"]
    no_audio = conn.execute(
        "SELECT COUNT(*) AS c FROM words WHERE audio_path IS NULL AND audio_f IS NULL AND audio_m IS NULL"
    ).fetchone()["c"]
    return {"total": total, "no_audio": no_audio}


def create_word(conn, word, phonetic="", meaning_cn="", example=""):
    """老师新增一个词库单词；音频留到列表里再上传。

    和 init_db 的 5033 个词共用一张表，所以这里也要守同样的底线：拼写、
    中文释义不能空，长度别超过词的练习页能显示的范围。
    """
    word = (word or "").strip()
    if not WORD_TEXT_RE.match(word):
        raise AdminAudioError(
            "单词只能由英文字母、空格、连字符或撇号组成，最多 64 个字符")
    phonetic = (phonetic or "").strip()
    meaning = (meaning_cn or "").strip()
    example = (example or "").strip()
    if not meaning:
        raise AdminAudioError("中文释义不能为空；听读写和看读译都靠它判对错")
    if len(phonetic) > 100:
        raise AdminAudioError("音标最多 100 个字符")
    if len(meaning) > 500:
        raise AdminAudioError("释义最多 500 个字符")
    if len(example) > 500:
        raise AdminAudioError("例句最多 500 个字符")
    existing = conn.execute(
        "SELECT word FROM words WHERE lower(word) = lower(?)", (word,)).fetchone()
    if existing:
        raise AdminAudioError("词库里已经有「%s」了，直接搜索它就能改释义或传音频"
                              % existing["word"])
    try:
        cur = conn.execute(
            "INSERT INTO words(word, phonetic, meaning_cn, example) VALUES(?,?,?,?)",
            (word, phonetic or None, meaning, example or None),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise AdminAudioError("词库里已经有「%s」了" % word)
    return {"word_id": cur.lastrowid, "word": word}


def create_group(conn, group_key, label, description=""):
    key = (group_key or "").strip().lower()
    label = (label or "").strip()
    description = (description or "").strip()
    if not GROUP_KEY_RE.match(key):
        raise AdminAudioError(
            "组名只能用 2~40 个小写字母、数字或连字符，并且以字母/数字开头，"
            "例如 sheep-ship（它就是 static/audio/vowel 下的目录名）")
    if not label:
        raise AdminAudioError("请填写音标说明，例如 /iː/ 与 /ɪ/")
    if len(label) > 120 or len(description) > 500:
        raise AdminAudioError("音标说明最多 120 字，描述最多 500 字")
    try:
        conn.execute(
            "INSERT INTO vowel_groups(group_key, label, description, pair_count) VALUES(?,?,?,0)",
            (key, label, description),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise AdminAudioError("已经有一组叫 %s 的近似音了，换一个组名" % key)
    os.makedirs(os.path.join(vowel_dir(), key), exist_ok=True)
    os.makedirs(os.path.join(sentence_dir(), key), exist_ok=True)
    return {"group_key": key, "label": label}


def delete_group(conn, group_key):
    group = require_group(conn, group_key)
    for base in (vowel_dir(), sentence_dir()):
        folder = os.path.join(base, group_key)
        if os.path.isdir(folder):
            for name in sorted(os.listdir(folder)):
                full = os.path.join(folder, name)
                if os.path.isfile(full):
                    move_to_trash(static_rel(full))
            shutil.rmtree(folder, ignore_errors=True)
    conn.execute("DELETE FROM sentence_items WHERE group_id = ?", (group["id"],))
    conn.execute("DELETE FROM vowel_items WHERE group_id = ?", (group["id"],))
    conn.execute("DELETE FROM vowel_groups WHERE id = ?", (group["id"],))
    conn.commit()
    return {"group_key": group_key}


def add_item_audio(conn, group_key, item_no, option_no, word, file_storage,
                   kind="word", sentence="", force=False):
    """上传一条近似音单词/句子音频；文件名不合规范时抛 AdminAudioError。"""
    group = require_group(conn, group_key)
    try:
        item_no = int(item_no)
        option_no = int(option_no)
    except (TypeError, ValueError):
        raise AdminAudioError("题号和选项必须是数字")
    if not 1 <= item_no <= 999:
        raise AdminAudioError("题号必须在 1~999 之间")
    if option_no not in (1, 2):
        raise AdminAudioError("选项只能是 1 或 2")

    parsed = parse_item_audio(file_storage.filename)
    if not parsed:
        raise AdminAudioError(
            "文件名不符合规范。单词音频应命名为「题号.选项-单词.性别.wav/mp3」，"
            "例如 1.1-live.f.wav；句子音频把同一个名字放进句子目录。文件名里要有 .f 或 .m。")

    if (parsed["item_no"] != item_no or parsed["option_no"] != option_no) and not force:
        canonical = "%d.%d-%s.%s.%s" % (item_no, option_no, word or parsed["word"],
                                        parsed["voice"], parsed["ext"])
        raise AdminAudioError(
            "文件名里的题号/选项（%d.%d）和表单（%d.%d）对不上。"
            "规范写法是「题号.选项-单词.性别.扩展名」，例如 %s"
            % (parsed["item_no"], parsed["option_no"], item_no, option_no, canonical),
            status=409, suggestions=[canonical], needs_force=True)

    voice = parsed["voice"]
    ext = parsed["ext"]

    if kind == "sentence":
        sentence = (sentence or "").strip()
        if not sentence:
            raise AdminAudioError("句子音频要同时填写整句文本，结果页回看时显示的就是它")
        if len(sentence) > 500:
            raise AdminAudioError("整句文本最多 500 个字符")
        row = conn.execute(
            "SELECT * FROM vowel_items WHERE group_id = ? AND item_no = ? AND option_no = ?",
            (group["id"], item_no, option_no)).fetchone()
        form_word = (word or "").strip()
        existing_sentence = conn.execute(
            "SELECT word FROM sentence_items WHERE group_id = ? AND item_no = ? AND option_no = ?",
            (group["id"], item_no, option_no)).fetchone()
        if row:
            canonical_word = row["word"]
            if form_word and form_word.lower() != canonical_word.lower():
                raise AdminAudioError(
                    "第 %d 组选项 %d 在单词题库里是「%s」，和表单里的「%s」不一致。"
                    "要沿用单词题就留空单词框；如果是全新的句子题，请换一个题号。"
                    % (item_no, option_no, canonical_word, form_word))
        elif existing_sentence:
            # 已经在管理页建好的独立句子题：补另一个性别时单词框可以留空，
            # 沿用第一次填的词；但不能悄悄把选项单词换掉。
            canonical_word = existing_sentence["word"]
            if form_word and form_word.lower() != canonical_word.lower():
                raise AdminAudioError(
                    "第 %d 组选项 %d 已有的句子题是「%s」，和表单里的「%s」不一致。"
                    "补传另一个性别时单词框可以留空。"
                    % (item_no, option_no, canonical_word, form_word))
        else:
            # 句子题可以独立于单词题存在：老师新建一个题号，填选项单词、整句和音频，
            # 不必先有对应的 3B 单词音频。
            canonical_word = form_word
            if not WORD_TEXT_RE.match(canonical_word):
                raise AdminAudioError(
                    "这是新的句子题：请填写选项单词（英文字母、空格、连字符或撇号，"
                    "最多 64 个字符），例如 live")
        target_dir = os.path.join(sentence_dir(), group_key)
    elif kind == "word":
        canonical_word = (word or "").strip()
        if not WORD_TEXT_RE.match(canonical_word):
            raise AdminAudioError("单词只能由英文字母、空格、连字符或撇号组成，最多 64 个字符")
        target_dir = os.path.join(vowel_dir(), group_key)
    else:
        raise AdminAudioError("未知的音频类型：%s" % kind)

    if parsed["word"].lower() != canonical_word.lower() and not force:
        raise AdminAudioError(
            "文件名里的单词「%s」和要保存的单词「%s」不一致，可能拼错了。"
            "确认无误可以点「仍然上传」，系统会按「%s」改名保存。"
            % (parsed["word"], canonical_word, canonical_word),
            status=409,
            suggestions=_with_expected(canonical_word, suggest_words(conn, parsed["word"])),
            needs_force=True)

    filename = "%d.%d-%s.%s.%s" % (item_no, option_no, canonical_word, voice, ext)
    rel = save_upload(file_storage, os.path.join(target_dir, filename))

    if kind == "word":
        conn.execute(
            "INSERT INTO vowel_items(group_id, item_no, option_no, word, audio_f, audio_m) "
            "VALUES(?,?,?,?,'','') ON CONFLICT(group_id, item_no, option_no) "
            "DO UPDATE SET word = excluded.word",
            (group["id"], item_no, option_no, canonical_word),
        )
        conn.execute(
            "UPDATE vowel_items SET audio_%s = ? WHERE group_id = ? AND item_no = ? AND option_no = ?"
            % voice,
            (rel, group["id"], item_no, option_no),
        )
        conn.execute(
            "UPDATE vowel_groups SET pair_count = "
            "(SELECT COUNT(DISTINCT item_no) FROM vowel_items WHERE group_id = ?) WHERE id = ?",
            (group["id"], group["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO sentence_items(group_id, item_no, option_no, word, sentence, audio_f, audio_m) "
            "VALUES(?,?,?,?,?,NULL,NULL) ON CONFLICT(group_id, item_no, option_no) "
            "DO UPDATE SET word = excluded.word, sentence = excluded.sentence",
            (group["id"], item_no, option_no, canonical_word, sentence),
        )
        conn.execute(
            "UPDATE sentence_items SET audio_%s = ? "
            "WHERE group_id = ? AND item_no = ? AND option_no = ?" % voice,
            (rel, group["id"], item_no, option_no),
        )
    conn.commit()
    return {
        "kind": kind, "group_key": group_key, "item_no": item_no,
        "option_no": option_no, "word": canonical_word, "voice": voice, "path": rel,
    }


def delete_item_audio(conn, group_key, kind, item_no, option_no, voice):
    group = require_group(conn, group_key)
    try:
        item_no = int(item_no)
        option_no = int(option_no)
    except (TypeError, ValueError):
        raise AdminAudioError("题号和选项必须是数字")
    if voice not in VOICES:
        raise AdminAudioError("性别只能是 f 或 m")
    if kind == "word":
        table, column = "vowel_items", "audio_" + voice
        row = conn.execute(
            "SELECT * FROM %s WHERE group_id = ? AND item_no = ? AND option_no = ?" % table,
            (group["id"], item_no, option_no)).fetchone()
        if not row:
            raise AdminAudioError("没有这一条单词音频", status=404)
        rel = row[column]
        if rel:
            move_to_trash(rel)
        conn.execute(
            "UPDATE vowel_items SET %s = '' WHERE group_id = ? AND item_no = ? AND option_no = ?"
            % column, (group["id"], item_no, option_no))
        conn.commit()
        return {"kind": kind, "item_no": item_no, "option_no": option_no, "voice": voice,
                "path": rel or ""}

    if kind != "sentence":
        raise AdminAudioError("未知的音频类型：%s" % kind)
    row = conn.execute(
        "SELECT * FROM sentence_items WHERE group_id = ? AND item_no = ? AND option_no = ?",
        (group["id"], item_no, option_no)).fetchone()
    if not row:
        raise AdminAudioError("没有这一条句子音频", status=404)
    column = "audio_" + voice
    rel = row[column]
    if rel:
        move_to_trash(rel)
    conn.execute(
        "UPDATE sentence_items SET %s = NULL WHERE group_id = ? AND item_no = ? AND option_no = ?"
        % column, (group["id"], item_no, option_no))
    after = conn.execute(
        "SELECT audio_f, audio_m FROM sentence_items WHERE group_id = ? AND item_no = ? AND option_no = ?",
        (group["id"], item_no, option_no)).fetchone()
    if after and not after["audio_f"] and not after["audio_m"]:
        # 句子没有音频就出不了题，文本也一起删掉，免得留下一行永远用不到的记录
        conn.execute(
            "DELETE FROM sentence_items WHERE group_id = ? AND item_no = ? AND option_no = ?",
            (group["id"], item_no, option_no))
    conn.commit()
    return {"kind": kind, "item_no": item_no, "option_no": option_no, "voice": voice,
            "path": rel or ""}


def add_word_audio(conn, word_id, file_storage, force=False):
    row = conn.execute("SELECT * FROM words WHERE id = ?", (int(word_id),)).fetchone()
    if not row:
        raise AdminAudioError("词库里没有这个单词", status=404)
    parsed = parse_word_audio(file_storage.filename)
    if not parsed:
        raise AdminAudioError(
            "文件名不符合规范。词库音频应命名为「单词.f.mp3」「单词.m.mp3」"
            "（男女声分轨）或「单词.mp3」（单轨），例如 abandon.f.mp3。")
    word = row["word"]
    if parsed["word"].lower() != word.lower() and not force:
        raise AdminAudioError(
            "文件名里的单词「%s」和词库里的「%s」不一致，可能拼错了。"
            "确认无误可以点「仍然上传」，系统会按「%s」改名保存。"
            % (parsed["word"], word, word),
            status=409,
            suggestions=_with_expected(word, suggest_words(conn, parsed["word"])),
            needs_force=True)
    voice = parsed["voice"]
    ext = parsed["ext"]
    slot = "audio_" + voice if voice else "audio_path"
    target_dir = word3000_dir() if voice else word_dir()
    # word3000 的文件名一律小写（China / china 在 Windows 上只能共用一个文件）；
    # word/ 里沿用词库里的原大小写，和教材 3A 的老文件保持一致。
    name = ("%s.%s.%s" % (word.lower(), voice, ext)) if voice else ("%s.%s" % (word, ext))
    old = row[slot]
    if old and old != static_rel(os.path.join(target_dir, name)):
        move_to_trash(old)
    rel = save_upload(file_storage, os.path.join(target_dir, name))
    conn.execute("UPDATE words SET %s = ? WHERE id = ?" % slot, (rel, row["id"]))
    conn.commit()
    return {"word_id": row["id"], "word": word, "voice": voice or "single", "path": rel}


def delete_word_audio(conn, word_id, slot):
    columns = {"single": "audio_path", "path": "audio_path", "f": "audio_f", "m": "audio_m"}
    column = columns.get((slot or "").lower())
    if not column:
        raise AdminAudioError("音频位置只能是 f、m 或 single")
    row = conn.execute("SELECT * FROM words WHERE id = ?", (int(word_id),)).fetchone()
    if not row:
        raise AdminAudioError("词库里没有这个单词", status=404)
    rel = row[column]
    if rel:
        move_to_trash(rel)
    conn.execute("UPDATE words SET %s = NULL WHERE id = ?" % column, (row["id"],))
    conn.commit()
    return {"word_id": row["id"], "word": row["word"], "slot": slot, "path": rel or ""}


def update_word_meaning(conn, word_id, meaning_cn):
    meaning = (meaning_cn or "").strip()
    if not meaning:
        raise AdminAudioError("释义不能为空；听读写和看读译都靠它判对错")
    if len(meaning) > 500:
        raise AdminAudioError("释义最多 500 个字符")
    row = conn.execute("SELECT id, word FROM words WHERE id = ?", (int(word_id),)).fetchone()
    if not row:
        raise AdminAudioError("词库里没有这个单词", status=404)
    conn.execute("UPDATE words SET meaning_cn = ? WHERE id = ?", (meaning, row["id"]))
    conn.commit()
    return {"word_id": row["id"], "word": row["word"], "meaning_cn": meaning}


def search_audio(conn, query, limit=20):
    """一级页面的检索面板：三个音频来源一起搜，结果是页面上的只读清单。"""
    q = (query or "").strip()
    if not q:
        return {"vowel": [], "sentence": [], "words": []}
    like = "%" + q + "%"
    vowel = conn.execute(
        "SELECT g.group_key, g.label, i.item_no, i.option_no, i.word, i.audio_f, i.audio_m "
        "FROM vowel_items i JOIN vowel_groups g ON g.id = i.group_id "
        "WHERE i.word LIKE ? ORDER BY g.group_key, i.item_no, i.option_no LIMIT ?",
        (like, limit)).fetchall()
    sentence = conn.execute(
        "SELECT g.group_key, g.label, s.item_no, s.option_no, s.word, s.sentence, "
        "s.audio_f, s.audio_m FROM sentence_items s JOIN vowel_groups g ON g.id = s.group_id "
        "WHERE s.word LIKE ? OR s.sentence LIKE ? "
        "ORDER BY g.group_key, s.item_no, s.option_no LIMIT ?",
        (like, like, limit)).fetchall()
    words = conn.execute(
        "SELECT id, word, phonetic, meaning_cn, audio_path, audio_f, audio_m FROM words "
        "WHERE word LIKE ? OR COALESCE(meaning_cn, '') LIKE ? "
        "ORDER BY word LIMIT ?",
        (like, like, limit)).fetchall()
    return {"vowel": vowel, "sentence": sentence, "words": words}
