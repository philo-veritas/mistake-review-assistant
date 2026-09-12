# AGENTS.md

## 项目概览
**智能错题与分层作业助手**：一个前后端分离的轻量 Web 应用。学生可上传错题图片获取分析与变式练习，老师可批量上传作业图片获取分层教学方案。

- **后端**：Python 3 + FastAPI + httpx，入口 `main.py`
- **前端**：原生 HTML/CSS/JS 单文件（无构建步骤），`index.html`
- **外部服务**：OpenAI 兼容视觉模型（比赛版默认 `https://api.tu-zi.com/v1`）；Coze 仅保留为可选兼容路径
- **数据库**：本地 SQLite，错题持久化到 `wrong_questions` 表，案例保存到 `analysis_cases` 表

## 目录结构
```
.
├── main.py            # FastAPI 后端入口（GET /、POST /api/run 代理、GET /api/class-board）
├── db.py              # SQLite 错题入库 + 班级错题板聚合查询
├── index.html         # 前端单页（角色选择 + 聊天 + 上传 + 班级错题板面板）
├── requirements.txt   # Python 依赖
├── start.sh           # 启动脚本（bash start.sh，从 DEPLOY_RUN_PORT 读端口）
├── .coze              # 沙箱构建/运行配置（勿随意改动）
├── src/storage/database/
│   ├── supabase_client.py  # Supabase 服务端客户端（service_role，自动读取环境变量）
│   └── model.py            # SQLAlchemy ORM 模型（WrongQuestion，schema 真源）
├── DESIGN.md          # 视觉设计规范
└── AGENTS.md          # 本文件
```

## 构建与运行
### 安装依赖
```bash
pip3 install -r requirements.txt
```

### 本地启动
```bash
# 端口必须从环境变量 DEPLOY_RUN_PORT 读取，禁止硬编码
uvicorn main:app --host 0.0.0.0 --port "${DEPLOY_RUN_PORT:-5000}"
```

沙箱环境通过 `.coze` 中的 `[dev]` / `[deploy]` 自动执行上述命令。

## 核心接口
### `GET /`
返回 `index.html`（`text/html; charset=utf-8`，禁缓存）。

### `GET /healthz`
健康检查，返回 `{"status":"ok"}`。

### `POST /api/run`
统一入口，后端**智能路由**：

- **无图片（纯文字对话）** → 透传到上游 `/run`（OpenAI 风格 `messages`，流式）
  - 前端用第一人称在 `messages[0].content` 里声明身份（如"我是一名学生…"），让模型直接进入对应角色，不反问身份。
- **有图片 + role=student** → 调用上游 `/api/student` 错题分析工作流
  - 上游必填：`images: [{url: <dataURL>, file_type:"image"}]`、`subject`、`grade`
  - 返回结构化 `report`，后端 `_format_student_report` 格式化为 Markdown（题目/知识点/错因/学习建议/变式练习）。
- **有图片 + role=teacher** → 调用上游 `/api/teacher` 批量作业分层工作流
  - 上游必填：`homework_images`、`class_name`、`subject`、`grade`、`homework_topic`
  - 返回 `final_report`，后端 `_format_teacher_report(data, image_count)` 格式化为 Markdown（总体数据/薄弱知识点/学生分层 A-B-C/分层作业/教学建议）。三处定制：①**学生人数以上传作业图片数为准**（`image_count=len(file_objs)`，一张作业即一名学生），不用上游 total_students；②**学生分层只显示各层人数、不列姓名**，A/B/C 人数按上游比例用最大余数法（`_split_counts`）换算使总和等于图片数；③**图形类题目自动配图**——`_geo_figure_svg` 按题干关键词（直角/等腰/一般三角形、平行四边形、梯形、正方形、长方形、圆、角）生成内联 SVG 示意图插在题目下方；仅当题目为**选择题**且题干核心涉及图形（`_mentions_shape`）时配图，填空题/解答题不配图，避免误配；DOMPurify 经 `SANITIZE_OPTS`（ADD_TAGS/ADD_ATTR 放行 svg/circle/polygon/text 等）保留图形。
  - **题目完整渲染**：`layered_homework.{A,B,C}.questions[]` 每题含 `question_type`（选择题/填空题/解答题）、`question_content`、`options`（A/B/C/D 数组）、`answer`、`analysis`（解析）、`knowledge_point`、`difficulty`。格式化时逐题输出「题号 · 题型 → 题干 → 选项列表（`- A. ...`，选择题才渲染 options）→ 图形 SVG → 引用块 答案+解析」，不得只输出题干和答案（否则选择题缺 A/B/C/D）。
  - **分层语义统一（教师视角）**：展示固定为 **A 层 · 学有余力**（拓展挑战/综合应用）、**B 层 · 中等水平**（巩固提升/举一反三）、**C 层 · 基础薄弱**（夯实基础/过关练习），输出顺序 A→B→C。上游工作流的 A/B/C 语义可能与教师视角相反（实测上游 A=基础巩固、C=拓展挑战），因此 `_format_teacher_report` 用 `_map_tier_keys` 按各层 `label`/`target_description` 文本经 `_classify_tier` 关键词识别后**重映射**到教师视角的 A/B/C（学生分层人数与分层作业题目同规则），识别不全或冲突时回退为「上游 A↔教师 C、上游 C↔教师 A」的字母反转兜底。学生分层人数仍用 `_split_counts` 校正使三层之和 = 图片数；分层作业题按重映射后的层级归位。

