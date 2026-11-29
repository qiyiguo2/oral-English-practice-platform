# scripts/import_audio_package.py
"""把教材配套录音（E-Prime 版）里的 3B / 4A / 3A 音频复制进本项目，命名沿用平台约定。

用法（在项目根目录）：
    python scripts/import_audio_package.py --dry-run          # 只体检，不写文件
    python scripts/import_audio_package.py                    # 复制全部
    python scripts/import_audio_package.py --only vowel       # 只补近似音组
    python scripts/import_audio_package.py --only sentence    # 只补句子近似音
    python scripts/import_audio_package.py --source "D:\\录音包"  # 换源目录

3B（单词对立对）与 3A（单词朗读）直接从文件名取信息；4A（句子里的单词对立）文件名
只有「课.组.选项.对立对」，需要先跑语音转写生成 scripts/sentence_manifest.json。
复制完再执行 python scripts/init_db.py，由它把音频登记到 vowel_groups /
vowel_items / sentence_items / words.audio_path。脚本是幂等的：目标文件已存在且大小相同就跳过。
"""
import argparse
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from init_db import (  # noqa: E402  复用同一套文件名规则，避免两处各写一份
    AUDIO_NAME_RE,
    BASE_DIR,
    SENTENCE_AUDIO_DIR,
    SENTENCE_TEXTS as SENTENCE_TEXTS_JSON,
    VOWEL_AUDIO_DIR,
    VOWEL_GROUP_LABELS,
    WORD_AUDIO_DIR,
)

# 4A 句子要先把音频转成文字才能出题，转写清单由 stt 脚本生成后放在这里
DEFAULT_MANIFEST = os.path.join(BASE_DIR, "scripts", "sentence_manifest.json")

# 课号 → [(3B 子目录, 组名)]。教材只有第 10 课把近似音拆成 a / c 两个小组。
GROUP_SOURCES = {
    1: [("", "see-say")],
    2: [("", "sheep-ship")],
    3: [("", "big-beg")],
    4: [("", "pan-pen")],
    8: [("", "cub-curb")],
    9: [("", "fond-fund")],
    10: [("a", "boss-bus"), ("c", "burn-barn")],
    11: [("", "full-fall")],
    12: [("", "pull-pool")],
    13: [("", "pain-pen")],
    14: [("", "foal-fall")],
    15: [("", "kite-cat")],
    16: [("", "boil-bawl")],
    17: [("", "pound-pond")],
    19: [("", "woos-ooze")],
    20: [("", "row-low")],
    21: [("", "world-word")],
    22: [("", "no-low")],
    23: [("", "comb-cone")],
    24: [("", "sing-sin")],
    25: [("", "heat-eat")],
    27: [("", "feel-veal")],
    29: [("", "seal-zeal")],
    30: [("", "fin-thin")],
    31: [("", "teethe-tease")],
    32: [("", "shave-save")],
    35: [("", "pin-bin")],
    37: [("", "tin-din")],
    39: [("", "cap-gap")],
    41: [("", "cheer-jeer")],
}

# 第 10 课 c 组每题给了三个选项（burn / barn / born），而练习界面只有 1、2 两个编号，
# 这里先导前两项；/ɔːr/ 的第三项（born、hoard、store、four、cord）等界面支持三选项再补。
ONLY_OPTIONS = {("10", "c"): {1, 2}}

# 单个字母是字母名不是单词；theam / tode 是录音包里的拼写错误，都不进词库
WORD_MIN_LEN = 2
WORD_EXCLUDE = {"theam", "tode"}
WORD_NAME_OK = re.compile(r"^[A-Za-z][A-Za-z'\-]*$")


def lesson_dirs(source):
    """{课号: 课目录}，课目录名形如「第07课-newE-prime-Std」。"""
    dirs = {}
    for name in sorted(os.listdir(source)):
        path = os.path.join(source, name)
        if not os.path.isdir(path):
            continue
        match = re.search(r"(\d+)", name)
        if not match:
            continue
        dirs[int(match.group(1))] = path
    return dirs


