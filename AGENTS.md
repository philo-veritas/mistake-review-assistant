# AGENTS.md

## 项目概览

**智能错题与分层作业助手**的比赛首版是教师审核工作台：上传作业图片，分析学情，审核 A/B/C 分层练习，按需生成情境插图，导出学生版或教师版 PDF。

- **后端**：Python 3.12 + FastAPI + httpx，入口 `main.py`。
- **前端**：React + Vite，源码在 `web/`。生产构建输出 `web/dist/`，由 FastAPI 提供静态文件；不保留旧聊天页面作为入口。
- **外部服务**：OpenAI 兼容视觉模型，`.env.example` 选择 DeepSeek 分析、TuZi 插图；未设置 `AI_PROVIDER` 时代码默认 `openai`。`AI_PROVIDER=coze` 仅用于已有接口的兼容路径。
- **数据库**：本地 SQLite，默认 `data/app.db`。`analysis_cases` 保存教师案例，`wrong_questions` 保存早期学生错题接口的数据。两者不是同一数据集。

## 目录结构

```text
.
├── main.py              # FastAPI 路由、模型调用、静态前端入口
├── case_store.py        # SQLite 教师案例与审核状态
├── batch_analysis.py    # 批量任务路由（每份 1 至 6 页）、并发与重试控制
├── batch_store.py       # SQLite 批量任务进度及逐份结果，不存原图
├── practice_api.py      # 分层练习回传：按学号合并各页、对照名单批改、掌握分析
├── practice_store.py    # SQLite 练习回传任务及逐页结果，不存原图
├── pdf_export.py        # 按需启动 Chromium 生成 A4 PDF，限制单份并发
├── student_api.py       # 学生单次多页作业分析、后台自动配图及重试
├── student_store.py     # SQLite 学生作业与配图进度，不存上传原图
├── admin_api.py         # 管理员账号维护、权限及同源写入校验
├── admin_store.py       # 管理后台分页和业务用量聚合，不返回报告正文
├── ai_usage.py          # AI 逐次调用计量、账号归属及价格快照
├── ai_usage_store.py    # 管理后台 AI 消耗聚合及调用明细
├── db.py                # SQLite 学生错题与班级聚合查询
├── providers/           # OpenAI 兼容模型 Provider
├── web/
│   ├── src/             # React 工作台、上传、样式
│   ├── vite.config.js   # 开发代理与构建配置
│   ├── package.json
│   └── dist/            # 构建产物，不提交 Git
├── tests/               # Python 回归测试
├── requirements.txt
├── start.sh             # 缺少产物时构建前端，再启动后端
├── .coze                # 历史沙箱配置，勿随意改动
├── README.md            # 启动与部署说明
└── DESIGN.md            # 当前教师工作台设计规范
```

`src/storage/database/` 是历史 Coze 导出内容，不是当前 SQLite 运行时。禁止使用 `generate-models` 覆盖其中的 `model.py`。

## 构建与运行

构建需要 Node.js 22.12+。端口从 `DEPLOY_RUN_PORT` 读取，不得在运行逻辑中硬编码。

```bash
python3.12 -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
DEPLOY_RUN_PORT=8767 bash ./start.sh
```

`start.sh` 缺少 `web/dist/index.html` 时执行前端依赖安装与构建。修改前端后需显式重新构建。部署预先构建好的 `web/dist` 时，服务器运行阶段不需要 Node.js。

PDF 需执行 `python3.12 -m playwright install --only-shell chromium`；Linux 使用 `--with-deps` 并安装 `fonts-noto-cjk fonts-stix`，具体步骤见 README。浏览器以运行服务的用户安装，不在每次启动时下载。

开发时在另一终端运行：

```bash
DEPLOY_RUN_PORT=8767 npm --prefix web run dev
```

Vite 代理 `/api` 和 `/healthz`，目标由 `VITE_API_TARGET` 或 `DEPLOY_RUN_PORT` 决定；前端只请求同源相对路径。具体规则见 `web/vite.config.js`。

## 教师工作台接口

