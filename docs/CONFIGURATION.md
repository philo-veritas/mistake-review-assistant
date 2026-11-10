# 配置参考

本文以当前仓库实现为准。首次运行见 [复现指南](REPRODUCE.md)，示例文件为 [`.env.example`](../.env.example)。

## 配置在哪里生效

| 入口 | 配置读取方式 |
| --- | --- |
| FastAPI `main.py` | 导入时加载项目根目录 `.env`，已有进程环境变量优先；更改后重启 |
| 模型 Provider | 也会加载根目录 `.env`，不会覆盖已有环境变量 |
| `start.sh` | 从 shell 读取 `DEPLOY_RUN_PORT`、`PYTHON_BIN`，不会先加载 `.env` |
| `manage_accounts.py` | 不加载 `.env`；从环境变量读取数据库路径，否则使用相对路径 `data/app.db` |
| Vite | 从根目录加载对应模式的环境文件及进程环境，进程里的代理设置优先 |
| 仓库 `compose.yaml` | `.env` 用于 Compose 替换及容器环境注入，另将容器数据库固定为 `/app/data/app.db` |

从项目根目录执行本地命令，账号 CLI 和服务显式使用同一个绝对 `SQLITE_DB_PATH`，可以避免相对路径或读取时机造成两份数据库。更换数据库路径意味着切换整套账号、会话与作业数据。

## 运行与账号

| 变量 | 未配置时的值 | 用途 |
| --- | --- | --- |
| `DEPLOY_RUN_PORT` | `start.sh` 为 `5000`；仓库 Compose 为 `8767` | 后端监听端口；本地启动通过 shell 传入 |
| `PYTHON_BIN` | `python3`，缺 Uvicorn 时尝试 `python3.12` | `start.sh` 使用的解释器，建议指定 `.venv/bin/python` |
| `SQLITE_DB_PATH` | `data/app.db` | SQLite 文件；自动创建父目录及表 |
| `AUTH_SESSION_DAYS` | `14` | 会话有效天数，填写正整数 |
| `AUTH_COOKIE_NAME` | `mistake_session` | 会话 Cookie 名称 |
| `AUTH_COOKIE_SECURE` | `1` | HTTPS 请求使用 Secure Cookie；本地 HTTP 会自动省略 Secure 标志 |
| `VITE_API_TARGET` | `http://127.0.0.1:<DEPLOY_RUN_PORT 或 5000>` | 开发服务器的 `/api`、`/healthz` 代理目标；生产前端使用同源相对地址 |

本地命令示例（先激活虚拟环境）：

```bash
export SQLITE_DB_PATH="$PWD/data/app.db"
python manage_accounts.py list
python manage_accounts.py create teacher1 --type teacher
python manage_accounts.py create student1 --type student
```

账号创建、密码重置均交互输入密码，不要把密码作为 shell 参数或写入 `.env`。用户名长度为 3 至 64 位；密码长度为 8 至 256 位。

维护命令按需单独使用：

```bash
python manage_accounts.py reset-password teacher1
python manage_accounts.py disable teacher1
python manage_accounts.py enable teacher1
```

重置密码或禁用会使已有会话失效。`assign-orphans <用户名>` 用于历史无主数据迁移，不是首次复现必需步骤；它会修改数据归属，应先备份并确认整批无主数据确实属于该账号，不能用于把不同人的历史数据随意归到一个人。

## 分析与图片服务

| 变量 | 未配置时的值 | 说明 |
| --- | --- | --- |
| `AI_PROVIDER` | `openai` | `.env.example` 显式选 `deepseek`；`coze` 仅用于早期兼容入口 |
| `DEEPSEEK_API_KEY` | 空 | `deepseek` 分析凭证 |
| `TUZI_API_KEY` | 空 | TuZi 分析及主图片服务凭证 |
| `OPENAI_API_KEY` | 空 | 未提供 TuZi Key 时的兼容替代；通常只配置 `TUZI_API_KEY` 即可 |
| `TUZI_API_BASE` | `https://api.tu-zi.com/v1` | TuZi/OpenAI 兼容接口根地址 |
| `OPENAI_ANALYSIS_MODEL` | `deepseek-v4.1-flash` | 仅兼容分析分支读取，DeepSeek 官网分支忽略它 |
| `OPENAI_CHAT_URL` | `<TUZI_API_BASE>/chat/completions` | 覆盖兼容分析的完整 URL；官网分支忽略它 |
| `OPENAI_IMAGE_MODEL` | `gpt-image-2.5` | 主插图模型，与分析模型分开 |
| `OPENAI_IMAGE_URL` | `<TUZI_API_BASE>/images/generations` | 主图片服务完整 URL |
| `VOLCENGINE_API_KEY` | 空 | 可选 Seedream 图片兜底凭证 |
| `OPENAI_TIMEOUT_SECONDS` | `120` | 分析及图片请求的 httpx 超时参数；重试或兜底会增加总等待时间，并非整个作业的截止时间 |
| `DEMO_FALLBACK_ENABLED` | `1` | 仅旧同步分析入口可返回明确标记的演示兜底；教师批量和学生作业不使用 |

代码在 `AI_PROVIDER=deepseek` 时固定请求 `https://api.deepseek.com/chat/completions`、模型 `deepseek-flash`。图片仍使用 TuZi；主图片服务失败且配置了火山凭证时，尝试一次 `doubao-seedream-5-0-260128`。这些名称描述仓库的当前请求参数，不是对上游服务持续可用性的保证。

三种常用配置方式：

| 目标 | 配置 |
| --- | --- |
| 只验证教师演示、审核和无图 PDF | 模型 Key 留空，登录后点击“载入演示案例” |
| DeepSeek 分析，TuZi 配图 | `AI_PROVIDER=deepseek`，分别填写 `DEEPSEEK_API_KEY` 和 `TUZI_API_KEY` |
| 兼容接口分析及配图 | `AI_PROVIDER=openai`，填写 `TUZI_API_KEY`，确认服务实际支持所设的分析和图片模型 |

仅配置分析 Key 可以完成不需插图的教师流程。学生练习可能自动要求图示，没有图片服务时可能停留在 `illustration_failed`，必要图片未齐不能导出。不要把 DeepSeek Key 填入 TuZi Key 字段，也不要为了修复分析故障而随意把凭证发送到不相关的自定义地址。

分析请求仅对网络中断、超时或 HTTP 500/502/503/504 自动重试一次，间隔 1.5 秒；鉴权、额度/限流和结构校验失败不自动重试。图片主服务和兜底各最多请求一次。详见 [日志与故障排查](../README.md#排查分析失败)。

历史 Coze 兼容入口还读取 `COZE_RUN_BASE`、`COZE_RUN_TOKEN`、`WORKFLOW_MAX_ATTEMPTS`（默认 `3`）。当前 React 教师批量及学生单次作业不通过该工作流；新复现环境不需要 Coze、Supabase 或 `src/storage/database/` 的历史依赖。

## 配置后如何确认

1. 用 `python manage_accounts.py list` 检查当前数据库的账号；不要打印 `.env` 来排错。
2. 启动后检查 `/healthz`，分别验证教师和学生登录。
3. 先载入演示案例，验证保存和无图 PDF。
4. 需要真实分析时，用 [合成样例](examples/README.md) 完成一次分析，按参考答案核对结果；上游错误通过 `logs/app.log` 中的错误类型定位。

修改模型配置后重启进程，不能只刷新页面。后台正在分析或配图时不要主动重启；中断任务启动后会恢复为可重试失败状态，原图需要用户重新提供。
