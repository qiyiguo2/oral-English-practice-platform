# static/audio 音频资产

本目录在 Git 仓库中只保留一组课程演示子集，完整素材不随仓库分发：

- **近似音**：`pan-pen`、`sing-sin`、`big-beg` 三组；每组保留 20 个单词音频
  （`vowel/<组>/*.wav`）和 20 个整句音频（`sentence/<组>/*.mp3`）。
- **单词朗读**：100 个教材 3A 单词的男女声双轨
  （`word3000/<word>.f.mp3`、`word3000/<word>.m.mp3`），词表见
  [`scripts/demo_audio_words.txt`](../../scripts/demo_audio_words.txt)。

合计 320 个文件，约 16 MB。完整的 3A / 3B / 4A 与 Quiz3000 录音约 273 MB、
11,396 个文件，版权归北京大学出版社，仅用于本课程教学与学习演示；需要完整音频时，
请从课程素材包恢复，不要从公开仓库重新分发。

## 注意

- 根目录 `.gitignore` 对 `static/audio` 采用白名单：除上面列出的文件和本说明外，
  其余音频默认不进入版本库。新增演示音频时要同时更新白名单。
- 日常更新代码用 `git pull` 不会删除未跟踪的完整音频；**不要**在部署目录执行
  `git clean -fdx`，它会清掉这些未跟踪文件。
- `python scripts/init_db.py` 会以磁盘为准清理数据库中的近似音组和 Quiz3000 词条。
  如果 `static/audio` 被临时移走或只剩演示子集，先不要运行它；等完整音频恢复后再扫描。
- 完整音频不在 `scripts/backup.sh` 的备份范围内，备份与恢复见
  [`docs/deployment.md`](../../docs/deployment.md) 的 5.2 节。
