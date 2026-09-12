# 智能错题与分层作业助手

面向教师智能体比赛的轻量工作台：上传作业图片，查看学情分析，逐题审核 A/B/C 分层练习，按需生成情境插图，再导出学生版或教师版 HTML 作业。

前端使用 React + Vite，后端使用 Python 3.12 + FastAPI，案例与审核结果保存在本地 SQLite。模型通过后端调用 OpenAI 兼容 API。生产部署只需一个 Python 服务，前端构建后由 FastAPI 提供静态文件。

## 启动

开发和构建需要 Python 3.12、Node.js 22.12+ 与 npm。在项目根目录执行：

```bash
python3.12 -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
DEPLOY_RUN_PORT=8767 bash ./start.sh
```

打开 <http://127.0.0.1:8767>。端口由 `DEPLOY_RUN_PORT` 指定，未设置时默认使用 5000。如果端口已被其他程序占用，换用一个空闲端口。

`start.sh` 在缺少 `web/dist/index.html` 时会安装前端依赖并构建；已有构建产物时直接启动 Python。修改前端源码后需重新执行 `npm --prefix web run build`。

模型凭证在项目根目录 `.env` 中配置，可参考 `.env.example`：

| 变量 | 用途 |
| --- | --- |
| `TUZI_API_KEY` | 模型服务凭证，仅后端读取 |
| `TUZI_API_BASE` | OpenAI 兼容 API 根地址 |
| `OPENAI_ANALYSIS_MODEL` | 图片分析模型，默认 `deepseek-v4.1-flash` |
| `OPENAI_IMAGE_MODEL` | 可选插图模型，默认 `gpt-image-2.5` |
| `DEMO_FALLBACK_ENABLED` | 设为 `1` 时，分析失败可返回明确标记的演示案例 |
| `SQLITE_DB_PATH` | SQLite 路径，默认 `data/app.db` |

不调用模型也可以创建演示案例，检查审核与导出流程。演示数据与真实模型分析结果会显示不同来源标识。

## 开发模式

分别在两个终端启动后端和 Vite：

```bash
DEPLOY_RUN_PORT=8767 bash ./start.sh
```

```bash
DEPLOY_RUN_PORT=8767 npm --prefix web run dev
```

使用 Vite 输出的地址访问前端，通常是 <http://localhost:5173>。Vite 将 `/api` 和 `/healthz` 代理到 `DEPLOY_RUN_PORT` 对应的后端；自定义后端地址可通过 `VITE_API_TARGET` 指定。所有模型请求仍经过后端，前端不持有 API Key。

## 当前流程

1. 新建分析并上传作业，填写班级、学科与年级。作业主题可选填，留空时从上传作业中自动提取；手动填写时以填写内容为准。也可使用演示案例。
2. 查看班级概览、薄弱知识点和教学建议。
3. 在 A 层（学有余力）、B 层（中等水平）、C 层（基础薄弱）间切换。审核进度显示各层题目总数、已审核数与待审核数，题目导航显示每题状态。
4. 编辑题干、选项、答案、解析、知识点和难度，保存并通过审核。编辑已审核的题目后，该题重新进入待审核状态。
5. 按需生成、重新生成或移除情境插图。同一页面内切换层级、题目或案例时，生成任务状态按题目保留。
6. 预览并下载 HTML。学生版不含答案和解析，教师版包含；两版都按 A/B/C 层组织。插图保持原比例并限制显示与打印尺寸，避免挤占题目版面。

当前前端是教师审核工作台，没有独立的学生账号和学生门户。后端仍保留早期错题分析与班级错题板接口，相关数据与教师分析案例分别存储。

## 部署与数据

对 2 核 4 GB、1 至 3 名演示用户，采用单个 Uvicorn 进程和本地 SQLite 即可；主要模型计算在外部服务完成。可在开发机完成前端构建，将 `web/dist` 随后端一起部署，服务器运行时不需要 Node.js，也不需要 MySQL、Supabase 或常驻 Vite 服务。

`data/app.db` 保存案例、题目审核状态及历史错题记录，重部署时保留该目录。上传作业图片通过 data URL 发送，不保存原图文件；生成插图的 URL 或 data URL 随案例保存。`.env`、数据库、`node_modules` 与构建产物均不提交到 Git。

## 验证

```bash
python3.12 -m unittest discover -s tests
npm --prefix web run build
```

交互变更还需在浏览器检查层级切换、审核计数、生成中的状态保持，以及桌面和移动端导出预览。
