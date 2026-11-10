# 通用部署指南

本指南用于在自己的机器运行项目。它不依赖作者的服务器、域名、SSH 别名或 Docker 网络。直接 Python 运行见 [复现指南](REPRODUCE.md)；以下是独立 Docker 路径。

仓库的 `compose.yaml` 是已有服务器的配置：它依赖外部网络 `top-maker-deploy_wondertok`，且不发布主机端口。新机器不要把 `docker compose up` 当成通用启动命令。[`deploy/README.md`](../deploy/README.md) 仅用于该服务器的维护。

## 一、构建

构建机需要 Docker、Node.js 22.12+ 和 npm。当前 Dockerfile 直接复制 `web/dist`，不会在镜像内构建前端，必须先执行：

```bash
npm --prefix web ci
npm --prefix web run build
docker build -t mistake-review-assistant:reproduce .
```

预期镜像构建成功。镜像包含 Python 运行环境、Chromium、中文及数学字体；运行机不再需要 Node.js。`.dockerignore` 只放行运行时文件，不复制 `.env`、数据库或日志。

首次准备 `.env`，按 [配置参考](CONFIGURATION.md) 填写自己的模型 Key；只做演示可留空：

```bash
test -f .env || cp .env.example .env
chmod 600 .env
```

## 二、创建持久化卷并启动

下面使用两个独立命名卷，避免新机器 bind mount 目录所有者与镜像用户 UID `10001` 不一致。第一次初始化时给运行用户设置写权限：

```bash
docker volume create mistake-review-repro-data
docker volume create mistake-review-repro-logs
docker run --rm --user 0 \
  --mount source=mistake-review-repro-data,target=/app/data \
  --mount source=mistake-review-repro-logs,target=/app/logs \
  mistake-review-assistant:reproduce \
  chown 10001:10001 /app/data /app/logs
```

启动单进程服务，默认只向本机开放端口：

```bash
docker run -d --name mistake-review-repro --init \
  --restart unless-stopped \
  --env-file .env \
  -e DEPLOY_RUN_PORT=8767 \
  -e SQLITE_DB_PATH=/app/data/app.db \
  -p 127.0.0.1:8767:8767 \
  --mount source=mistake-review-repro-data,target=/app/data \
  --mount source=mistake-review-repro-logs,target=/app/logs \
  --memory=1536m --cpus=1.5 --shm-size=256m \
  --cap-drop=ALL --security-opt=no-new-privileges:true \
  --log-opt max-size=10m --log-opt max-file=3 \
  mistake-review-assistant:reproduce
```

这里的端口是部署示例，服务实际仍读取 `DEPLOY_RUN_PORT`。如本机 8767 已占用，可只把映射左侧改为 `127.0.0.1:8768:8767`，随后访问本机 8768；如改容器内端口，需同步修改环境变量与映射右侧。资源限制沿用仓库部署配置，不是压测容量承诺。

不要增加 Uvicorn worker 或把多个应用容器挂到同一数据库来扩容，当前任务和 PDF 并发保护是进程内锁。

## 三、创建账号并验收

```bash
docker exec -it mistake-review-repro python manage_accounts.py create teacher1 --type teacher
docker exec -it mistake-review-repro python manage_accounts.py create student1 --type student
docker exec mistake-review-repro python manage_accounts.py list
curl --fail http://127.0.0.1:8767/healthz
docker logs --tail=100 mistake-review-repro
```

在容器里创建账号，可确保账号命令使用容器的数据库环境和挂载卷。密码交互式输入，不放入镜像或命令参数。

访问 `/teacher` 和 `/student`。按 [演示验收](REPRODUCE.md#五无需模型凭证的演示验收) 检查登录、演示案例、修改保存及两版 PDF，再按需要使用合成样例验证真实模型。

修改 `.env` 后需要用同样参数重新创建容器，`docker restart` 不会重新读取 `--env-file`。重建时继续挂载原来的数据和日志卷。

## 四、公开访问

仅本机复现无需域名或证书。向他人开放时，在应用前配置自己的 HTTPS 反向代理，保留 `AUTH_COOKIE_SECURE=1`，并配置正确的 Host、转发协议和可信代理来源；登录后检查 Cookie 与两端权限。

反向代理需满足这些应用边界：

- 上传及 PDF 请求体上限至少覆盖后端的 32 MiB；图片分析仍由后端限制为 10 MiB。
- 模型及导出请求可能持续较久，配置足够的上游读取超时；参考已有部署的 360 秒，并结合实际服务验证。
- 关闭作业上传的请求缓冲，避免代理将原图写入临时文件。应用本身不落原图，不能自动保证其他代理也不落盘。
- 转发 `/api`、`/healthz`、`/assets` 和页面入口到同一应用服务。

已有 Nginx 配置可作结构参考，但应替换域名、证书路径、网络和上游地址；不要把特定服务器的配置原样装到别人的机器上。

## 五、备份与恢复

数据卷保存账号、会话、教师案例、批量结果及学生报告；日志卷用于诊断。运行中的 SQLite 可能使用 WAL，不能只复制 `app.db` 文件并假定备份完整。可以使用 SQLite 在线备份 API；以下命令在容器里创建一份新备份，文件已存在时拒绝覆盖：

```bash
docker exec -i mistake-review-repro python - <<'PY'
import os
import sqlite3
from pathlib import Path

target = Path('/app/data/reproduce-backup.db')
if target.exists():
    raise SystemExit('备份已存在，请换一个新文件名。')
source = sqlite3.connect(os.environ['SQLITE_DB_PATH'])
destination = sqlite3.connect(target)
try:
    source.backup(destination)
    print(destination.execute('PRAGMA integrity_check').fetchone()[0])
finally:
    destination.close()
    source.close()
PY
```

预期输出 `ok`。把备份复制到受控位置，并用独立数据库/卷启动验证账号和报告后，才把它当作有效恢复点。备份含学习数据和账号信息，不附在公开源码交付中。

恢复时停止应用，保留原数据卷，优先将备份恢复到一个新卷，设置 UID `10001` 写权限，再使用对应版本镜像启动检查；不要把备份覆盖到正在写入的数据库，也不要混用旧的 `-wal`、`-shm` 文件。验收完成后再切换访问入口。

## 六、更新与回退

更新前记录当前镜像 ID、代码版本和数据库备份。为新版本使用独立镜像标签，重新构建前端及镜像，停止旧应用后用新镜像与原卷创建容器，验证健康检查、登录、案例读取和 PDF。

如果失败，先停止新应用。代码可以切回旧镜像，但数据库结构不保证向后兼容；必要时在新卷恢复更新前备份，再用旧镜像启动。不要删除原数据卷来“重新部署”。

本轮文档核验未在新的 Linux 服务器上执行这些 Docker、代理和恢复步骤，实际部署仍需按本文验收，不引用历史服务器成功记录代替。
