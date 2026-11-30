# 代码结构与接口

本项目是应用层工作流，模型由外部服务提供。浏览器处理图片压缩和界面，Python 服务负责账号、模型请求、校验、存储与 PDF；无需额外的数据库服务器或常驻浏览器进程。

## 模块地图

| 位置 | 职责 |
| --- | --- |
| `main.py` | FastAPI 入口、生命周期、登录接口、教师案例、插图与兼容路由；提供构建后的静态页面 |
| `auth.py` / `manage_accounts.py` | 密码哈希、Cookie 会话、账号类型和归属校验；命令行管理账号 |
| `admin_api.py` / `admin_store.py` | 管理员鉴权、同源写入校验、业务账号维护与任务聚合查询 |
| `batch_analysis.py` / `batch_store.py` | 教师首图模板、分批批改、重试、排除与最终报告落库；进程锁及共享模型名额 |
| `practice_api.py` / `practice_store.py` | 分层练习回传任务、逐页批改、按学号合并与掌握分析接口 |
| `student_api.py` / `student_store.py` | 一个人的一次多页作业、后台分析及自动配图、重试和进度恢复 |
| `case_store.py` | 教师案例、演示数据、审核状态、插图合并及 SQLite 表结构 |
| `providers/openai_provider.py` | 分析提示词、请求参数、外部服务调用、重试与图片兜底；修改模型行为的主要入口 |
| `providers/teacher_report.py` | 教师报告结构、A/B/C 语义及字段标准化 |
| `providers/batch_report.py` | 模板与逐份结果结构校验、逐题统计及报告依据 |
| `providers/practice_report.py` | 练习答案快照、逐页结果校验、学号合并及知识点掌握与变化计算 |
| `providers/student_report.py` | 学生原题、建议、分层练习与必要配图字段校验 |
| `pdf_export.py` | 校验导出请求、限制远程图片来源、按需启动 Chromium 并返回 PDF |
| `app_logging.py` | 请求关联及脱敏诊断日志、文件轮转 |
| `db.py` | 早期学生错题与班级错题板存储，不是教师案例表 |
| `web/src/main.jsx` / `HomePage.jsx` / `AuthGate.jsx` | 路径入口、介绍页、登录和账号类型检查 |
| `web/src/App.jsx` / `UploadDialog.jsx` | 教师工作台、编辑草稿、审核与批量上传 |
| `web/src/PracticePanel.jsx` / `PracticeUploadDialog.jsx` | 练习回传上传、核查与知识点掌握面板 |
| `web/src/StudentApp.jsx` | 学生上传、状态轮询、练习查看及导出 |
| `web/src/AdminApp.jsx` / `AdminAccountDialog.jsx` | 账号管理、维护确认／表单、个人与全局使用统计 |
| `web/src/imageCompression.js` | 上传前按尺寸和文件字节数压缩 |
| `web/src/math.js` / `worksheetExport.js` | 文字和数学内容渲染、独立导出 HTML 排版 |
| `tests/` | 接口、模型响应校验、并发、重试及日志回归 |

`src/storage/database/`、`.coze` 是历史兼容内容；当前 SQLite 运行时不依赖 Supabase，不需执行 `generate-models`。前端是 JavaScript/JSX，不是早期规划中的 TypeScript。

## 三条数据流

```text
教师：图片压缩 → 创建批量任务 →（乱序时识别页眉学号选取模板组）→ 模板图片提取模板并批改 → 后续分批核对和批改
      → 仅汇总 valid 结果 → 生成一次 A/B/C 练习 → 教师编辑审核 → PDF

学生：图片压缩 → 创建单次作业 → 后台多页分析 → 个人建议及 A/B/C 练习
      → 自动补齐必要图示 → ready → PDF

演示：教师登录 → 创建或复用本账号演示案例 → 编辑审核 → PDF
      （载入演示不调用模型，手动生成插图会调用模型）
```

教师批量每份作业固定 N 页（1 至 6），每页页眉有学号，代码按学号把逐页批改结果合并为学生提交；同一批必须同班、同一份作业。学生端多页图属于同一个人同一次作业。两条路径不能合并统计。教师用 N 张模板图片（顺序模式为前 N 张，乱序模式由代码按识别出的学号或页码选取，或由教师勾选）建立模板后也参与批改且只计一次，模板参考答案由模型独立求解，不直接采用手写答案。

统计按完整有效学生的逐题计数生成，未作答计入分母，`unreadable` 不计入分母；不平均批次百分比，不推测班级平均分。学生按个人正确率与任务阈值分入 A/B/C，名单只反映本次作业，不是永久分组。各层练习与原作业逐题对应题型、题量和选项数，三层与教学建议分开生成，失败只重试缺失部分；学号不发送给生成练习的模型。

## 数据与状态

SQLite 使用 WAL。同步数据库操作通过 `asyncio.to_thread` 等包装进入异步流程；数据库父目录和表按需创建，不需手工执行初始化 SQL。