前端请求体：`{ role, messages:[{role:"user",content}], images:[{url,file_type}], meta?:{subject,grade,class_name,homework_topic} }`。
- 图片工作流的 `subject`/`grade` 等缺失时用后端默认值（数学/小学）；`meta` 可覆盖。
- 所有图片分支的最终响应统一包装成 `{messages:[{type:"ai",content:"<格式化文本>"}]}`，前端 `extractContent` 只取 `type==='ai'`，无需区分来源。

**关键坑**：上游 `/run` 对话 agent 的图片工具存在异步实现 bug（703001 awrap_tool_call），直接在 messages 里塞图会 500；图片必须走专用工作流 `/api/student`、`/api/teacher`。

转发时附加头：`Authorization: Bearer sat_F5C...`（可用环境变量 `COZE_RUN_TOKEN` 覆盖）；图片超时 `read=300s`。

### `GET /api/class-board?class_name=...`（教师端班级错题板）
- 按**班级名称**聚合学生已上传的错题，返回三段数据：
  - `overall` 班级整体情况：错题总数、涉及学生数、薄弱知识点数、薄弱知识点 Top（含次数/占比，进度条用）。
  - `students` 学生个人详情：每名学生错题数、薄弱知识点标签、最近错题（题干+知识点+时间），按错题数降序。
  - `top_questions` 班级高频错题：按知识点归并，含出现次数、出错学生数、学生名单、代表性例题，前三名有奖牌配色。
- 无数据或参数缺失时返回 `{empty:true, reason}`，前端渲染空态。
- **数据来源**：学生走 `/api/run`（role=student + 图片 + `meta.class_name`/`meta.student_name`）分析成功后，后端自动调用 `db.insert_wrong_question` 入库 `wrong_questions` 表（题干/知识点/错因/建议/完整报告 md）。
- **打通规则**：学生与老师填写**相同班级名称**即可同步查看；班级/姓名前端用 localStorage 记忆。学生上传图片时若未填班级或姓名会被拦截提示。

### `GET /api/student-questions?class_name=...&student_name=...`（学生完整错题报告）
- 教师在错题板「学生个人详情」点击学生姓名时调用，返回该生全部错题（按时间倒序，上限 100 条）。
- 返回 `{class_name, student_name, total, questions:[{id, subject, grade, question_stem, knowledge_point, error_reason, suggestion, report_md, created_at}]}`；无记录/缺参返回 `{empty:true, reason}`。
- 前端渲染为滑入式报告视图：每题一张卡片（序号 + 知识点标签 + 时间），正文优先用 `report_md` 走 `renderMarkdownInto`（marked + KaTeX + DOMPurify），`report_md` 缺失时用题干/知识点/错因/建议字段拼装；顶部「‹ 返回错题板」回到汇总视图，ESC 优先关闭报告视图。

