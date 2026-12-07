# 智能错题与分层作业助手

[![License](https://img.shields.io/github/license/philo-veritas/mistake-review-assistant)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-22.12%2B-5FA04E?logo=nodedotjs&logoColor=white)
[![Last commit](https://img.shields.io/github/last-commit/philo-veritas/mistake-review-assistant)](https://github.com/philo-veritas/mistake-review-assistant/commits/main)

面向教师智能体比赛的轻量工作台：上传作业图片，查看学情分析，逐题审核 A/B/C 分层练习，按需生成情境插图，再导出学生版或教师版 PDF 作业。

前端使用 React + Vite，后端使用 Python 3.12 + FastAPI，案例与审核结果保存在本地 SQLite。作业分析支持直连 DeepSeek 官网，可选情境插图通过 TuZi 生成；两者均由后端调用 OpenAI 兼容 API。生产部署只需一个 Python 服务，前端构建后由 FastAPI 提供静态文件。

## 文档导航与复现入口

首次拿到代码，建议按 [复现与验收指南](docs/REPRODUCE.md) 从空环境开始操作。没有模型凭证也可以完成登录、演示案例审核和 PDF 导出；真实图片分析及插图生成需要自行配置外部服务凭证，可能产生费用。

| 文档 | 内容 |
| --- | --- |
| [复现与验收指南](docs/REPRODUCE.md) | 环境安装、首次登录、无模型演示、真实作业样例、验收清单与交付清单 |
| [答辩者阅读资料](docs/答辩准备/README.md) | 产品场景、提示词与模型选择、coding agent 协作方法、能力边界与改进方向 |
| [配置参考](docs/CONFIGURATION.md) | 环境变量、模型路由、数据库路径、账号管理与常见错误 |
| [代码结构与接口](docs/ARCHITECTURE.md) | 模块职责、数据流、状态和主要接口，便于阅读及修改源码 |
| [通用部署指南](docs/DEPLOYMENT.md) | 独立 Docker 运行、数据持久化、备份恢复和升级 |
| [本页教师操作](#当前流程) / [学生操作](#学生端) | 两端的实际使用方式 |
| [管理后台](#管理后台) | 业务账号创建、维护及使用情况查询 |
| [部署记录](deploy/README.md) | 特定服务器的运维步骤，不能直接当作新机器的默认配置 |
| [设计规范](DESIGN.md) / [参赛介绍](docs/CONTEST_INTRO.md) | 页面规范与教学场景介绍 |

[最初规划](docs/PROJECT_PLAN.md)、[后续规划及实施状态](docs/FUTURE_PLAN.md) 和 [历史排障记录](DEBUG.md) 保留决策背景；其中历史验证数字和规划功能不代表当前版本已验收。当前复现结果见 [验证记录](docs/REPRODUCE.md#本次文档核验记录)。

## 启动

开发和构建需要 Python 3.12、Node.js 22.12+ 与 npm。在项目根目录执行：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install --only-shell chromium
npm --prefix web ci
npm --prefix web run build
# 首次创建；已有 .env 时保留原配置，不覆盖。
test -f .env || cp .env.example .env
export SQLITE_DB_PATH="$PWD/data/app.db"
python manage_accounts.py create teacher1 --type teacher
python manage_accounts.py create student1 --type student
PYTHON_BIN="$PWD/.venv/bin/python" DEPLOY_RUN_PORT=8767 bash ./start.sh
```

打开 <http://127.0.0.1:8767> 查看介绍页，进入 `/teacher` 或 `/student` 并使用对应类型账号登录。创建账号时交互式输入至少 8 位密码，没有内置通用账号或默认密码。端口由 `DEPLOY_RUN_PORT` 指定，未设置时默认使用 5000。如果端口已被其他程序占用，换用一个空闲端口。

页面不提供注册；在同一虚拟环境及数据库配置下可查看账号：

```bash
python manage_accounts.py list
```

`manage_accounts.py` 不自动读取 `.env`；上面的 `export SQLITE_DB_PATH` 让账号命令与后端连接同一数据库。换终端后须重新激活虚拟环境并设置该变量。完整步骤及 Windows WSL2 用法见 [复现指南](docs/REPRODUCE.md)。

账号支持 `reset-password`、`disable`、`enable`；认证上线前的历史数据可用
`assign-orphans <用户名>` 明确归属。生产 HTTPS 保持 `AUTH_COOKIE_SECURE=1`（默认），本地 HTTP 会按请求协议自动省略 Secure 标志。

Linux 首次部署还需 Chromium 系统依赖及中文字体，见下方“部署与数据”的 PDF 安装步骤。

`start.sh` 在缺少 `web/dist/index.html` 时会安装前端依赖并构建；已有构建产物时直接启动 Python。修改前端源码后需重新执行 `npm --prefix web run build`。

模型凭证在项目根目录 `.env` 中配置，可参考 `.env.example`：

| 变量 | 用途 |
| --- | --- |
| `AI_PROVIDER` | 推荐 `deepseek` 直连官网；`openai` 保留 TuZi 分析，无配置时沿用 `openai` |
| `DEEPSEEK_API_KEY` | DeepSeek 官网分析凭证，仅后端读取 |
| `TUZI_API_KEY` | TuZi 插图凭证；`AI_PROVIDER=openai` 时也用于分析 |
| `VOLCENGINE_API_KEY` | 可选火山 Seedream 插图兜底凭证 |
| `TUZI_API_BASE` | OpenAI 兼容 API 根地址 |
| `OPENAI_ANALYSIS_MODEL` | 仅 TuZi 分析使用，默认 `deepseek-v4.1-flash` |
| `OPENAI_IMAGE_MODEL` | 可选插图模型，默认 `gpt-image-2.5` |
| `OPENAI_TIMEOUT_SECONDS` | 每次分析/插图请求超时，默认 120 秒 |
| `DEMO_FALLBACK_ENABLED` | 仅旧兼容分析接口使用；批量分析失败保留实际结果，支持重试 |
| `SQLITE_DB_PATH` | SQLite 路径，默认 `data/app.db` |

当前代码在 `AI_PROVIDER=deepseek` 时请求 `https://api.deepseek.com/chat/completions` 与
`deepseek-flash`，并发送图片及 JSON 输出参数，不会沿用 TuZi 的模型别名
或 `OPENAI_CHAT_URL`。作业分析与插图分别使用各自服务的凭证，不会把另一服务的 Key 发过去。
模型标识与服务能力需以实际账号和供应商当时开放的服务为准；代码中的默认值不保证上游永久可用。修改 `.env` 后重启后端。完整变量及读取顺序见 [配置参考](docs/CONFIGURATION.md)。

插图优先调用 TuZi 的 `gpt-image-2.5`。配置 `VOLCENGINE_API_KEY` 后，主模型请求失败、
超时、凭证缺失或没有返回可用图片时，自动尝试一次火山 `doubao-seedream-5-0-260128`。
火山请求使用 `2K`、单图、非流式、URL 返回和水印开启；不发送 GPT 专属的 `quality` 参数。
主模型成功不调用火山；两家都失败时保留现有插图并提示重试。兜底成功沿用现有保存流程，
目标题目重新进入待审核，不覆盖其他题目或教师修改。插图 URL 的长期有效性由对应服务决定。

演示入口首次创建案例，之后直接打开已有的演示案例，并保留修改、插图及审核状态，不调用模型。若存在多条历史演示案例，则复用最近创建的一条。演示数据与真实模型分析结果会显示不同来源标识。

## 开发模式

分别在两个终端启动后端和 Vite：

```bash
DEPLOY_RUN_PORT=8767 bash ./start.sh
```

```bash
DEPLOY_RUN_PORT=8767 npm --prefix web run dev
```

使用 Vite 输出的地址访问前端，通常是 <http://localhost:5173>。Vite 将 `/api` 和 `/healthz` 代理到 `DEPLOY_RUN_PORT` 对应的后端；自定义后端地址可通过 `VITE_API_TARGET` 指定。所有模型请求仍经过后端，前端不持有 API Key。

## 管理后台

使用同一数据库配置，先通过 CLI 创建管理员，密码交互式输入：

```bash
python3.12 manage_accounts.py create admin1 --type admin
```

访问 `/admin` 登录后可查看、创建教师／学生账号，并在账号详情中停用、启用或重置密码。停用及改密会撤销该账号全部会话，保留历史作业；管理员自身的账号仍使用 CLI 维护。

使用概览和账号详情展示任务量、完成情况及异常任务，教师按批次／有效份数、学生按次数／页数统计。时间范围按 UTC+8 的任务创建日期解释；AI 调用量、Token 和预估费用属于下一期。初始化、迁移和同源请求要求见 [配置参考](docs/CONFIGURATION.md#管理后台)。

## 当前流程

1. 新建分析，填写班级、学科、年级、每份作业页数（1 至 6）和分层阈值（默认 A 层 ≥ 85%、C 层 < 60%），选择同班同一份作业的最多 300 张图片。每页页眉需有“学号：xxx”，系统按学号合并同一学生的各页。多页时可选上传顺序：默认「乱序」不限顺序；「顺序」要求前 N 张覆盖第 1 至 N 页，不产生识别费用。作业主题选填，留空时从题目模板提取，手填优先。
2. 用 N 张图片（N 为每份页数，须覆盖第 1 至 N 页）一次建立题目模板：顺序模式取前 N 张；乱序模式先裁取页眉页脚的小图识别学号和页码，凑齐一名学生的全部页面即停止识别并建立模板，失败时自动换下一名学生，凑不齐时可在列表中勾选 N 张「用作模板」。页脚页数或单人页数与填写不符时会提示核对。模板记录每题题型与所在页，并独立求解参考答案，学生手写答案不会作为答案依据。模板图片本身也批改并计数一次；其余图片每批最多 4 张核对和批改。
3. 查看逐页进度与按学号合并的结果。作业不一致、疑似不完整、无法辨认的图片进入待核查；缺页、重复页或未识别学号的学生列出原因，可就地修改学号或排除多余页面。模型请求失败可重试，异常图片可以更换或排除，不影响已完成结果。所有学生完整有效后自动汇总，否则可手动按有效学生生成报告及 A/B/C 练习。
4. 查看班级概览、薄弱知识点和教学建议。正确率按已判读的小题次数汇总，未作答计入分母，无法判断的小题不计入分母。平均分不作推测；每名学生按个人正确率与阈值分入 A/B/C，「学生分层」面板列出各层人数与学号。
5. 在 A 层（学有余力）、B 层（中等水平）、C 层（基础薄弱）间切换。各层题量、逐题题型和选择题选项数与原作业一致，题型不可修改。审核进度显示各层题目总数、已审核数与待审核数，题目导航显示每题状态。
6. 编辑题干、选项、答案、解析、知识点和难度，保存并通过审核。编辑已审核的题目后，该题重新进入待审核状态。
7. 按需生成、重新生成或移除情境插图。同一页面内切换层级、题目或案例时，生成任务状态按题目保留。
8. 预览并下载 A4 PDF，可直接在手机上打开、转发文印室打印。学生版不含答案、解析和学号，教师版包含答案、解析及各层学号；两版都按 A/B/C 层组织，保留文字、公式和内嵌插图，附页码。未审核内容会标注为审核草稿。插图保持原比例，打印区域最大 58mm × 35mm；图片加载失败时提示重试，不输出缺图文件。
9. 某层题目全部审核后，在「学生分层」面板下载该层练习卷，每页页眉印有学号栏、层级与页码。学生完成后，在「练习回传 · 知识点掌握」面板上传练习图片（顺序不限），系统按学号合并各页、核对名单层级，并以审核后的答案批改；缺页、重复页或层级不符的学生进入待核查，可修正学号或排除页面。面板给出班级与每名学生的知识点掌握程度、相对原作业的变化，以及升降层建议；多次回传时同一学生以最近一次为准。

出现失败作业时，可点击“重试失败项（数量）”，按每批最多 4 份重试已选择原图的失败项，每次点击每份最多尝试一次。成功、待核查、待上传及已排除的作业不参与批量重试。刷新后需重新选择原图，也可先选择部分失败作业的原图并重试；缺少原图的失败项会保留并提示补选。题目模板未建立时，重试会重新选取模板图片。

浏览器允许选择单张不超过 15 MiB、合计不超过 300 MiB 的原图，上传前自动将每张图片压缩到 **1 MB（1,000,000 字节）以内**。先调整 JPEG 质量，再按需降低分辨率；无法达标时提示更换图片。此上限指图片文件本身，Base64 编码后的传输体积约增加三分之一。后端批量接口同样校验单图大小。

任务进度和批改结果保存在 SQLite，刷新后可继续查看。原图不保存，刷新后尚未发送或需要重试的图片需重新选择；服务重启会将中断项标记为失败，已完成的结果保留。报告生成失败只需重试生成报告，无需重复批改。批量分析不使用演示兜底；演示案例可单独载入。

后端仍保留早期错题分析与班级错题板接口，相关数据与教师分析案例、下方学生单次作业分别存储。

## 学生端

从首页进入学生端，或直接访问 `/student`。这是独立的作业页面入口，需使用学生账号登录；教师账号与学生账号的数据和工作区相互隔离。浏览器已登录教师账号时，先退出再登录学生账号，或使用独立浏览器会话。

1. 选择年级、学科，上传自己的同一次作业（1 至 6 页，单张原图最多 15 MiB）。主题可自动提取；浏览器逐张压缩到 1 MB 以内再上传。
2. 后端按一名学生的一份多页作业分析，展示逐题正确、错误、未作答、未判读状态和个人学习建议，并生成 A/B/C 各 1 至 3 道练习。
3. 模型随题目返回 `illustration_required` 与图示描述，需要图示或与图相关的题目自动配图，学生没有生成开关。题干保留完整数据，配图不承担唯一的精确条件或答案。
4. 分析与配图在服务端后台执行；页面可切层、切换作业或刷新，重新读取进度。配图失败时仅重试缺失的图，不重复分析或生成已成功的图。
5. 无需审核，完成后直接下载“练习 PDF”或“答案解析 PDF”；包含 A/B/C 各层，练习版隐藏答案解析，两版均不含审核标记。必需配图未完成时禁止导出。

学生数据保存在同一 SQLite 的独立 `student_homework` 表，不进入教师案例列表。原图不持久化；生成的插图以 data URL 保存，避免上游临时链接过期。分析失败重试沿用原记录，刷新后需重新选择原图；服务重启将中断状态恢复为可重试失败，不填充演示结果。学生分析与自动配图复用批量分析的两个模型并发名额。

学生接口：`GET/POST /api/student/homework`、`GET /api/student/homework/{id}`、`POST /api/student/homework/{id}/retry-illustrations`、`POST /api/student/homework/{id}/pdf`。创建请求为 `{meta,files:[{url}]}`，返回 202 和任务编号；分析失败可在同一创建请求中附加 `retry_id`。上传请求体最多 10 MiB。

### 阶段复盘

在「阶段复盘」中选择年级、学科和起止日期。日期按 UTC+8 的提交日期计算，包含起止日。至少需要 3 份有可判读原题的作业，每份计一次，配图状态不影响统计。正确率按正确题数除以可判读题数计算，其中未作答计入分母。知识点在至少两份作业中判错时显示为反复出错。

「生成 AI 复盘」按需使用当前分析模型对照多份作业的错题文本，每条诊断可回看至少两份作业的原题。生成失败时仍可查看统计并重试。复盘结果保留在当前页面，重新加载或重新查询后可再次生成。

汇总和生成分别使用 `GET`、`POST /api/student/stage-review`，查询参数为 `grade`、`subject`、`from`、`to`，日期格式为 `YYYY-MM-DD`。生成请求携带 `X-Requested-With: student-stage-review`。

## 部署与数据

首次部署到自己的机器，使用 [通用部署指南](docs/DEPLOYMENT.md)。阿里云新加坡服务器与现有网站共用 Nginx 的历史部署方式、Let’s Encrypt 续期及维护命令，见 [部署记录](deploy/README.md)。仓库 `compose.yaml` 依赖该服务器的外部网络且不发布主机端口，不适合在新机器上直接照搬。

对 2 核 4 GB、1 至 3 名演示用户，采用单个 Uvicorn 进程和本地 SQLite；主要模型计算在外部服务完成。批量分析最多同时执行 2 个模型请求，单任务串行推进，每个图片请求限制为 10 MiB。请保持单 worker，进程内锁负责避免同一任务重复执行。浏览器按批压缩和发送，服务器不一次接收全部原图（每个任务最多 300 张）。这些是资源上限设置，真实耗时取决于模型服务，尚未进行服务器负载实测。

可在开发机完成前端构建，将 `web/dist` 随后端一起部署，服务器运行时不需要 Node.js，也不需要 MySQL、Supabase 或常驻 Vite 服务。

PDF 使用 Playwright Chromium 复用现有 HTML 排版。首次部署或更新 Playwright 后，以运行服务的用户安装浏览器；Linux 还需系统依赖及中文、数学字体：

```bash
# macOS / 本地开发
python3.12 -m playwright install --only-shell chromium

# Ubuntu / Debian 服务器
python3.12 -m playwright install --with-deps --only-shell chromium
sudo apt-get install -y fonts-noto-cjk fonts-stix
```

Chromium 仅在导出时启动，完成或失败后关闭。单 worker 同时只允许一份 PDF 生成，其他请求提示稍后重试，最长生成时间 90 秒；无常驻浏览器、额外模型调用或 PDF 磁盘缓存。导出请求上限 32 MiB，远程插图每张上限 8 MiB、合计 32 MiB。远程插图仅允许读取当前案例已保存的地址，禁止访问服务器内网；生成时将插图嵌入 PDF，下载后无需联网。首次部署需预留浏览器与字体的磁盘空间，实际内存峰值取决于题目和插图数量。

若本地代理把图片域名解析为 `198.18.0.0/15` 虚拟地址，导出时会通过阿里公共 DNS 查询真实公网地址，再校验并下载；查询只包含域名，不发送图片路径或签名参数。普通公网 DNS 环境无需此额外请求。

`data/app.db` 保存案例、题目审核状态、批量任务结果及历史错题记录，重部署时保留该目录。上传作业图片通过 data URL 发送，不保存原图文件；生成插图的 URL 或 data URL 随案例保存。`.env`、数据库、`node_modules` 与构建产物均不提交到 Git。

## 排查分析失败

通过 `bash ./start.sh` 启动后，应用日志同时输出到终端和 `logs/app.log`。
单个日志文件最多 5 MiB，保留 3 个轮转备份；日志目录已被 Git 忽略。

```bash
tail -f logs/app.log
```

筛选失败记录：

```bash
rg 'provider.request_failed|provider.validation_failed|batch.failed|batch.report_failed' logs/app.log
```

`batch.started` 记录 `job_id` 与本批 `item_ids`。同一次浏览器请求中的日志共享
`request_id`，应用正常返回的响应头 `X-Request-ID` 也会返回该编号；每次上游模型请求另有 `call_id`。
按对应编号搜索即可串起模板提取、批改或报告生成过程。轮询进度的成功请求不写应用日志。

日志包括模型、图片数量、请求字节数、耗时、HTTP 状态、上游请求编号（如有）、
`finish_reason`、token 用量及结构校验失败的字段位置。不会记录 API Key、请求头、
图片内容、文件名、班级姓名、提示词、题目答案或模型回复正文。内部异常记录异常类型和
代码位置，不记录可能夹带用户内容的异常消息。

- `timeout`：模型请求超时。
- `network_error`：模型连接失败或响应传输中断。
- `upstream_http`：查看 `status_code`，如 401/403 鉴权失败、429 限流或额度受限、5xx 上游异常。
- `truncated_response`：模型因输出长度限制而截断。
- `invalid_response`：模型响应结构无效，查看 `category`、`results_type` 或校验 `issues`。

批量接口会保存失败状态并返回 HTTP 200，所以仅查看 Uvicorn 的 HTTP 访问记录无法判断
批改是否成功，应查看 `batch.finished` 的逐份状态和对应失败日志。更新后需重启后端，旧任务
需要重新选择原图并重试才会产生新的诊断记录。

分析请求遇到连接中断、超时或 HTTP 500/502/503/504 时，等待 1.5 秒自动重试一次，最多
共 2 次；日志 `provider.request_retry` 记录重试原因，各次共享 `call_id` 并带 `attempt`。
只重试当前模型调用，已经生成的模板和成功批改结果保留。鉴权、限流/额度及结构校验错误
不自动重试。重试可能增加一次模型计费和等待时间，持续故障仍需处理服务或网络问题。

插图日志使用 `image.request_started`、`image.request_completed`、`image.request_failed`
和 `image.fallback`；主模型与兜底共享 `call_id`。日志记录服务、模型、耗时与错误类型，
不记录提示词、图片 URL、图片数据或凭证。每家图片服务最多请求一次，兜底可能增加一次
模型计费及最多一个请求超时周期的等待。

## 验证

```bash
python3.12 -m unittest discover -s tests
npm --prefix web run build
```

交互变更还需在浏览器检查层级切换、审核计数、生成中的状态保持，以及桌面和移动端导出预览。

测试命令、通过标准及当前已知失败见 [复现与验收指南](docs/REPRODUCE.md#自动化验证)。测试和构建成功不等于真实模型识别质量或生产部署已通过验收。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。