def copy_file(src, dst, size_box, dry_run):
    size = os.path.getsize(src)
    size_box["bytes"] += size
    if os.path.isfile(dst) and os.path.getsize(dst) == size:
        size_box["skipped"] += 1
        return
    size_box["copied"] += 1
    if dry_run:
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def import_vowel(lessons, size_box, dry_run):
    """3B → static/audio/vowel/<组名>/<item>.<option>-<word>.<f|m>.<ext>"""
    groups = 0
    for lesson_no, entries in sorted(GROUP_SOURCES.items()):
        lesson = lessons.get(lesson_no)
        if not lesson:
            print(f"  源目录里找不到第 {lesson_no} 课，跳过")
            continue
        base = os.path.join(lesson, "3B")
        if not os.path.isdir(base):
            print(f"  第 {lesson_no} 课没有 3B 目录，跳过")
            continue
        for subdir, group_key in entries:
            src_dir = os.path.join(base, subdir) if subdir else base
            if not os.path.isdir(src_dir):
                print(f"  第 {lesson_no} 课缺少 3B/{subdir}，跳过 {group_key}")
                continue
            if group_key not in VOWEL_GROUP_LABELS:
                print(f"  组 {group_key} 没有音标对照说明，请在 VOWEL_GROUP_LABELS 里补")
                continue
            dst_dir = os.path.join(VOWEL_AUDIO_DIR, group_key)
            kept = 0
            for fname in sorted(os.listdir(src_dir)):
                match = AUDIO_NAME_RE.match(fname)
                if not match:
                    continue
                allowed = ONLY_OPTIONS.get((str(lesson_no), subdir))
                if allowed and int(match.group(2)) not in allowed:
                    continue
                copy_file(os.path.join(src_dir, fname), os.path.join(dst_dir, fname), size_box, dry_run)
                kept += 1
            print(f"  第 {lesson_no:>2} 课 3B{('/' + subdir) if subdir else '':<4} → {group_key:<13} {kept} 个音频")
            groups += 1
    return groups


