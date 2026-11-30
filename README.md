# 英语词汇发音练习平台

> ⚠️ **版权声明**
> 本项目源代码与文档采用 [MIT License](LICENSE)。`static/audio/` 下的教材配套音频
> 版权归**北京大学出版社**所有，**不在 MIT 许可范围内**；这些音频仅限本课程教学与
> 学习使用，不得用于任何商业用途。GitHub 仓库只附带少量演示音频（3 组近似音 +
> 100 个单词），完整教材音频（约 273 MB / 11,396 个文件）不随仓库分发。详见
> [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

按 `docs/design.md` 实现的 MVP：近似音区分、看读译、听读写三个练习模块，
Flask + SQLite 后端，前端原生 HTML/CSS/JS + Bootstrap 5（CDN），录音用 MediaRecorder API。

## 环境

- Python 3.11+（开发环境为 3.14）
- 浏览器：Chrome / Edge 最新版，手机上是 Chrome Android 与 iOS Safari。
  录音用到 `getUserMedia`，必须通过 `localhost` 或 HTTPS 访问，
  用局域网 IP 走 HTTP 时浏览器会禁用麦克风。
- 推荐佩戴有线耳机：蓝牙耳机 100~300 毫秒的延迟会直接影响近似音辨听，
  听读写的「边播边录」还会把外放的读音一起录进去。

## 快速开始

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # Linux / macOS

pip install -r requirements.txt

python scripts/init_db.py         # 建表 + 306 个手写种子词 + 扫描 static/audio 演示音频
python app.py                     # 打开 http://127.0.0.1:5000
```

## 仓库里的音频范围

完整的教材配套录音（3A / 3B / 4A 与 Quiz3000，约 273 MB、11,396 个文件）**不随 Git
仓库分发**，版权归北京大学出版社，仅用于本课程教学与学习演示。GitHub 仓库只保留：

- `pan-pen`、`sing-sin`、`big-beg` 三组近似音，每组 20 个单词音频 + 20 个整句音频；
- 100 个教材 3A 单词的男女声双轨朗读，词表见 `scripts/demo_audio_words.txt`。

合计 320 个文件、约 16 MB；根目录 `.gitignore` 用白名单控制，其余音频默认不入库。
需要完整音频时，请从课程素材包恢复到 `static/audio/`，再运行 `scripts/init_db.py`。
`init_db.py` 以磁盘为准清理题目：如果 `static/audio` 被临时移走或只剩演示子集，
不要把它指向有完整数据的库。Qoder Sites 公网静态版使用单独部署工作区里的压缩音频，
不受这里影响。

`init_db.py` 会重复执行（`CREATE TABLE IF NOT EXISTS`）。扫描以磁盘和词表为准：某道近似音题目、
某个句子题、某个 Quiz3000 词对应的音频文件删掉之后，再跑一遍会把库里那行也清掉；
`words` 上残留的失效音频路径会被置空。想清空重来用
`python scripts/init_db.py --reset`，这会删除所有账号、练习记录和邀请码：
要输入 `RESET` 确认（非交互环境加 `--yes`），删之前会把库备份成 `data/app.db.bak-<时间>`，
录音目录整体改名为 `data/recordings.bak-<时间>`。

> **音频清理后注意**：不要在 `static/audio` 被移走或只剩演示子集时运行 `init_db.py`；
> 它会按磁盘现状清理近似音组和 Quiz3000 词条。等完整音频恢复后再扫描。

**本地第一次注册会被邀请码挡住**（`REGISTER_MODE` 默认 `invite`，见「注册保护」一节）。
开发机上要么先发个码，要么显式关掉闸门：

```bash
python scripts/manage_invite.py add            # 造一个码，注册页照着填
set REGISTER_MODE=open && python app.py        # Windows；本地开发直接敞开
```

## 两种运行模式

一个环境变量切换，`APP_MODE=server`（默认）或 `APP_MODE=local`，改完要重启进程：

| | `server` | `local` |
|---|---|---|
| 要不要登录 | 要，注册还要邀请码 | 不要，也没有注册口 |
| 成绩与朗读录音存哪儿 | 服务器的 `data/app.db` 与 `data/recordings/` | **这台设备浏览器**的 IndexedDB，服务器一个字节都不写 |
| 默认题量、限时等设置 | 存在账号里（`users` 表） | 存在本机 localStorage（`ep_settings`） |
| 换设备 / 换浏览器 | 登录后记录照样在 | 记录不会跟过去，得自己导出备份再导入 |
| 老师看全班进度 | 能 | 看不到 |
| 导航右上角 | 用户名 / 账号 | 「本地模式 · 只存这台设备」徽标 + 我的数据 |

两种模式**都仍然需要数据库**：词库和近似音题库（`words` / `vowel_items` / `sentence_items`）
是出题的数据源，`local` 只是不往里写，所以 `scripts/init_db.py` 这一步在哪种模式下都不能省。

`local` 模式是给这两种场景准备的：机房里公用一台机器、不想给每个人建账号；
或者服务器入站还没放行（见「移动端」与 `docs/deployment.md`），先用一台能跑的机器把课开了。

值写错不会悄悄变成 `local`：`LOCAL`、`LocalMode` 这类拼写会退回 `server`（要登录）并往 stderr
打一行中文警告 —— 宁可让老师发现「怎么还要登录」，也不要班级账号体系被一个拼写错误关掉。

数据落到哪儿由 `scripts/practice-store.js` 这一个门面决定，三个练习脚本里没有任何一处判断模式；
`local` 模式的全部本地存储逻辑在 `scripts/local-store.js`。细节与备份责任见
[`docs/deployment.md`](docs/deployment.md) 第 8 节。

## 生产部署

要把这个平台部署到服务器供一个班（约 240 人）同时使用，请看 [`docs/deployment.md`](docs/deployment.md)。
那里覆盖 gunicorn 配置、systemd 单元、nginx 反向代理、证书配置、内存与并发调优、维护操作与故障排查。

`deploy/` 目录下有所有生产配置的模板（`*.example`），复制后替换占位符即可。

## 目录结构

```
app.py                路由与 API
config.py             题量/限时默认值、音频目录等
db.py                 SQLite 连接
services/auth.py      注册、登录、改密码、设置
services/registration.py
                      注册闸门：邀请码的校验 / 占用 / 吊销，码存在数据库里不在配置里
services/classes.py   班级与成员：建班发码、学生加入、名单成绩、删班（issue #17）
services/homework.py  作业布置与完成：固定参数、多班发放、尝试次数、统计口径、Excel 数据（issue #16）
services/xlsx.py      最小化的 XLSX 生成器（标准库 zipfile + OOXML，不加第三方依赖）
services/practice.py  抽题（近似音对立对随机、乱序选项、单词每题随机抽男声/女声）
services/recordings.py
                      录音文件名规则与按账号的磁盘用量统计（上传配额、清理脚本共用一份）
services/audio_admin.py
                      管理员音频管理：新建/删除近似音组、上传/删除单词与句子音频、
                      词库释义与音频、拼写纠错、删除时移入回收站
scripts/init_db.py    建库、种子数据、扫描 static/audio 下的近似音 / 句子 / 单词音频
scripts/manage_invite.py
                      发码 / 码表 / 吊销 / 恢复 / 查「谁用哪个码注册」，第一次跑顺手补上那两张表
scripts/cleanup_recordings.py
                      清理孤儿录音（已上传但成绩没提交的），默认只报告，加 --delete 才删
scripts/manage_admin.py
                      授予 / 收回管理员（老师）权限，列出现有管理员；第一次跑顺手补 is_admin 列
scripts/admin.js      管理员页面的上传、删除、试听与「仍然上传」确认
scripts/admin-homework.js
                      布置作业表单：按练习类型切参数区、无上限开关、确认计算方法的对话框
scripts/classes.js    班级页的复制邀请码（Clipboard API + execCommand 兜底）
scripts/import_audio_package.py
                      把教材配套录音（3B 单词对立对 / 4A 句子对立词 / 3A 单词朗读）
                      复制进 static/audio，命名沿用平台约定，幂等可重跑
scripts/build_quiz3000_words.py
                      读 Quiz3000 课堂背诵录音包 + ECDICT 词典，生成 scripts/quiz3000_words.json
scripts/quiz3000_words.json
                      背单词包的词形、音标与中文释义（4977 个词形，一个词条一行，进版本库）
scripts/import_quiz3000.py
                      按上面的词表把男女声朗读复制进 static/audio/word3000，幂等可重跑
scripts/sentence_texts.json
                      4A 整句文本（由语音转写脚本生成后人工校验，进版本库）
scripts/*.js          前端脚本（由 /js/<name> 路由提供，只放行 .js）
scripts/common.js     两种模式共用的基础件：请求、播放、倒计时、Recorder 录音
scripts/practice-store.js
                      运行模式的唯一分叉点：成绩/录音交给服务器还是本机，练习脚本不判断模式；
                      本地模式的设置读写（localStorage）也在这里
scripts/local-store.js
                      本地模式的 IndexedDB 存储层（仅 local 模式加载）：会话、逐题、录音、
                      配额、导出导入
scripts/local-result.js
                      本地模式的结果页：从 IndexedDB 取这一场逐题画出来
scripts/local-data.js
                      「我的数据」页：本机统计、申请持久化存储、导出 / 导入 / 删除
scripts/serve_https.py
                      生成带本机 IP SAN 的自签证书，并用 HTTPS 起 Flask——
                      手机要用浏览器录音就得走 https 或 localhost，见「移动端」一节
templates/            Jinja2 模板
templates/result_local.html
                      本地模式的结果页空壳：内容由 local-result.js 现取现画，后端不查库
templates/local_data.html
                      本地模式的「我的数据」页，同样只是个壳
templates/admin/      管理员页面：控制台、近似音组、词库、班级、作业布置与统计
templates/classes/    班级页面：老师建班/名单/学生主页，学生加入/我的班级
templates/homework/   学生作业页：未完成 / 已完成但可继续尝试 / 已完成且不可继续尝试
templates/mode_notice.html
                      本地模式下有人访问 /login /register 时给的解释页
static/css/style.css  自定义样式
static/audio/README.md
                      仓库音频范围、白名单与恢复说明
static/audio/vowel/   近似音单词音频，命名 n.m-word.f.wav / n.m-word.m.wav
                      （仓库只有 pan-pen / sing-sin / big-beg 三组）
static/audio/sentence/
                      近似音整句音频，命名 n.m-word.f.mp3 / n.m-word.m.mp3
                      （与上面三组对应）
static/audio/word/    教材 3A 单轨音频（完整素材才有；仓库演示集不含）
static/audio/word3000/
                      男女声朗读，命名 word.f.mp3 / word.m.mp3，
                      登记到 words.audio_f / audio_m
                      （仓库只带 100 个演示词，完整词表 4,977 个）
data/app.db           SQLite 数据库
data/recordings/      用户朗读录音（已 gitignore，不进版本库）
data/audio-trash/     管理员删除音频后的回收站，按删除时间分目录（已 gitignore）
```

## 三个模块的流程

| 模块 | 第一轮 | 第二轮 |
|---|---|---|
| 近似音区分 `/practice/vowel` | 屏幕标出 1 / 2 两个词，随机播放其中一个（单词练习播 3B 的单词，句子练习播 4A 的整句，选项都只给变化的那两个词） | 限时内点选项卡作答（电脑上也可以按键盘 `1` / `2`），默认 1 秒，音频播完才开始计时，判完立刻下一题 |
| 看读译 `/practice/read-translate` | 单词展示一轮时长并录音（默认 1.5 秒） | 单词展示二轮时长，键入中文译文（任写一项即可，默认 5 秒） |
| 听读写 `/practice/listen-spell` | 默认「边播边录」：单词音频和录音同一时刻开始，跟着标准音念；音频放完后再走满一轮时长，每词录「音频本身 + 一轮时长」（默认那 1.5 秒就是音频之后的尾巴）。关掉开关则回到先听后录 | 再播一次音频，二轮时长内键入拼写（默认 5 秒） |

看读译 / 听读写的单词音频每题随机播男声或女声（`words.audio_f` / `audio_m` 二选一），
用户不能也不该去选发音人：练的是听出这个词，不是听惯某个人的音色。抽到的性别随题目
一起返回并在结果页标出来，方便回看时对上「刚才听到的是哪一轨」。

看读译 / 听读写页的「练习设置」里有三个时长输入框——第一轮、第二轮、题目之间的停顿——
可以在开始前自己改，边界写在 `config.py` 的 `ROUND1_SECONDS` / `ROUND2_SECONDS` /
`ROUND_GAP_SECONDS`（依次 0.3~20、1~60、0~3 秒，默认 1.5 / 5 / 0.2）。
点「开始练习」时读一次并夹到边界内，中途改框不影响正在跑的这轮；三段毫秒数会存进会话
params，结果页标成「第一轮（秒） = 3」这样的中文徽章。

这三个时长连同题量、听读写的「边播边录」开关都能在 **`/settings` 练习设置**里存进账号
（`users.round1_seconds` / `round2_seconds` / `round_gap_seconds` / `overlap_record`），
下次打开练习页就是自己习惯的那套；练习页上的框仍然可以临时改，不改就直接按保存的默认值跑。
近似音那一栏存的是 `default_count` / `time_limit`，四个练习共用的题量也是同一个字段。

听读写还多一个「第一轮边播边录」开关（`tworounds.js` 里的 `overlap`，默认开着）。开着时
点「开始练习」就先 `Recorder.prime()` 申请一次麦克风，之后每题复用同一条音轨——
`getUserMedia` 每次要 0.1~0.5 秒，逐词重新申请会把标准音的开头吃掉，手机上还要逐题弹权限。
每词的录音长度取「音频本身 + `round1_ms`」：音频还在放就一直录，放完之后再走满设置的那几秒，
所以 0.9 秒的单词既不会把跟读切成半个音节，学生也有一段完整的时间自己念一遍；
「第一轮」里填的秒数就是这段尾巴的长度（0.3~20 秒），音频那一段另算。
代价是「我的朗读」里会混进标准音，戴耳机就干净了；开关状态一并存进 params，结果页显示
「第一轮录音方式 = 边播边录 / 先听后录」，回看时能对上当时是按哪种方式录的。

结束后统一提交到 `/api/practice/finish`，跳转 `/result/<会话 id>` 逐题回看。issue #14 之后回看页
可以对比听：

- 近似音每题两个选项都能单独试听（当时实际播的那条用实心绿按钮标出），「依次对比两项」把
  1 号、2 号连着播一遍，最下面还有「再听一遍」；
- 看读译 / 听读写的每题有「我的朗读」和「标准发音」，「连续对比」先放你的录音、紧接着放标准音，
  戴同一副耳机就能直接听出差别；
- 每题会标出当时随机抽到的是男声还是女声，方便对上「刚才听到的是哪一轨」。
- `local` 模式的结果页（`scripts/local-result.js`）提供同一套对比按钮，录音从 IndexedDB 里取。

## 注册保护（邀请码）

这个站早晚会挂在能被扫到的地址上，所以注册默认要一个由老师发出去的口令：

| `REGISTER_MODE` | 行为 |
| --- | --- |
| `open` | 谁都能注册。只适合开发机。 |
| `invite`（默认） | 必须填对邀请码。库里一个码都没有时，注册页直接显示「老师还没有发放邀请码，注册暂未开放」，不放行。 |
| `closed` | 整个注册口关掉，连码都不收。第一周开课之后用它。 |

注册页和「这个码还能不能用」是同一个口径（`services/registration.state()`）：没有可用的码、
一次性码被用完了、或者闸门关着，页面直接收起表单，不让学生填完一整张表才被拒；
填码时还会调 `/api/invite/check` 即时提示一次（只是提示，提交时服务端仍按当时库里的状态再判）。

码存在数据库里（`invite_codes` 一张表，`invite_uses` 记「谁用哪个码注册」），不写在配置里，
所以**发码、换码、吊销都不用重启服务**；只有 `REGISTER_MODE` 这个开关是 `config.py` 在
import 时读一次的，改完要重启。

```bash
python scripts/manage_invite.py add                    # 随机生成一个不限次数的码
python scripts/manage_invite.py add pku2026 --note 群里发
python scripts/manage_invite.py add --max-uses 1       # 一码一号，发给某一个人
python scripts/manage_invite.py list                   # 现有的码、各用掉了几个
python scripts/manage_invite.py users pku2026          # 这个码注册过谁
python scripts/manage_invite.py revoke pku2026         # 码泄露了：立刻失效，记录留着
python scripts/manage_invite.py restore pku2026        # 吊销错了：恢复启用，次数不变
python scripts/manage_invite.py purge pku2026          # 确认不用追溯了再硬删（要输入 PURGE）
```

闸门只卡**新注册**：已经存在的账号登录、改密码、练习、上传录音全部照旧。

三个不显然的决定，改代码前先看 `services/registration.py` 开头那段：

- **校验排在密码哈希之前**。一次 scrypt 在部署那台 1 核机上是 72ms / +18MB，
  先哈希再拒等于送外面一个「他零成本、我们烧 CPU」的放大口子。
- **默认是关（fail-closed）**。忘了配码的后果是「没人注册得上」，而不是
  「注册口对公网敞开」；`REGISTER_MODE` 写了非法值同样退回 `invite`。
- **随机码只用 `abcdefghjkmnpqrstuvwxyz23456789`**，默认 12 位（31 个字符取 12 位，约 59 bit）。去掉
  0/O、1/I/l 是因为手机上手输几乎必错；服务端比较前统一转小写，iOS 的首字母自动大写
  不会把人坑在门外。

应用侧故意没做「同一个 IP 试错几次就锁住」：gunicorn 是 2 个进程，计数各记各的，
实际上限是配额的 2 倍，形同虚设；反代后面拿不到真实 IP（没装 ProxyFix）；而按目标计数的
锁闸本身就是自我拒绝服务——机器人自己撞满配额，全班就注册不上了。挡口令爆破靠的是码的熵。
真要对公网，限速加在 nginx 那一层（`limit_req_zone` + `location = /register`）。

## 学生第一次使用（`server` 模式）

1. **注册**：用老师发的邀请码在 `/register` 注册。注册页会先校验码，没有可用码时表单直接收起，
   显示「老师还没有发放邀请码，注册暂未开放」；一次性码用掉就失效。
2. **进班**：登录后如果老师用班级教学，首页和导航会出现「加入班级」。页面会先确认
   「你即将加入「<班级名>」，请确认，如有误，请联系老师」，再填全名、学号、座位号
   （`A`~`G` 行 + `1`~`4` 列，如 `D4`，小写也接受）和院系。一个账号只能进一个班；
   之后入口变成「我的班级」，能看到自己的平均正确率、作业总分和最近练习。
3. **练习与作业**：首页或「练习」页选三种练习之一；老师布置了作业时，首页会出现
   「你有作业待完成」，导航出现「作业」，未完成 / 已完成可继续 / 已完成不可继续三类分开。
   作业页上的参数由老师锁定，改输入框不会生效。
4. **回看与对比**：练完在结果页逐题回看，近似音可以两个选项对比听，朗读题可以把
   「我的朗读」和「标准发音」连续对比（见上一节）。
5. **账号与帮助**：`/settings` 保存自己的默认题量、三段时长和边播边录开关；`/account`
   可以改用户名、改密码（改完密码后其他设备上的登录立即失效，需要重新登录）和退出登录；
   `/help` 是使用说明，第一次用先看「录音权限」那一节。

## 老师开课流程（从建班到导出成绩）

1. **准备管理员账号**：先注册一个教师账号，再 `python scripts/manage_admin.py grant <用户名>`
   （部署机上是 `ep scripts/manage_admin.py grant <用户名>`）。授权后导航栏出现「管理」；
   如果还没有注册通道，也可以直接建号，见 `docs/deployment.md` 5.6。
2. **建班发码**：进 `/admin/classes` → 新建班级，填名称（如「2026秋美国英语语音与听说词汇2班」）、
   最大人数（默认 28）和课程起止日期。保存后页面显示邀请码，点复制发到班级群；
   码的可用次数等于班级人数。
3. **学生进班**：学生用这个码注册，登录后按提示补全姓名、学号、座位号、院系。班级页顶部的
   「已用 X / Y」能看出多少人用了码；名单里只列出已经提交加入信息的学生。
4. **日常看进度**：`/admin/classes/<id>` 按座位列出练习次数、平均正确率、作业总分和录音数，
   点学生进个人主页，看最近 30 场练习与累计作答题数。
5. **布置作业**：`/admin/homework/new` 选练习类型、固定参数（题量、时长、近似音组 / 题型 / 限时等）、
   起止日期、最少 / 最多尝试次数（最多可设为无上限），勾选一个或多个班。参数锁定在服务端，
   学生改前端也绕不过去。
6. **收作业与看统计**：`/admin/homework/<id>` 看总完成 / 期望、每个班的完成数、平均分、达标人数
   和未完成名单，点学生看每次尝试与逐题结果。
7. **定口径并导出**：在统计页选「所有尝试平均 / 最高 n 次平均」和达标分数，点确认
   （确认后口径锁定，并开始计入班级页的「作业总分」）；「导出成绩为 Excel」一个班一个 sheet。
8. **音频维护**：`/admin` 与 `/admin/words` 新建近似音组、上传/试听/删除单词与句子音频、
   改词库释义，规则见下一节。`static/audio` 和 `data/audio-trash` 不在每日备份里，
   素材请按 `docs/deployment.md` 5.2 另外留一份。

## 管理员（老师）账户与音频管理

站里没有单独的「老师」角色，只有 `users.is_admin` 一个布尔标记。有标记的账号，导航栏会多出
黄色的「管理」入口（`/admin`）；学生账号直接访问管理页会得到 403，管理 API 返回 JSON 403。
`local` 模式没有管理员概念，管理入口一律拒绝。

建好账号后授予管理员：

```bash
python scripts/manage_admin.py grant teacher      # 用户名
python scripts/manage_admin.py list               # 现在谁是管理员
python scripts/manage_admin.py revoke teacher     # 收回；不允许把最后一个管理员撤掉
```

线上用 `ep scripts/manage_admin.py ...`（以服务账号读写库，见 `docs/deployment.md` 5.6）。
这个脚本第一次跑会自动给老库补 `is_admin` 列，`init_db.py` 也会补，所以升级顺序不受影响；
改的是数据库里的标记，不用重启服务。

管理页按 issue #15 的验收点做：

- **首页**（`/admin`）：检索框同时搜近似音单词、近似音整句和词库；新建近似音组；删除整组；
  词库统计与入口；顶部有「建议在电脑上使用」提示。班级管理（见下一节）与作业布置
  （见「作业布置」一节）都已接上。
- **近似音组页**（`/admin/vowel/<group_key>`）：单词音频按「题号 × 选项」列出男女声，可试听、
  上传、删除；句子音频单独一张表，上传时同时填整句文本。组分两种目录：
  `static/audio/vowel/<group_key>/` 与 `static/audio/sentence/<group_key>/`。
- **词库页**（`/admin/words`）：词典式列表，可搜索单词/释义，直接改中文释义，按女声 / 男声 /
  单轨三个槽位上传、试听、删除。词库音频写到 `static/audio/word3000/`（新词表）或
  `static/audio/word/`（老 3A 单轨）。

上传的文件名必须符合平台约定：近似音单词/句子是 `题号.选项-单词.性别.wav|mp3`
（如 `1.1-live.f.wav`）；词库是 `单词.f.mp3` / `单词.m.mp3`，单轨是 `单词.mp3`。
文件名里的单词如果和这一行/这道题对不上，服务端会用 `difflib` 在词库里找最接近的词，
返回 409 和候选；确认是拼写错误时页面会问「仍然上传」，强制上传后**按正确词形改名保存**，
错的拼写不会留在磁盘上。题号、选项对不上同理，需要确认后才覆盖。

删除音频**不真删**：文件移到 `data/audio-trash/<删除时间>/static/audio/...`，数据库里清空
对应槽位；要恢复就手工把文件挪回原路径，再重新上传/扫描。`backup.sh` 只备份数据库和
录音，**不备份 `static/audio` 与 `data/audio-trash`**，音频是老师这边唯一的素材，务必另外
留一份（见 `docs/deployment.md` 5.2）。

## 班级管理（issue #17）

老师在 `/admin/classes` 建班：填班级名称（如「2026秋美国英语语音与听说词汇2班」）、
最大人数（默认 28）和课程起止日期。建班与生成班级邀请码在同一个事务里完成，邀请码的
可用次数等于班级人数；`manage_invite.py list` 里这个码的备注会显示「班级：<名称>」。
班级页按座位号列出学生、练习次数、平均正确率、作业总分和录音数，点学生进个人主页，
看最近 30 场练习与累计作答题数。

学生侧：注册时填的就是班级邀请码，登录后首页顶端出现「加入班级」。页面会提示
「你即将加入「<班级名>」，请确认，如有误，请联系老师」，再填全名、学号、座位号
（A~G 行 + 1~4 列，如 `D4`，小写提交也接受）和院系。加入成功后导航与首页的入口
变成「我的班级」，里面能看到班级信息、自己的平均正确率、作业总分和最近练习。
一个账号只能加入一个班；学号和座位号在班内唯一；满员后拒绝加入。这些判断都在
`services/classes.py`，人数上限用带条件的 `INSERT` 兜住并发。

成绩口径：平均正确率 = 所有已交卷练习的总正确数 / 总题数，不是各场正确率的简单平均；
作业总分 = 已确认作业的个人成绩之和（按老师确认的方法：全部尝试平均或最高 n 次平均）。
`practice_sessions.homework_id` 由作业功能写入，班级页自动按作业汇总，不需要改班级页。

删班只删班级和成员关系，同时把邀请码软吊销；学生账号、练习记录和录音都不动。
老库升级要跑一次 `python scripts/init_db.py` 建出 `classes` / `class_members`
（幂等，不会清数据）；没跑之前管理页会显示「数据库还没升级」的提示。

## 作业布置（issue #16）

老师在 `/admin/homework/new` 布置作业：作业名称、起止日期（含首尾两天）、练习类型
（听读写 / 看读译 / 近似音区分）、这道练习的固定参数（题量、两轮时长、题间停顿、
边播边录开关、近似音组 / 题型 / 每题限时）、最少与最多尝试次数（最多可设为无上限），
并勾选一个或多个班级。作业定义在 `homework` 表，「发给哪些班」在 `homework_classes`
表；学生每次开始练习仍写一条 `practice_sessions`，只是多一个 `homework_id`，
所以「尝试次数」「成绩」「错题与录音」全部沿用原来的练习链路，不另建 attempts 表。

学生侧：首页顶端出现「你有作业待完成」卡片，导航出现「作业」。`/homework` 按
未完成 → 已完成但可继续尝试 → 已完成且不可继续尝试分组，组内按截止日期从早到晚。
点「开始第 n 次尝试」时，后端先建好（或接着用）一场会话，再跳到对应练习页并带上
`session_id`；练习页把题量、时长、近似音组等输入框全部 `disabled`。真正的锁定在
服务端：`/api/words` 与 `/api/vowel/questions` 发现会话带 `homework_id` 时，
只认作业里存的参数，前端改输入框或直接 curl 都改不了。达到最少次数即标记完成，
达到最多次数或过了截止日期后不能再开始；未交卷的会话不计尝试次数，刷新或中途退出
不会烧掉机会（已经出过题的场次会在再次进入时删掉重开，题号与已锁定的作答不会混在一起）。

老师统计页 `/admin/homework/<id>`：总完成 / 期望、已完成学生的平均分、达标人数；
每个班的完成数、平均分、达标人数与「查看详细数据」（按座位或成绩排序的名单）；
未完成学生名单；每名学生可以点进去看全部尝试、每次成绩与逐题结果。
成绩计算方法有两种：所有尝试的平均分，或分数最高的 n 次尝试的平均分（n 由老师填）；
只有达到最少尝试次数的学生参与平均分。老师选定方法、n 与达标分数后点「确认」，
页面会弹「本次作业将会以目前的计算方法参与总成绩计算，是否确认？」，确认后这套口径
写进 `homework` 表并锁定，之后预览参数不再生效。班级页的「作业总分」= 每次作业的
个人平均分之和，与这里确认的口径一致。

「导出成绩为 Excel」由 `services/xlsx.py` 用标准库直接拼 OOXML，一个班一个 sheet：
表头是作业名称、日期与班级，列为座位号、姓名、每次尝试成绩、按当前方法算出的平均分
（最后一行是全班平均）、是否达标 1/0（最后一行是全班达标人数）。没有装 openpyxl。

老库升级同样只跑一次 `python scripts/init_db.py`：建 `homework` / `homework_classes`，
并给 `practice_sessions` 补 `homework_id` 列（幂等）。没有升级时，老师与学生页面会显示
「数据库还没升级」的提示，不会 500。

## 移动端

- 近似音的两张选项卡本身就是 `<button>`，点一下就算作答，不用再找键盘；判完立即
  `disabled`，连点不会把下一题的选择带跑。`static/css/style.css` 末尾的
  `@media (pointer: coarse)` 把可点的元素抬到 44px，并加上 `touch-action: manipulation`
  去掉双击缩放带来的约 300ms 点击延迟；`@media (hover: hover)` 让卡片浮起效果只在真
  鼠标上出现，触屏点完不会粘住一个 `:hover`。
- 打字环节：输入框固定 16 号字（低于这个值 iOS 会把整页放大）、`autocapitalize=off` +
  `autocorrect=off` + `spellcheck=false`（免得手机把 `abandon` 改成 `Abandon` 或自作主张
  换词）、`enterkeyhint=done`（键盘上那个键就是「提交」）。软键盘弹出时 `tworounds.js`
  的 `revealAnswer()` 按 `visualViewport` 把输入框滚回视野中间，一题判完主动 `blur()`
  把键盘收掉，别压着下一题。
- 音频：`Common.playUrl` 整页复用同一个 `<audio>`，并在点「开始练习」的那个手势里先
  `unlockAudio()` 放一段 1 毫秒静音——iOS Safari 只放行「用户手势里真的播过一次」的那个
  元素，逐题 `new Audio()` 的话从第二题起就被当成自动播放拒掉，手机上等于全程静音。
- 录音：`Recorder` 的麦克风流与 WAV 兜底用的 `AudioContext` 都是整场练习共用的，
  练习结束（或启动失败）时 `releaseStream()` 关掉，浏览器那个录音红点不会一直亮着。

### 手机上想录音，必须用 https:// 或 localhost 打开

浏览器只在「安全上下文」里开放 `getUserMedia`：协议是 `https://`，或者地址是环回
（`http://localhost`、`http://127.0.0.1`）。用手机访问 `http://192.168.x.x:5000` 这类
局域网地址时 `navigator.mediaDevices` 直接就是 `undefined`——症状正好是「页面都正常，
只有录不了音」，跟移动端适配没关系。三条路子：

```bash
# 1）自签 HTTPS，安卓和 iOS 都能用（自动把本机所有网卡 IP 写进证书 SAN）
venv\Scripts\python.exe scripts\serve_https.py            # 手机访问它打印出来的 https://IP:5000
venv\Scripts\python.exe scripts\serve_https.py --regen    # 换了 WiFi、IP 变了就重签
venv\Scripts\python.exe scripts\serve_https.py --no-run   # 只准备证书，先不启动

# 2）安卓 + USB，连证书都不用：手机那边变成环回地址，浏览器认它是安全上下文
adb reverse tcp:5000 tcp:5000      # 然后在手机 Chrome 里打开 http://localhost:5000

# 3）要给一个班的人用：挂到真有证书的域名下（nginx + Let's Encrypt，或校内服务器）
```

自签证书第一次访问会警告「证书不受信任」，iOS 点「显示详细信息 → 访问此网站」、
安卓 Chrome 点「高级 → 继续前往」就行：安全上下文只看协议是不是 https，不看证书是谁签的，
所以点过警告之后麦克风权限照常弹。签发时三个坑写在 `scripts/serve_https.py` 里：
有效期默认 800 天（iOS 直接拒收超过 825 天的证书）、SAN 里必须列 IP（浏览器早就不看 CN 了）、
中文计算机名不塞进 DNS 项（不合规，严格的解析器可能整张证书都拒）。
还要记得用系统 Safari 或 Chrome 打开，微信 / 钉钉的内置浏览器不放麦克风权限；
Windows 第一次会问是否允许 Python 访问网络，勾「专用网络」，不然手机连不上。

## 音频来源优先级

看读译 / 听读写的标准发音按这个顺序取，第一条有就用：

1. 服务器真人朗读（`words.audio_f` / `audio_m` 随机选一轨，或老数据 `words.audio_path`）
2. 练习页底部「音频导入」面板里自己上传的音频（存在浏览器 IndexedDB，文件名与单词
   同名即自动匹配，如 `abandon.mp3`）
3. 浏览器语音合成兜底

完整部署里词库 5033 个词每一条都有真人朗读；GitHub 仓库只带 100 个演示词和
三组近似音，所以新克隆的本地库默认只有这些音频。第 2、3 条仍然留给本地导入和
浏览器语音合成。

近似音模块的音频来自 `static/audio/vowel/`（单词）和 `static/audio/sentence/`（整句），
词库单词的音频来自 `static/audio/word/`（教材 3A，登记到 `words.audio_path`）和
`static/audio/word3000/`（课堂背诵词男女声各一份，登记到 `words.audio_f` / `audio_m`）。
前三类由 `scripts/import_audio_package.py` 从教材配套录音复制，最后一类单独走两个脚本：

```bash
python scripts/import_audio_package.py --dry-run        # 只体检
python scripts/import_audio_package.py --only vowel     # 3B 单词对立对
python scripts/import_audio_package.py --only word      # 3A 单词朗读
python scripts/import_audio_package.py --only sentence --manifest <转写清单>   # 4A 整句
python scripts/init_db.py                               # 扫描入库
```

```bash
# 课堂背诵词（Quiz3000）：录音包 + ECDICT 词典 → 词表 → 复制音频 → 登记
# 词典从 https://github.com/skywind3000/ECDICT 取 ecdict.csv（约 66 MB，不进版本库）
python scripts/build_quiz3000_words.py --dict <下载目录>/ecdict.csv
python scripts/import_quiz3000.py                       # 只复制词表里有的词形
python scripts/init_db.py                               # 扫描并写 audio_f / audio_m
```

`build_quiz3000_words.py` 用词典做「这是不是一个单词」的判定：录音包文件名里的词形
查不到中文释义就不进词表，`import_quiz3000.py` 也就不会复制它的音频。所以
`400hz-200ms.mp3`、`Reciting*-QuizPractice*.mp3` 这类提示音和 `skil(l)ful`、
`forward(s)` 这种带可省字母括写的文件名都进不了仓库。改完词表要重跑 `init_db.py`，
它会连已入库词条的音标和释义一起刷新（手写的 3A 种子词不受影响）。

4A 的文件名只有「课.组.选项.对立对」，不含整句文本，所以要先用语音转写生成清单
（本机脚本，不进版本库），再由导入脚本落地音频和 `scripts/sentence_texts.json`。
转写会把教材刻意对比的词听成同音词（`pull`→`Paul`、`wooed`→`wood`），因此整句是
按「两个选项只差一个词」重建的：槽位用实际听到的词形，其余位置取四条转写的多数票。

## 已知限制

- 句子练习覆盖 31 组近似音里的 29 组：`burn-barn` 的课次没有配套 4A 录音；
  `fin-thin`（第 30 课）的 4A 录音和同课 3B 单词对不上，为避免把句子挂到错误的
  音对上，整块不导入。选到这组时页面会直接说明，出题接口返回可读的 400。
- Quiz3000 那批词只有单词、音标和中文释义，没有例句；词典里 54 个词形（`air`、
  `their`、`share` 这类）连词典自己都没给音标，这些词只显示音频不显示音标。
- 词库按拼写建行，所以同形异音词是一行一个释义：`abuse`（名词/动词两个录音文件）
  折叠成一条，读哪个都算对；`China`/`china`、`May`/`may`、`March`/`march` 是两道题，
  但 Windows 上一个文件名存不下两份朗读，共用同一个音频、释义把两层意思合在一起。
- iOS Safari 不支持 MediaRecorder 的 MP3 编码，`scripts/common.js` 在
  所有 `MediaRecorder` 类型都不支持时，回退用 Web Audio 自己编码 16-bit PCM WAV。
  这条兜底路径在手机上更依赖「用户手势里建好 `AudioContext`」，所以边播边录的麦克风
  是在点「开始练习」时就 `Recorder.prime()` 起好的；万一还是起不来，本题会跳过录音
  只放音频，答题和判分不受影响，只是少一段回放。
- 边播边录录到的音频里混着标准音：桌面 Chrome / Edge 的回声消除能压掉大半，
  戴耳机最干净，蓝牙外放则几乎一定听得到底音。要只含自己声音的回放就把开关关掉。
- 开发服务器 `debug` 默认关闭（`FLASK_DEBUG=true` 可打开），
  模板改动需要重启进程才会生效。

## 许可

源代码与文档采用 [MIT License](LICENSE)。`static/audio/` 下的教材配套音频版权归
北京大学出版社，不在 MIT 许可范围内；仓库当前只带少量演示音频，完整素材不随仓库
分发，仅限本课程教学与学习使用，不得用于商业用途。详见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