| 接口 | 行为 |
| --- | --- |
| `GET /`、`GET /teacher`、`GET /student` | 返回 `web/dist/index.html`，禁缓存；React 按路径呈现介绍页、教师端、学生端，缺少构建产物时给出构建提示 |
| `GET /assets/...` | 提供 Vite 构建后的静态资源 |
| `GET /healthz` | 返回 `{"status":"ok"}` |
| `GET /api/cases` | 返回最近案例摘要 |
| `POST /api/cases/demo` | 首次创建演示案例，之后复用已有演示案例并保留修改、插图及审核状态；历史多条时选择最近创建的一条 |
| `POST /api/cases/analyze` | 保留原 1 至 6 张同步分析兼容接口，React 上传不再调用 |
| `POST /api/analysis-jobs` | 用 `{meta,files:[{name}],pages_per_submission,tier_rule,upload_mode}` 建立最多 300 张图片的任务；`upload_mode` 为 `ordered`（默认）或 `unordered`，单页固定 `ordered`；每份页数 1 至 6，默认阈值 `{A_min:0.85,C_below:0.6}` |
| `GET /api/analysis-jobs/{id}` | 读取任务、模板、逐页结果、各状态数量，以及按学号合并的 `submissions` 与 `submission_counts` |
| `POST /api/analysis-jobs/{id}/batch` | 用 `{items:[{id,url}]}` 上传和批改最多 4 张；模板未建立时必须一次提交 N 张可用图片：顺序模式为前 N 张，乱序模式为识别选出的一组，也可是教师勾选的 N 张 |
| `POST /api/analysis-jobs/{id}/probe` | 仅乱序模式、模板建立前：用 `{items:[{id,url}]}` 发送最多 6 张页眉页脚条，识别学号与印刷页码，返回 `template_candidates` 与 `page_count_warning` |
| `PATCH /api/analysis-jobs/{id}/items/{item_id}` | `{action:"exclude"}` 排除待上传、异常或所属学生未完整的图片；`{action:"assign_student",student_id}` 修正有效页的学号 |
| `POST /api/analysis-jobs/{id}/finalize` | 按有效结果生成一次报告，返回含 `case_id` 的任务 |
| `GET /api/cases/{id}` | 读取完整案例及结构化 `report` |
| `PATCH /api/cases/{id}` | 用 `{report,status}` 保存教师修改与审核状态 |
| `POST /api/cases/{id}/pdf` | 用 `{html,include_answers,tier?}` 将前端导出模板生成 PDF，最多 32 MiB；仅加载该案例已保存的远程插图，生成期间拒绝重复导出。带 `tier` 时为该层练习卷：不含答案，该层须全部审核，页眉印学号栏、层级与页码 |
| `GET /api/cases/{id}/practice` | 返回是否可回传及原因、回传任务摘要与合并后的掌握分析 `analysis` |
| `POST /api/cases/{id}/practice-jobs` | 用 `{files:[{name}]}` 建立回传任务，快照当时已审核的题目作为答案、名单与阈值 |
| `GET /api/practice-jobs/{id}` | 读取回传任务、逐页结果与按学号合并的 `submissions` |
| `POST /api/practice-jobs/{id}/batch` | 用 `{items:[{id,url,name}]}` 批改最多 4 页 |
| `PATCH /api/practice-jobs/{id}/items/{item_id}` | `exclude` 排除页面（所属学生已完整有效时不可排除有效页）；`assign_student` 修正学号 |
| `POST /api/cases/{id}/questions/{tier}/{index}/illustration` | 生成并保存指定题目的插图，`index` 从 0 开始 |
| `DELETE /api/cases/{id}/questions/{tier}/{index}/illustration` | 移除插图并将该题重新标记为待审核 |

案例来源 `source_mode` 区分 `live`、`demo` 和 `demo_fallback`。不能把演示数据呈现为真实分析结论。案例状态 `status` 为 `reviewing`、`approved`、`exported`。

核心题目位于 `report.layered_homework.{A,B,C}.questions[]`，保留 `question_type`、`question_content`、`options`、`answer`、`analysis`、`knowledge_point`、`difficulty`、`approved`、`teacher_edited` 与可选的 `illustration_url`。选择题必须保留完整选项，不能只展示题干和答案。

## 前端实现约束

