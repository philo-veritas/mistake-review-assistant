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
python manage_accounts.py create admin1 --type admin
```

账号创建、密码重置均交互输入密码，不要把密码作为 shell 参数或写入 `.env`。用户名长度为 3 至 64 位；密码长度为 8 至 256 位。

维护命令按需单独使用：

```bash
python manage_accounts.py reset-password teacher1
python manage_accounts.py disable teacher1
python manage_accounts.py enable teacher1
```

重置密码或禁用会使已有会话失效。`assign-orphans <用户名>` 用于历史无主数据迁移，不是首次复现必需步骤；它会修改数据归属，应先备份并确认整批无主数据确实属于该账号，不能用于把不同人的历史数据随意归到一个人。

### 管理后台

首次通过上面的 `--type admin` 命令创建管理员，然后访问 `/admin` 登录。网页可创建教师／学生账号，查看业务使用情况，并在账号详情的「账号操作」中停用、启用或重置密码。管理员账号本身仍通过 CLI 维护；网页不提供删除账号或改换账号类型。

停用或重置密码会使目标账号的全部登录会话失效。启用后需重新登录；为停用账号重置密码不会自动启用。已经开始的分析、配图或导出请求会继续处理，历史数据保留。维护动作写入 `account_admin_events`，不记录密码。

现有账号表会在认证数据库首次连接时进行事务迁移，扩展管理员类型，保留账号 ID、密码散列和会话关联。生产升级前按现有部署流程备份 SQLite 数据库，CLI 与服务使用相同的绝对 `SQLITE_DB_PATH`。

后台「使用概览」统计教师批量任务和学生作业，按任务创建时间筛选，显示当前处理结果；教师按批次／有效份数统计，学生按作业次数／页数统计。同一任务重试不重复计数；演示、历史兼容接口及无主任务不计入业务用量。默认最近 30 天，UTC+8，单次查询上限 366 天。

「AI 消耗」（`/admin/ai-usage`）按请求发起时间统计模型调用、Token、图片张数及人民币估算费用，可按日期、账号类型、调用类型筛选，并从账号用量或账号详情进入逐次调用记录。此处每次实际尝试单独计数：自动重试和生图兜底共享调用编号，分别保留尝试序号；用户手动重试是一次新调用。学生后台自动配图沿用作业归属。OpenAI 兼容的历史分析入口也计入，Coze 工作流暂未纳入。

记录从本版本首次启动开始，保存在同一 SQLite 的 `ai_usage` 和 `ai_usage_meta` 中，不回填旧日志。仅保存账号／任务编号、模型／渠道、状态、计量和价格快照，不保存提示词、题目、原图、响应内容、凭证或完整服务 URL。服务器中断前尚未结算的记录标记为「中断未结」，费用保持未知。开始记账失败时不发起模型请求；结束记账失败会保留待结记录并写入 `ai_usage.write_failed` 日志，下次服务启动标记中断，已成功的模型结果继续交给业务流程。

费用使用调用时保存的价格版本 `public-cny-2026-11-10`，价格变更后旧记录不重新计价。DeepSeek 官网 `deepseek-flash` 按[公开价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)提供高峰／空闲估算区间；未返回缓存命中数时，区间覆盖全部命中至全部未命中的可能性。火山 `doubao-seedream-5-0-260128` 按[Seedream 5.0 lite 公开价格](https://docs.volcengine.com/docs/ark/model-pricing?lang=zh) 0.22 元／张估算，优先使用上游生成张数，否则使用响应图片数量。TuZi 及未核实渠道／型号标记「未定价」，计量不足标记「未估算」，不作为零费用。汇总同时显示已覆盖及未估算调用数；缓存与推理 Token 不重复累加。价格未扣除赠送额度、折扣或套餐权益，实际费用以供应商账单为准。

接口 `GET /api/admin/ai-usage` 返回汇总、模型拆分、每日记录与分页账号用量；`GET /api/admin/ai-usage/requests` 返回分页调用明细和价格快照。两者共用管理员鉴权、禁缓存，以及 `from`／`to`、`account_id`、`account_type`、`kind`、`page`／`page_size` 查询参数（日期 UTC+8，最多 366 天，每页最多 100 条）。

后台写接口要求同源 `Origin`、`Content-Type: application/json` 和 `X-Requested-With: admin-console`。反向代理须保留原始 `Host` 并正确传递协议；前端自动附加请求头，不需要额外配置 API Key。

回归测试使用独立空库，避免旧测试的匿名兼容路径受本地已有账号影响，例如：

```bash
ADMIN_TEST_DIR=$(mktemp -d)
SQLITE_DB_PATH="$ADMIN_TEST_DIR/app.db" python3.12 -m unittest discover -s tests
npm --prefix web run build
```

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
