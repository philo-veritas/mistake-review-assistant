# 新加坡服务器部署

本文记录特定服务器及已有 Nginx 网络的运维方式，以下域名、SSH 别名、目录与网络名均不是复现前提。首次部署到自己的机器请使用 [通用部署指南](../docs/DEPLOYMENT.md)。下方“首次上线验证”为历史记录，当前版本验证见 [复现指南](../docs/REPRODUCE.md#本次文档核验记录)。

- SSH：`aliyun-singapore`（`43.98.185.187`）。
- 网站：`https://homework.philoveritas.com`，DNS 使用 A 记录、仅 DNS。
- 程序目录：`/opt/mistake-review-assistant`。
- 应用容器：`mistake-review-app`，只加入现有 Docker 网络 `top-maker-deploy_wondertok`，不向主机发布端口。
- 入口：现有 `wondertok-nginx` 容器中的新域名配置。原有两个网站配置保留。
- 数据：程序目录内的 `data/` 和 `logs/` 挂载到容器；首次部署使用空数据库。
- 资源：应用容器最多 1.5 核、1536 MiB，单 Uvicorn worker；PDF 浏览器按需启动。

Nginx 为新站单独压缩 `text/javascript` 等资源，并为模型请求设置 360 秒的上游读取超时。上传请求关闭代理缓冲，避免作业图片被 Nginx 写入临时文件；后端继续按原有限制校验图片大小。

## 构建与更新

前端在开发机运行 `npm --prefix web run build`，将运行时代码、`web/dist`、`Dockerfile`、`.dockerignore`、`compose.yaml` 和 `deploy/` 同步到程序目录。Docker 构建只接收白名单中的运行时文件，不包含 `.env`、本地数据库、日志或旧 Coze 导出目录。

模型配置通过程序目录内权限为 `600` 的 `.env` 提供，不放进镜像。首次部署创建 `data`、`logs` 目录，并将所有者设为 `10001:10001`。在服务器程序目录执行：

```bash
docker compose build
docker compose up -d --wait
docker compose ps
docker compose logs --tail=100 workbench
```

容器中已安装 Chromium、中文和数学字体，服务器无需 Node.js 或额外 Python 环境。应用端口由 `.env` 中的 `DEPLOY_RUN_PORT` 指定；若调整，需同时修改 `homework.conf` 的转发端口。

## HTTPS 与访问

使用 Let’s Encrypt 的 HTTP-01 验证及 Certbot 自动续期。证书源文件位于 `/etc/letsencrypt/live/homework.philoveritas.com/`。

现有 Nginx 只挂载一个主配置文件及 SSL 目录。为避免重建入口容器，在其主配置 `http` 块末尾、所有已有 `server` 块之后增加，保留原有默认站点顺序：

```nginx
include /etc/ssl/wondertok/homework/site.conf;
```

对应主机目录 `/root/top-maker-deploy/ssl/homework/` 保存新站点的 `site.conf`、证书副本、教师账号密码哈希及 ACME 验证目录。仅 `acme/.well-known/acme-challenge/` 对外提供静态文件。

首次签发前使用 `homework-http.conf`，签发后改用 `homework.conf`。证书命令：

```bash
certbot certonly --webroot \
  -w /root/top-maker-deploy/ssl/homework/acme \
  -d homework.philoveritas.com \
  --cert-name homework.philoveritas.com \
  --agree-tos --register-unsafely-without-email --non-interactive
```

`renew-certificate.sh` 安装为 `/etc/letsencrypt/renewal-hooks/deploy/homework.sh`，续期成功后复制证书至现有容器挂载目录，检查 Nginx 配置并平滑重载。启用 `certbot.timer`，可手动检查：

```bash
systemctl list-timers certbot.timer
certbot renew --cert-name homework.philoveritas.com --dry-run --run-deploy-hooks
```

网站认证由应用自身的教师/学生账号和会话 Cookie 提供。应用认证上线后不再启用 Nginx Basic Auth，避免重复登录。模型 API Key 只进入后端进程。

## 首次上线验证

2026-09-12 已完成部署：HTTP 跳转 HTTPS，未登录返回 401，教师登录后健康检查和案例接口正常；证书续期演练及部署钩子通过。原有两个网站仍返回 200。

本地及实际服务器镜像中的 102 项 Python 测试均通过，前端构建通过。浏览器检查覆盖 1440px、390px、320px 视口、上传弹窗、演示案例复用及学生版和教师版 PDF 下载；PDF 中文和数学字体已嵌入，排版检查通过。

首次启动使用空数据库，没有迁移本地案例。验证时通过页面创建了一条演示案例，后续点击复用该案例。模型服务只验证凭证和连通性，本次上线检查未执行付费分析或生图。

## 回退

应用更新前保留旧镜像 ID，使用 SQLite 在线备份保存数据库；不要直接复制仍在写入的 WAL 数据库。回退应用时恢复旧镜像并重新创建应用容器，保留数据目录。

入口配置更新前将现有 `nginx.conf` 备份；单文件 bind mount 必须原位写入，不能通过替换 inode 更新。每次先执行 `docker exec wondertok-nginx nginx -t`，通过后才执行 `nginx -s reload`。取消新站时可移除新增 include 并平滑重载，原有网站配置不依赖新站容器。