- `/` 为介绍页，`/teacher` 为教师工作台，`/student` 为学生作业本。独立账号及用户隔离已实施，账号由 `manage_accounts.py` 管理，见 `docs/CONFIGURATION.md`。
- `/admin` 为管理后台；初始管理员通过 CLI 创建，网页只维护教师／学生账号。停用、改密与会话撤销、审计必须同事务提交；业务统计按任务创建时间过滤，不能重复计入关联案例或把教师份数与学生页数相加。`/admin/ai-usage` 按实际调用尝试计量，包含重试与兜底，保留账号／任务归属和价格快照；缺失用量及未定价调用不能作为零费用，历史日志不回填。
- 分层语义固定为 A「学有余力」、B「中等水平」、C「基础薄弱」，显示顺序始终 A → B → C。
- 审核进度显示每层总题数、已审核数和待审核数；每题导航提供明确的审核文字状态。
- 修改已审核题目后重新标记为待审核。切换层级、题目或案例时，应保留当前页面中的编辑草稿。
- 插图生成状态在编辑器之外按 `caseId:tier:index` 保存；切换层级不能重置按钮状态。完成回调只更新目标题目，不切换当前案例、不覆盖其他编辑；失败后允许重试。
- 慢速插图请求完成后，后端应在事务中合并到最新报告，避免用请求前的整份报告覆盖审核修改或其他题目的插图。
- `illustration_url` 由插图接口管理，报告 PATCH 保留数据库中的最新图片；图片发生变化后必须重新审核。
- 上传前在浏览器压缩图片：单张以最长边 1600px、JPEG 质量 0.82 起步；批量以 1280px、质量 0.72 起步。先降低 JPEG 质量到 0.65，仍超限再逐步缩小尺寸，缩图下限为最长边 800px，不放大小图。压缩后的图片文件不得超过 1,000,000 字节（1 MB），以 Blob.size 校验；符合尺寸与体积要求且更小的原图可保留。无法达标时保留文件并提示更换，不发送超限图片。批量接口也按 Base64 解码后的字节数校验单图上限；编码体积不等于图片文件体积。上传失败保留文件和班级信息，提交期间防止重复请求。
- 批量前提为同班、同一份作业，每份固定 N 页（1 至 6，教师填写），每页页眉有“学号：xxx”。模板由 N 张图片一次建立，须覆盖第 1 至 N 页：顺序模式取前 N 张未排除图片；乱序模式（多页时前端默认）先把页眉页脚条按上传顺序每次 6 张送去识别学号与页码，代码优先选出最早凑齐 N 页且无重复页码的一名学生，或按印刷页码跨学生凑齐，选到即停止识别；某组建模板失败时记入 `template_attempts`、页面恢复待批改并换下一组，最多 3 组，仍失败或凑不齐时由教师勾选 N 张。页脚总页数或单人页数与 N 不符只提示核对，不自动改 N；模板逐题记录题型（选择题／判断题／填空题／解答题）与所在页，并独立求解参考答案，手写答案不得作为答案依据；模板图片也批改且仅计数一次。后续逐页核对题干、选项和关键数值，不能仅凭主题一致判为同份作业。
- 模型逐页转写学号与页码，看不清时留空，不得猜测；由代码按规范化学号合并为学生提交，上传顺序不限。缺页、重复页、未识别学号或任一页异常的学生进入待核查，教师可修正学号或排除多余页面。N=1 时学号仅用于名单，未识别不阻止统计。日志与模型生成练习的提示词不含学号。
- 作业主题选填。新批量流程从首张模板提取主题，手填优先；案例摘要、报告标题和导出使用同一个主题。不能把演示题目主题当作识别结果。
- 逐页状态为 pending、processing、valid、needs_review、failed、excluded；学生提交状态由各页推导。不一致、不完整或不清晰的作业进入待核查，失败项可重试，异常项可替换或排除。仅完整有效的学生纳入统计，禁止用演示结果填补。
- `providers/batch_report.py` 用逐题计数计算正确率与知识点错误率：未作答计入分母，unreadable 不计；不平均各批百分比，不推测平均分。学生分层由代码按个人正确率与阈值计算（A ≥ A_min，C < C_below，其余 B），`student_tier_list` 给出各层人数与学号，不由模型推断。
- 全部批次结束后生成一次 A/B/C 练习：各层与教学建议分别调用模型，每层题量、逐题题型和选择题选项数与原作业一致（`question_alignment`），成功部分保存在任务中，失败只重试缺失部分。对齐案例保存时拒绝改变题型、题量或选项数。缺少题型的旧模板仍走单次报告。报告保留 `batch_summary` 与来源 `batch_job_id`。
- 教师版 PDF 列出各层学号，学生版不含。
- 练习回传仅适用于含 `question_alignment` 与 `batch_job_id` 的案例，且 A/B/C 题目须全部审核；答案以建任务时的审核版本快照为准，之后修改题目不影响已建任务。模型逐页识别学号、层级、页码，并按 `A3` 形式回报题目，提示词只含答案，不含名单或学号。代码按学号合并：须覆盖该层每题恰好一次，各页层级一致且与名单层级相同，否则待核查。
- `providers/practice_report.py` 计算掌握情况：同一学生以最近一次回传为准；知识点按原作业模板题归并，unreadable 不计入分母；正确率 ≥ 80% 已掌握、≥ 50% 部分掌握，否则未掌握；与原作业相比差值超过 20 个百分点记为提升／下降。层级调整只给建议（练习正确率 ≥ A_min 升一层，< C_below 降一层），不自动生成新一轮作业。
- PDF 导出包含 A/B/C 各层；学生版不含答案与解析，教师版包含。前端生成独立 HTML 排版模板，后端按需启动 Chromium 转换为 A4 PDF，等待字体与插图加载后输出；文件内嵌字体与插图。禁用文档脚本和浏览器网络，仅代理当前案例的公开远程插图；禁止读取内网地址。单 worker 同时只生成一份，完成或失败后关闭浏览器，不持久化 PDF。
- 导出时保留当前题目草稿；失败不更新案例导出状态，生成期间新增的编辑也不能被标记为已导出或被旧快照覆盖。
- 导出插图保持原比例，屏幕区域最大 240px × 150px，打印区域最大 58mm × 35mm。避免题目内容在分页处断开。
- 视觉细节以 `DESIGN.md` 和 `web/src/styles.css` 为准。工具图标使用 Lucide，保持桌面和移动端文字、控件与图片无溢出。

