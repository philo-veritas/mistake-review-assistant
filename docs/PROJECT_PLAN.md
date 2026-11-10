# 智能错题与分层作业助手：比赛版总体规划

本文保留比赛版最初规划，不作为部署或验收说明。其中 TypeScript、复测反馈、无独立账号、浏览器打印等描述属于当时的方案，不代表当前实现。当前入口、账号、PDF 导出与复现步骤见 [README](../README.md) 和 [复现与验收指南](REPRODUCE.md)；用户系统及学生端实施状态见 [后续开发规划](FUTURE_PLAN.md)。

## 1. 项目定位

本项目面向教师智能体大赛，核心目标不是建设一个完整的教务 SaaS，而是展示一条可信、完整、可操作的教师工作流：

```text
上传作业 → AI 分析 → 教师审核 → 生成分层材料 → 学生预览 / 打印导出 → 复测反馈
```

产品要让评审和真实教师看到三件事：

1. AI 能从一组作业中识别班级共性问题，而不是只回答单道题。
2. 教师可以审核、修改和控制 AI 结果，而不是被动接受黑箱输出。
3. 分析结果能直接变成可交付的教学材料，并形成后续复测闭环。

比赛优先于生产化。系统按 1 到 3 名用户、单台两核 4G 服务器、低并发和可控演示设计。后续如果验证了真实使用价值，再逐步增加账号、权限、异步任务和更复杂的数据模型。

## 2. 比赛版核心场景

### 教师主流程

教师进入工作台后加载演示案例或上传一组作业图片：

1. 选择班级、学科、年级和作业主题。
2. 上传多份作业，浏览器先压缩图片。
3. AI 识别题目、错误答案、知识点和错因。
4. 系统生成班级学情总览和 A/B/C 分层作业。
5. 教师逐题审核，可以修改题干、选项、答案、解析、知识点和难度。
6. 教师批准材料，查看学生版和教师答案版预览。
7. 下载 HTML，使用浏览器打印为 PDF，或直接打印。
8. 录入或模拟复测结果，查看知识点掌握变化。

### 学生视图

比赛版不单独建设完整学生账号体系。教师在工作台中点击“学生视图预览”，查看学生最终收到的作业、提示和错题讲解。这样既能展示闭环，又能避免登录、权限和多端同步带来的部署成本。

### 演示降级

系统内置一套脱敏演示案例。上游 AI 或图像服务不可用时，可以直接加载演示数据，继续完成审核、预览、导出和复测展示。页面清楚标注“演示数据”，避免把静态结果误认为实时分析。

## 3. 技术决策

仓库中的 `src/storage/database/` 是 Coze 导出时留下的历史兼容代码，比赛运行路径不导入该目录；当前数据访问统一走根目录的 `db.py` 与 `case_store.py`，依赖也不再包含 Supabase、SQLAlchemy 或 Coze SDK。

### 推荐技术栈

```text
前端：React + TypeScript + Vite（比赛首版直接采用教师工作台）
后端：Python 3.12 + FastAPI
数据库：SQLite
AI 工作流：OpenAI Provider（Coze 仅兼容）
图像增强：OpenAI Image API，可选调用
公式和内容渲染：Markdown + KaTeX + DOMPurify
图形：程序生成 SVG
导出：HTML + print CSS，浏览器打印为 PDF
部署：一个 Uvicorn 进程，由 FastAPI 提供 API 和静态前端文件
```

### 为什么保留 Python 后端

当前后端已经是 FastAPI，AI 工作流代理、超时、重试和数据提取逻辑可以继续复用。后续如增加 OCR、图像处理、题目校验或统计分析，Python 生态更合适。

两核 4G 服务器上，Node.js 不会明显改善此项目的实际性能。主要耗时发生在外部 AI 服务，服务器主要执行 JSON 处理、文件读写和网络等待。改用 JavaScript 后端会增加迁移成本，但不会改善比赛展示效果。

### 为什么使用 React + Vite