def existing_sentence_texts():
    """读已有的 sentence_texts.json；不存在或坏了就当空，别让一次导入把它弄丢。"""
    try:
        with open(SENTENCE_TEXTS_JSON, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def import_sentences(size_box, dry_run, manifest_path):
    """4A 句子音频 → static/audio/sentence/<组名>/<对立对>.<选项>-<词>.<f|m>.mp3

    4A 的文件名只到「课.组.选项.对立对」，既不带单词也不标性别，所以这一步依赖语音
    转写产出的清单（默认 scripts/sentence_manifest.json）：清单里已经按基频把 q / s
    两个发音人分成女声 / 男声，并给出识别出来的整句。整句文本另外写到
    scripts/sentence_texts.json，由 init_db.py 登记进 sentence_items。

    清单可能只覆盖部分组（比如只补转写了某几课）：**只替换清单里出现的组**，
    其余组的整句文本原样保留 —— 以前整份重写，一次部分导入就把别的组的句子题清空了
    （issue #11）。
    """
    if not os.path.isfile(manifest_path):
        print("  找不到句子清单，先跑转写生成：", manifest_path)
        return 0

    with open(manifest_path, encoding="utf-8") as fh:
        entries = json.load(fh)["items"]

    fresh = {}
    kept = 0
    missing_src = []
    for entry in entries:
        group_key = entry["group_key"]
        item_no, option_no, word = entry["item_no"], entry["option_no"], entry["word"]
        for voice in ("f", "m"):
            src = entry.get("src_" + voice)
            if not src:
                continue
            if not os.path.isfile(src):
                missing_src.append(src)
                continue
            ext = os.path.splitext(src)[1].lower()
            dst = os.path.join(SENTENCE_AUDIO_DIR, group_key,
                               f"{item_no}.{option_no}-{word}.{voice}{ext}")
            copy_file(src, dst, size_box, dry_run)
            kept += 1
        fresh.setdefault(group_key, {})[f"{item_no}.{option_no}"] = entry["sentence"]

    merged = existing_sentence_texts()
    merged.update(fresh)        # 只动这次清单涉及的组，其余组保留

    if not dry_run:
        with open(SENTENCE_TEXTS_JSON, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False, indent=1, sort_keys=True)

    print(f"  句子音频 {kept} 个、本次更新整句文本 {sum(len(v) for v in fresh.values())} 条"
          f"（{len(fresh)} 组）；文件里共 {len(merged)} 组")
    if missing_src:
        print(f"  清单里有 {len(missing_src)} 个源文件不存在，已跳过，例如 {missing_src[0]}")
    return kept


def import_words(lessons, size_box, dry_run):
    """3A → static/audio/word/<word>.<ext>，只取女声（words.audio_path 只有一个字段）。"""
    taken = {}
    stats = {"words": 0, "reused": 0, "rejected": []}
    for lesson_no in sorted(lessons):
        src_dir = os.path.join(lessons[lesson_no], "3A")
        if not os.path.isdir(src_dir):
            continue
        for fname in sorted(os.listdir(src_dir)):
            match = AUDIO_NAME_RE.match(fname)
            if not match:
                continue
            word, voice = match.group(3), match.group(4).lower()
            if voice != "f":
                continue
            if len(word) < WORD_MIN_LEN or word in WORD_EXCLUDE or not WORD_NAME_OK.match(word):
                stats["rejected"].append((lesson_no, word))
                continue
            if word.lower() in taken:
                # 同一个词在多课出现（如 fall、ball），音频重复，保留第一次的那份
                stats["reused"] += 1
                continue
            dst = os.path.join(WORD_AUDIO_DIR, word + os.path.splitext(fname)[1].lower())
            copy_file(os.path.join(src_dir, fname), dst, size_box, dry_run)
            taken[word.lower()] = lesson_no
            stats["words"] += 1
    print(f"  单词音频 {stats['words']} 个（重复出现跳过 {stats['reused']} 个）")
    if stats["rejected"]:
        uniq = sorted({word for _, word in stats["rejected"]})
        print(f"  剔除非单词 {len(stats['rejected'])} 个文件：{' '.join(uniq)}")
    return len(taken)


def main():
    parser = argparse.ArgumentParser(description="导入教材配套录音的 3B / 3A 音频")
    # 源目录因机器而异，不再把作者本机的路径写进仓库；必须显式给 --source 或 AUDIO_PACKAGE_DIR
    parser.add_argument("--source", default=os.environ.get("AUDIO_PACKAGE_DIR"),
                        help="录音包目录；不写则读环境变量 AUDIO_PACKAGE_DIR")
    parser.add_argument("--only", choices=("all", "vowel", "word", "sentence"), default="all")
    parser.add_argument("--manifest", default=os.environ.get("SENTENCE_MANIFEST", DEFAULT_MANIFEST),
                        help="4A 句子的转写清单（含性别切分与整句文本）")
    parser.add_argument("--dry-run", action="store_true", help="只统计要复制多少文件，不写盘")
    args = parser.parse_args()

    if not args.source:
        parser.error("请用 --source 指定录音包目录，或设置环境变量 AUDIO_PACKAGE_DIR")
    if not os.path.isdir(args.source):
        print("找不到录音包目录：", args.source)
        return 1

    lessons = lesson_dirs(args.source)
    print(f"录音包 {len(lessons)} 课 → 项目 {BASE_DIR}")

    size_box = {"bytes": 0, "copied": 0, "skipped": 0}
    if args.only in ("all", "vowel"):
        print("[3B 近似音组]")
        import_vowel(lessons, size_box, args.dry_run)
    if args.only in ("all", "sentence"):
        print("[4A 句子近似音]")
        import_sentences(size_box, args.dry_run, args.manifest)
    if args.only in ("all", "word"):
        print("[3A 单词音频]")
        import_words(lessons, size_box, args.dry_run)

    print(
        "{tag}合计 {n} 个文件、约 {mb:.1f} MB{note}".format(
            tag="计划" if args.dry_run else "完成",
            n=size_box["copied"] + size_box["skipped"],
            mb=size_box["bytes"] / 1024 / 1024,
            note="（新复制 %d，跳过已存在 %d）" % (size_box["copied"], size_box["skipped"]),
        )
    )
    if args.dry_run:
        print("这是 --dry-run 预览，去掉该参数即真正复制。")
    else:
        print("接着执行 python scripts/init_db.py 登记到数据库。")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