| 表 | 内容 |
| --- | --- |
| `accounts` / `auth_sessions` | 账号、密码哈希、会话 token 哈希与有效期 |
| `account_admin_events` | 网页账号创建、停用、启用和改密的操作者、目标、动作与时间 |
| `analysis_cases` | 教师案例摘要及 `report_json`，审核状态和图片随报告保存 |
| `analysis_batches` | 模板、任务进度及逐份批改结果，包含用户归属 |
| `practice_returns` | 练习回传任务：答案快照、名单、阈值及逐页结果，按案例与用户归属 |
| `student_homework` | 学生单次报告、用户归属、后台分析和配图状态 |
| `wrong_questions` | 早期错题接口数据，与上述案例不是同一集合 |

| 对象 | 状态及含义 |
| --- | --- |
| 教师案例 | `reviewing` 待审核、`approved` 已审核、`exported` 已导出 |
| 批量逐份结果 | `pending` 待上传、`processing` 处理中、`valid` 有效、`needs_review` 待核查、`failed` 失败、`excluded` 已排除 |
| 学生作业 | `analyzing` 分析中、`illustrating` 配图中、`ready` 就绪、`failed` 分析失败、`illustration_failed` 配图失败 |
| 教师案例来源 | `live` 真实分析、`demo` 演示、`demo_fallback` 旧接口演示兜底 |

上传原图不落盘，刷新或服务中断后需要重试的原图由用户重新提供。教师插图可以是远程 URL 或 data URL；学生生成图下载为 data URL 随报告保存。报告、题目内容、账号和会话仍属于持久化数据，“原图不落盘”不代表不保存任何学习数据。

修改题目或图片后重新待审核。慢速插图返回时，在事务中合并到最新报告；普通报告 PATCH 保留数据库最新插图，避免旧页面覆盖图片。批量报告和任务完成标记在同一事务中写入，重复 finalize 不覆盖已审核案例。

任务锁、模型并发名额和 PDF 锁都在进程内，当前必须使用单 Uvicorn worker。教师批量与学生后台流程共享两个模型名额；这不代表所有历史接口及教师手动生图都受同一并发上限。PDF 同进程同时只生成一份。服务启动会将中断的批量项和学生任务恢复为可重试失败状态。

## 主要接口

大部分接口使用登录后的 HttpOnly Cookie。未登录通常返回 401，账号类型不符返回 403，不属于当前账号的具体资源通常按不存在处理。接口调试先登录 `/teacher` 或 `/student`；`/docs` 可查看路由，但不少请求以 `Request` 手动解析，完整字段约束还需参考下表及源码。

### 登录与基础入口

| 方法与路径 | 请求 / 返回 |
| --- | --- |
| `GET /`、`/teacher`、`/student`、`/admin` 及其定义的子路由 | 同一前端入口，React 按路径显示不同页面；无构建产物时 503 |
| `GET /healthz` | `{"status":"ok"}`，不验证模型服务 |
| `POST /api/auth/login` | `{username,password}`，成功返回 `{user}` 并设置 Cookie |
| `GET /api/auth/me` | 当前登录用户 `{user}` |
| `POST /api/auth/logout` | 撤销会话，返回 `{ok:true}` |

### 管理后台

`/api/admin/*` 只允许管理员，普通教师／学生无权访问。管理响应只返回账号元数据和任务摘要，不返回作业正文、图片或凭证。账号维护的数据库写入、会话撤销和审计在同一事务中提交。

| 方法与路径 | 请求 / 返回 |
| --- | --- |
| `GET /api/admin/accounts` | 搜索、类型／状态筛选、分页和期间用量；支持创建时间、任务量、最近任务排序 |
| `POST /api/admin/accounts` | `{username,password,account_type}`，只创建教师／学生 |
| `GET /api/admin/accounts/{id}` | 账号元数据与期间汇总 |
| `PATCH /api/admin/accounts/{id}` | `{disabled:true/false}`，停用／启用 |
| `POST /api/admin/accounts/{id}/reset-password` | `{password}`，重置密码并撤销所有旧会话 |
| `GET /api/admin/accounts/{id}/tasks` | 按主题／编号、状态筛选的任务摘要分页 |
| `GET /api/admin/usage` | 期间全局汇总、每日新建任务及未归属任务数量 |