React 的价值在于管理界面复杂度，而不是运行时性能。当前单文件页面已经同时包含聊天、上传、错题板、报告、公式渲染和下载逻辑；加入审核、改题、预览和导出后，继续堆在单文件中会增加维护风险。

Vite SPA 足够满足比赛需求，不需要 Next.js 的 SEO、服务端渲染或复杂路由能力。构建后的静态文件由 FastAPI 提供，服务器运行时不需要 Node.js。

### 为什么使用 SQLite

比赛数据量和并发很小，SQLite 不需要额外容器、初始化脚本或连接服务，适合单机演示。数据库只保存结构化结果和审核状态，不保存大段 Base64 图片。

建议启用：

```sql
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;
```

每次数据库操作打开并关闭连接，避免在异步请求之间共享 SQLite 连接。若部署机器重启会丢失本地文件，则以演示数据作为兜底；后续生产化再迁移到托管数据库。

## 4. 系统架构

```text
浏览器
  ├─ React 教师工作台
  ├─ 浏览器压缩图片
  ├─ 学生视图预览
  └─ HTML 打印 / 下载
          │
          ▼
单台服务器：FastAPI + SQLite
  ├─ 案例与审核 API
  ├─ AI Provider（默认 OpenAI）
  ├─ Coze 兼容代理（可选）
  ├─ 可选 OpenAI 图像 API 代理
  ├─ 结构化结果校验
  └─ 静态前端文件
          │
          ├─ OpenAI：识别、错因分析、分层作业
          ├─ Coze（可选）：兼容旧工作流
          └─ OpenAI Image API：可选插图和封面
```

后端使用 Provider 适配边界：

```text
providers/
  openai_provider.py
  coze_provider.py（可选兼容）
  openai_image_provider.py
  renderer.py
```

前端和业务数据不直接依赖某个供应商。比赛版默认使用 OpenAI Provider；设置 `AI_PROVIDER=coze` 时才启用旧工作流兼容路径。图像生成只是可选增强，失败时使用本地素材或不显示插图。

## 5. 内容数据和接口边界

AI 的唯一真源是结构化 JSON，Markdown 和图片都属于渲染结果。模型输出先经过 Pydantic 校验，再进入审核工作台。

### 核心题目结构

```python
class GeneratedQuestion(BaseModel):
    question_type: Literal["选择题", "填空题", "解答题"]
    question_content: str
    options: list[str] = []
    answer: str
    analysis: str
    knowledge_point: str
    difficulty: int
```

### 比赛版数据表

```text
analysis_cases
- id
- class_name
- subject
- grade
- homework_topic
- source_mode: live | demo
- report_json
- report_markdown
- status: analyzing | reviewing | approved | exported
- created_at

worksheet_items
- id
- case_id
- tier: A | B | C
- question_json
- teacher_edited
- approved
- created_at

review_results
- id
- case_id
- knowledge_point
- before_score
- after_score
- note
- created_at
```

比赛版不建立学生表、班级表、账号表、图片资源表和复杂操作日志表。学生信息、错题集合和原始分析结果可暂时保存在案例 JSON 中。每道分层题目独立保存，便于审核和导出。

### 最小接口

```text
POST /api/cases/demo              加载演示案例
POST /api/cases/analyze           上传作业并启动分析
GET  /api/cases/{id}              获取案例和审核数据
PATCH /api/items/{id}             修改或审核单题
POST /api/items/{id}/regenerate   重新生成单题
POST /api/cases/{id}/approve      批量批准案例
GET  /api/cases/{id}/export       获取学生版 / 教师版 HTML
POST /api/cases/{id}/review       保存复测结果
```

旧的 `/api/run` 可作为内部调试或兼容入口，但比赛工作台不依赖聊天消息承载完整业务状态。

### AI Provider 策略