## 数据层

学生端上传同一个人的同一次作业，允许 1 至 6 页，不能套用教师批量「一张图一份作业」假设。`student_homework` 保存个人报告及 analyzing、illustrating、ready、failed、illustration_failed 状态，不进入教师案例列表。使用独立的 `providers/student_report.py` 校验逐题结果、个人建议和 A/B/C 练习，不生成班级统计。原图不落盘。

学生无需审核，所需图示按结构化 `illustration_required` 自动生成，不提供生成开关；题干必须包含精确条件。图片下载为 data URL 随报告保存，重试仅补缺失图。`/api/student/homework/{id}/pdf` 仅接受已完成且必要图片齐全的作业。后台任务和重试共用按作业的进程锁，模型调用共用教师批量的两个并发名额；服务启动恢复中断状态。访问由后端账号类型与数据归属校验控制，不能仅依赖页面入口或独立数据表进行权限隔离。

`case_store.py` 和 `db.py` 通过 `asyncio.to_thread` 包装 SQLite 同步操作，异步路由中禁止直接执行阻塞数据库调用。SQLite 开启 WAL，数据库路径由 `SQLITE_DB_PATH` 配置。

教师案例将结构化报告保存在 `analysis_cases.report_json`，审核状态与可选插图随报告持久化。生成原图文件不另建磁盘目录；`illustration_url` 可以是远程 URL 或 data URL。

`analysis_batches` 保存模板、进度和逐份批改结果，不存图片 data URL。`practice_returns` 保存练习回传任务（答案快照、名单、逐页结果），按案例和用户归属，启动时中断项恢复为可重试失败。报告与任务完成标记在同一事务内落库，重复生成不能覆盖已审核案例。批量任务依赖单 worker 的任务锁及最多 2 个并发模型调用；每批最多 4 张、请求体最多 10 MiB。启动时将中断项恢复为可重试失败状态。刷新可读取已完成结果，未发送或需重试的原图由用户重新选择。

历史错题表 `wrong_questions` 字段包括班级、姓名、学科、年级、题干、知识点、错因、建议、`report_md` 和创建时间。班级查询按班级与学科过滤，高频错题按知识点归并。当前运行时不依赖 Supabase。

## 保留的兼容接口

以下后端接口仍存在，但没有对应的旧聊天页面入口：

- `POST /api/run`：学生或教师图片分析的兼容入口；纯文本对话需配置相应上游。
- `GET /api/class-board?class_name=...&subject=...`：查询历史学生错题的班级整体、学生详情与高频错题。
- `GET /api/student-questions?class_name=...&student_name=...&subject=...`：查询学生完整错题记录及 Markdown 报告。

维护 Coze 分支时，图片必须走专用工作流，不能直接传给旧 `/run` 对话工具；教师分层按文字语义映射为 A/B/C，并校正分层人数总和。不要把这些历史协议引入新的 React 状态和组件结构。

## 代码与安全

- Python 使用类型注解、`from __future__ import annotations` 和异步 IO。
- React 使用模块与组件管理界面，避免直接改写 React 管理的 DOM；无需 IIFE 或全局可变 UI 状态。
- 中文文案使用全角标点；代码标识符与语法使用半角。
- API Key 和 Bearer Token 仅在后端读取，绝不下发或写入前端，也不提交 `.env`。
- 上传原图通过 base64 data URL 发送，不落地保存，不记录图片内容日志。
- 前端不硬编码模型服务地址；生成报告中的不可信内容必须安全渲染。

## 验证

```bash
python3.12 -m unittest discover -s tests
npm --prefix web run build
```

交互修改需在浏览器检查多题审核计数、生成时 A → B → A 的状态保持、保存与重新打开，以及学生版和教师版导出。检查桌面与移动视口，并使用延迟模拟响应验证异步切换，避免为纯 UI 回归额外调用付费模型。