## 数据层（db.py / Supabase）
- 客户端：`src/storage/database/supabase_client.py` 的 `get_supabase_client()`，使用 **service_role_key**（仅服务端，绕过 RLS）。Supabase 连接信息（URL/key）由沙箱环境变量注入，代码无需硬编码。
- `db.py` 内通过 `_get_client()` 单例取客户端（**禁止**在查询函数里直接 import/调用 `get_supabase_client`），用 `asyncio.to_thread`/线程池包装同步 Supabase 调用，禁止在 async 路由里直接阻塞。
- ORM 模型：`src/storage/database/model.py` 中 `WrongQuestion`（表 `wrong_questions`）。**禁止**用 `generate-models` 覆盖此文件。
- 表已启用 RLS（无 policy，仅服务端 service_role 可访问，前端不直连数据库）。
- `db.py` 用 `asyncio.to_thread` 包装同步 Supabase 调用，禁止在 async 路由里直接阻塞。
- 表字段：class_name / student_name / subject / grade / question_stem / knowledge_point / error_reason / suggestion / report_md / created_at。
- 高频错题按**知识点**归并（题干措辞差异大，按题干归并不可靠），附代表性题干。

## 前端实现要点
- **角色选择弹窗**：进入页面强制弹出，学生（薄荷绿→天青蓝渐变）/老师（暖橙→橘红渐变）两张卡片；切换角色会二次确认并清空对话。
- **班级信息栏（class-bar）**：聊天卡片头部下方一条。学生显示「班级 + 姓名」两个输入框；老师显示「班级」输入框 + 紫色「📋 班级错题板」按钮；师生共用一个「学科」下拉框（数学/语文/英语/物理/化学/生物/科学/政治/历史/地理，默认数学）。输入值按角色存 localStorage（`eq_class_student`/`eq_class_teacher`/`eq_student_name`/`eq_subject_student`/`eq_subject_teacher`）。
- **班级错题板面板（board-overlay）**：教师点「班级错题板」打开弹窗，请求 `GET /api/class-board?class_name=&subject=`（**班级 + 学科都一致才同步**），渲染三段：班级整体情况（统计卡 + 知识点进度条，标题含学科）、学生个人详情（双列卡片网格，移动端单列）、班级高频错题（带奖牌配色的排行榜）。空态/加载态/错误态均有对应 UI。班级名为空会拦截提示。
  - **学生姓名可点击**：学生卡片标题是 `.st-name-link` 按钮（事件委托在 boardBody 上，用 `data-student` 传姓名），点击拉 `GET /api/student-questions?class_name=&student_name=&subject=`（同样按学科过滤）并在弹窗内切到 `.sq-view` 报告视图（boardBody 隐藏）；报告用 `renderMarkdownInto(container, md)` 渲染（复用核心 `renderMarkdownHtml`，与气泡同一套 marked+KaTeX+DOMPurify，库缺失降级纯文本）。返回按钮/ESC 回到汇总视图，重新打开错题板自动复位。
- **消息气泡**：用户靠右（品牌紫 `#7c3aed` 实心白字），AI 靠左（极浅紫 `#f5f3ff` 深字），均 220ms 淡入。
- **上传能力**：
  - 📎 按钮 → 下拉菜单「选择图片（可多选）」「选择文件夹」
  - 多选图片使用 `<input type="file" accept="image/*" multiple>`
  - 文件夹使用 `<input type="file" webkitdirectory directory multiple>`，仅过滤其中的图片文件
  - 额外支持粘贴图片与拖拽上传