产品业务层只依赖内部 `AnalysisProvider` 接口。比赛版默认使用 OpenAI 兼容 Provider，默认上游为兔子 API：`https://api.tu-zi.com/v1`。通过 `TUZI_API_KEY`、`OPENAI_ANALYSIS_MODEL` 配置；设置 `OPENAI_CHAT_URL` 可切换到其他兼容站点，设置 `AI_PROVIDER=coze` 时才启用旧工作流兼容路径。

比赛首版模型使用 `deepseek-v4.1-flash`，通过兔子 API 提供视觉错题识别和作业分析。图片生成使用独立的 `OPENAI_IMAGE_MODEL=gpt-image-2.5`，只用于情境插图、封面或复习卡配图，不参与题干、数字、公式和答案识别。

## 6. UI / UX 设计方向

### 设计主题：Editorial Classroom

整体像“教师备课本 + 教学控制台”，强调清晰、可审核和可打印，而不是聊天机器人或营销首页。

设计关键词：

- 编辑式
- 纸张与批注
- 克制、可信
- 高信息密度但可扫描
- AI 结果可追溯、可修改

### 页面结构

首屏直接进入教师工作台，不先弹角色选择：

```text
顶部：产品名 / 当前案例 / 流程状态 / 演示数据标识
左栏：案例列表、班级、学科、历史记录
中栏：班级学情、薄弱知识点、错因证据
右栏：A/B/C 分层题目审核与学生预览
底部：导出、打印、复测
```

聊天能力保留为“询问 AI”侧边抽屉，用于追问某个知识点或请求修改建议，不占据主界面。

### 视觉规范

推荐的颜色基础：

```css
:root {
  --canvas: #eef1f3;
  --surface: #ffffff;
  --ink: #17212b;
  --muted: #687580;
  --line: #d9e0e5;
  --blue: #315bd6;
  --coral: #df725c;
  --mint: #4f9b83;
  --gold: #c6962e;
}
```

- 冷白和浅灰作为画布，减少大面积紫色渐变。
- 深墨蓝作为主文字和导航，传达可信度。
- 蓝色表示选中、AI 分析和主要操作。
- 珊瑚橙表示需要教师关注或待审核。
- 青绿色表示通过、掌握和完成。
- 金黄色表示高频知识点和重点提示。
- 卡片圆角控制在 6 到 8px，少用漂浮的大圆角容器。
- 标题使用 `Noto Serif SC`，正文使用 `Noto Sans SC`，数字和状态使用 `IBM Plex Mono`。
- 使用编号、细线、批注、状态标签和进度线表达教学流程。
- 使用 Lucide 图标，避免依赖 emoji 作为主要导航图标。

现有 `DESIGN.md` 可以作为历史参考；实现 UI 重构时应按本节方向重写，而不是继续扩大紫色渐变聊天卡片。

## 7. GPT Image 使用边界

当前 OpenAI 官方图像文档使用 `gpt-image-2.5-sunburst` 和 `gpt-image-2.5-flare`。图像模型适合生成插图和视觉素材，不适合作为数学题干、选项、数字、公式和答案的唯一载体。官方文档也提示精确文字和布局仍可能出现问题。

比赛版使用方式：

```text
结构化题目 JSON
  ├─ HTML：可编辑、可搜索
  ├─ KaTeX：精确公式
  ├─ SVG：精确几何图
  └─ GPT Image：可选情境插图、封面、复习卡视觉素材
```

图像生成默认关闭或按需单张生成，使用较低质量和适中尺寸，并缓存结果。比赛现场预置本地插图，确保图像 API 延迟或失败不影响主流程。

## 8. 两核 4G 性能边界

服务器只负责网页、数据和请求编排，模型推理由外部服务完成。比赛版使用一个 Uvicorn worker，不开启 reload：

```bash
python3 -m uvicorn main:app \
  --host 0.0.0.0 \
  --port "${DEPLOY_RUN_PORT:-5000}" \
  --workers 1 \
  --timeout-keep-alive 15
```

建议限制：