日期参数 `from/to` 为 UTC+8 的自然日（两端日期均包含），默认最近 30 天，最多 366 天。统计按任务创建时间与查询时状态计算，重试和关联案例不会重复计数；教师有效份数与学生页数独立呈现。写入请求的同源要求与管理员初始化见 [配置参考](CONFIGURATION.md#管理后台)。

### 教师批量与案例

| 方法与路径 | 请求 / 行为 |
| --- | --- |
| `POST /api/analysis-jobs` | `{meta,files:[{name}],pages_per_submission,tier_rule,upload_mode}`；201，`upload_mode` 为 `ordered`／`unordered`，单页固定 `ordered`，最多 300 张；meta 的 `class_name` 必填，另有 `subject`、`grade`、选填 `homework_topic`；每份页数 1 至 6，阈值满足 0 < C_below ≤ A_min ≤ 1 |
| `GET /api/analysis-jobs/{id}` | 任务、模板、逐页结果、各状态数量，以及按学号合并的 `submissions` 与 `submission_counts` |
| `POST /api/analysis-jobs/{id}/batch` | `{items:[{id,url}]}`；url 为图片 data URL，每批最多 4 张；未建立模板时须一次提交 N 张可用图片，成功后记录 `template_item_ids` |
| `POST /api/analysis-jobs/{id}/probe` | 乱序模式、模板建立前；`{items:[{id,url}]}`，url 为页眉页脚条，最多 6 张；返回识别结果、`template_candidates` 与 `page_count_warning`；模型失败返回 502 |
| `PATCH /api/analysis-jobs/{id}/items/{item_id}` | `{action:"exclude"}` 排除待上传、异常或所属学生未完整的页；`{action:"assign_student",student_id}` 修正有效页学号（1 至 32 位字母、数字、`_`、`-`） |
| `POST /api/analysis-jobs/{id}/finalize` | 按有效结果生成报告，返回含 `case_id` 的任务；无有效结果不能生成 |
| `POST /api/cases/demo` | 201，创建或复用当前用户的演示案例 |
| `GET /api/cases` | 当前用户最近案例摘要 |
| `GET /api/cases/{id}` | 完整案例与 `report` |
| `PATCH /api/cases/{id}` | `{report,status}`，保存编辑和审核状态 |
| `POST /api/cases/{id}/questions/{tier}/{index}/illustration` | 为指定题目生成图片，tier 为 A/B/C，index 从 0 开始 |
| `DELETE /api/cases/{id}/questions/{tier}/{index}/illustration` | 移除图片，并把题目重新标为待审核 |
| `POST /api/cases/{id}/pdf` | `{html,include_answers,tier?}`，返回 `application/pdf`；带 `tier` 时导出该层练习卷（不含答案，须全部审核，页眉含学号栏） |
| `GET /api/cases/{id}/practice` | 可回传状态、回传任务摘要与掌握分析 |
| `POST /api/cases/{id}/practice-jobs` | `{files:[{name}]}`，201，快照已审核题目为答案 |
| `GET /api/practice-jobs/{id}` | 回传任务、逐页结果与按学号合并的提交 |
| `POST /api/practice-jobs/{id}/batch` | `{items:[{id,url,name}]}`，每批最多 4 页 |
| `PATCH /api/practice-jobs/{id}/items/{item_id}` | `{action:"exclude"}` 或 `{action:"assign_student",student_id}` |

题目位于 `report.layered_homework.{A,B,C}.questions[]`，主要字段是 `question_type`、`question_content`、`options`、`answer`、`analysis`、`knowledge_point`、`difficulty`、`approved`、`teacher_edited` 和可选 `illustration_url`。

批量接口有时以 HTTP 200 返回已保存的失败状态，应检查 `items[].status`、错误信息与计数，不能只按 HTTP 状态认定批改成功。

### 学生作业

| 方法与路径 | 请求 / 行为 |
| --- | --- |
| `GET /api/student/homework` | 当前学生的作业列表 |
| `POST /api/student/homework` | `{meta,files:[{url}]}`，1 至 6 页；meta 含 `subject`、`grade`、选填 `homework_topic`；202 后轮询 |
| `GET /api/student/homework/{id}` | 当前作业状态、错误及报告 |
| `POST /api/student/homework/{id}/retry-illustrations` | 202，只补缺失图片 |
| `POST /api/student/homework/{id}/pdf` | `{html,include_answers}`，仅 `ready` 且必要图齐全时允许 |

分析失败后的重新分析通过创建请求附加 `retry_id` 完成；仍需提供原图。报告使用独立的 StudentReport 结构，包含原题逐题状态、个人建议及分层练习，不使用教师班级统计结构。

### 导出约束

前端用 `web/src/worksheetExport.js` 构造独立 HTML，后端用 Chromium 排版为 A4。导出请求上限 32 MiB，生成超时 90 秒；只代理当前案例保存的公开远程插图，禁止浏览器任意网络请求及脚本执行。完成或失败均关闭浏览器，不持久化 PDF。

直接调用 PDF 接口不会自动把案例标为已导出；教师页面在成功下载后按当时的编辑状态处理保存，避免将生成期间新增的改动错误标为已导出。学生版和教师版的答案可见性由独立导出模板组织，不能只改 `include_answers` 就期待任意 HTML 自动隐藏答案。

### 兼容边界

`POST /api/cases/analyze` 保留 1 至 6 图同步分析；`POST /api/run`、`GET /api/class-board` 和 `GET /api/student-questions` 为早期协议。当前 React 上传不使用这些路径，不需要为复现新流程安装旧聊天页面或 Coze 导出工程。

## 修改后如何验证

先运行 Python 回归及前端构建，再按 [验收指南](REPRODUCE.md#自动化验证) 检查受影响流程。模型调用可通过 MockTransport 或模拟 Provider 验证；真实服务连通性、实际识别质量与浏览器/PDF 排版需分别记录，不能互相替代。