- **缩略图条**：64×64 圆角 8px，右上角半透明黑底 `×` 按钮可单张删除。
- **图片压缩（防 Failed to fetch）**：上传前用 canvas 压缩（`fileToCompressedDataURL(file, batch)`）。单图最长边 1600px / JPEG q0.82；**批量作业（pendingImages+新选 >1 张）自动收紧到 1280px / q0.72**，实测 6 份作业请求体压缩约 16 倍（2.5MB→0.15MB）。均白底防透明变黑、GIF 保留原图、压缩后更大则取原图。手机原图 base64 可达数 MB，会被网关切断连接导致浏览器 `Failed to fetch`。
- **发送自动重试**：前端 `/api/run` 请求在「连接中断（Failed to fetch/TypeError）」或「网关 5xx 且尚未消费响应体」时指数退避自动重试（最多 3 次，退避 1.5s×次数），重试时气泡提示进度；4xx 与已开始读取的流式响应不重试。后端 `_call_workflow` 另对上游网络错误/超时/5xx 重试（`WORKFLOW_MAX_ATTEMPTS` 默认 3）。网络最终失败时错误提示引导减少图片数量。
- **自动增高文本域**：最小 38px、最大 120px；Enter 发送，Shift+Enter 换行。
- **响应式**：桌面端卡片最大宽 880px / 80vh；移动端（<640px）铺满全屏、圆角归零。
- **Markdown + LaTeX 渲染**：AI 回复（尤其图片分析报告含大量数学公式）通过 `marked`（Markdown）+ `KaTeX`（LaTeX，支持 `$...$` 行内、`$$...$$`/`\[...\]` 块级）+ `DOMPurify`（XSS 净化）专业渲染。库经 jsDelivr CDN 以 `defer` 引入；流式过程中先用纯文本（避免半成品公式报错/闪烁），内容完整后调用 `renderMarkdown` 重渲染。任一库加载失败自动降级为纯文本，保证内容始终可见。渲染核心抽为 `renderMarkdownHtml(text)`（返回 html 或 null）+ `renderMarkdownInto(container,text)`（供聊天气泡与学生错题报告视图共用）；DOMPurify 使用统一的 `SANITIZE_OPTS`，除 KaTeX 输出外还放行教师作业题的内联几何 SVG（`SVG_TAGS`/`SVG_ATTRS`：svg/polygon/circle/path/text 及 viewBox/points/stroke 等）。
- **一键下载**：每条完整 AI 回复（含变式练习/分层作业/分析报告）底部出现「⬇️ 一键下载」按钮。导出**自渲染 HTML**（`.html`，UTF-8 BOM）而非 `.md`：正文内嵌已渲染好的 KaTeX HTML（分数线/根号等双击即正常显示，不依赖二次渲染），并通过 CDN 引入 KaTeX CSS/字体 + marked/katex 脚本兜底重渲染；底部 `<details>` 折叠区保留 Markdown / LaTeX 原文（`\frac` 等源码可复制）。文件名按内容智能命名（错题分析报告/班级学情分层报告/错题分析与变式练习/分层作业与教学建议）+ 时间戳；渲染结果缓存在 `bubble._renderedBody`，原文缓存在 `bubble._rawMarkdown`。AI 气泡结构为 `.bubble.ai > .ai-content + .ai-actions`：所有文本写入必须走 `setAIText(bubble,text)`（写 `_content`），否则会把操作条按钮一起清空；按钮显隐由 `setDownloadable` 控制，欢迎语/思考中/错误/空回复不显示。

## 代码风格
- Python：使用类型注解、`from __future__ import annotations`；异步 IO；禁止同步阻塞调用。
- 前端：IIFE 隔离作用域，严格模式（`"use strict"`），无第三方 JS 依赖；DOM 操作后统一 `scrollToBottom`。
- 中文文案使用全角标点，代码中字符串、标识符、注释中的标点统一半角。

## 安全与合规
- Bearer Token **仅存在于后端**，绝不下发到前端；前端只调用同源 `/api/run`。
- 图片通过 base64 dataURL 上传，不落地磁盘；不记录用户上传内容日志。
- 严禁在前端代码中硬编码任何鉴权 Token 或外部域名。

## 常见问题
1. **接口返回非 JSON（SSE）怎么处理？**
   前端根据响应头 `Content-Type` 判断：`text/event-stream` 走 `ReadableStream` 按 `\n\n` 分帧解析 `data:` 行；否则按 JSON 解析。后端已原样透传，不需要额外改造。
2. **文件夹上传没反应？**
   浏览器兼容性问题：`webkitdirectory` 在部分浏览器需要用户手势触发（已通过按钮 click 触发）；Safari 支持较晚。
3. **上游返回 502/超时？**
   检查 `COZE_RUN_URL` 可达性、Token 是否过期；`main.py` 中 `UPSTREAM_TIMEOUT.read` 可根据实际模型耗时调整。
4. **图片请求 `Failed to fetch`？**
   根因多为大图 base64 请求体超限被网关中断或上游超时。前端已在上传前 canvas 压缩（最长边 1600px / JPEG q0.82）；后端 `_call_workflow` 对网络错误、网关 5xx、超时、JSON 解析失败自动重试（`WORKFLOW_MAX_ATTEMPTS`，默认 3 次，退避 1.5s×次数），4xx 业务错误不重试。若仍失败提示减少一次上传的图片数量。