```text
同时运行的图片分析任务：最多 2 个
单次上传图片：最多 6 张
单次请求体：建议不超过 20 MB
浏览器压缩：单图最长边 1600px；批量最长边 1280px
图像生成：单次最多 1 张，按需调用
```

使用 `asyncio.Semaphore(2)` 限制图片工作流并发。超过限制时显示明确的排队或稍候提示，不引入 Redis 和复杂任务队列。长耗时请求主要在等待外部服务，不会持续占满 CPU。

## 9. 账号和安全边界

比赛版不建设完整账号体系，默认以演示身份进入工作台。若赛事明确要求登录，再增加服务端硬编码演示账号：

```python
DEMO_USERS = {
    "teacher": {"password": "...", "role": "teacher"},
    "student": {"password": "...", "role": "student"},
}
```

密码通过环境变量注入，不能写进前端。AI API 凭证只存在服务器环境变量：

```bash
COZE_RUN_TOKEN=...
OPENAI_API_KEY=...
```

未配置凭证时，服务应在启动检查或调用时给出明确提示。代码中不保留默认 Bearer Token，不把外部服务域名和鉴权信息下发给浏览器。

## 10. 实施阶段

### 第一阶段：稳定基础链路

- SQLite 替代 Supabase。
- 增加演示数据和重置演示功能。
- 处理分析失败、保存失败和网络重试状态。
- 保留失败上传内容，确保可以真正重试。
- 把 AI 结果统一转换为结构化 JSON。

### 第二阶段：教师工作台

- React + TypeScript + Vite 页面骨架。
- 案例列表、学情总览和薄弱知识点视图。
- A/B/C 分层作业审核面板。
- 单题编辑、单题重新生成和审核状态。

### 第三阶段：交付材料

- 学生版预览。
- 教师答案版预览。
- HTML 打印版和浏览器 PDF 导出。
- Markdown 原文保留为备份和复制格式。

### 第四阶段：演示增强

- 复测结果和前后掌握度对比。
- GPT Image 可选插图。
- 本地演示素材和外部服务失败兜底。
- Playwright 端到端演示测试。

## 11. 比赛验收标准

### 功能

- 能在 3 分钟内从演示案例进入教师工作台。
- 能完成上传、分析、审核、预览和导出完整链路。
- 每道题有题型、题干、选项、答案、解析、知识点和难度。
- 教师改题后，学生版和答案版内容同步更新。
- 图形题和数学公式可正确显示。
- AI 服务失败时仍能使用演示数据完成展示。

### 展示

- 首屏直接体现教师问题和 AI 解决结果。
- 能清楚展示“识别共性问题 → 分层 → 教师把关 → 形成材料”。
- AI 生成结果有证据、状态和可编辑入口。
- 导出的材料适合打印或直接发给学生。

### 资源

- 两核 4G 单机稳定运行。
- 不依赖 MySQL、Redis、Celery 或多个常驻服务。
- 真实演示控制在 1 到 3 个并发用户。
- 单次图片任务和图像生成有数量、大小和并发限制。

## 12. 后续生产化方向

只有在比赛版验证教师愿意持续使用后，再考虑：

- Supabase Auth 或其他正式身份体系。
- 学生、班级、作业、题目和版本的独立数据表。
- 对象存储和图片资源管理。
- Redis + Arq 任务队列。
- 多教师权限、审计和数据删除。
- 更完整的复测、掌握度和教学效果统计。

生产化迁移应保持前端工作流和结构化题目契约不变，替换的是数据存储、任务调度和权限实现。

## 13. 关键决策摘要

```text
后端：保留 Python FastAPI
前端：迁移 React + TypeScript + Vite
数据库：比赛版 SQLite
主界面：教师工作台，不是聊天首页
内容真源：结构化 JSON
数学题图片：HTML + KaTeX + SVG 精确生成
GPT Image：可选视觉增强，不承载关键题目文字
账号：默认演示身份，必要时增加极简硬编码账号
部署：单台两核 4G、一个 Uvicorn 进程
兜底：演示数据、本地插图、失败可重试
```
