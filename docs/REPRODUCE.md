# 复现与验收指南

本指南面向第一次拿到代码的评审、教师和开发者。目标是从一份源码和空数据库开始，独立完成“登录 → 查看或生成分析 → 分层练习 → PDF 导出”，并能判断每一步是否成功。

## 先选择复现范围

| 路径 | 需要什么 | 能验证什么 |
| --- | --- | --- |
| 无模型演示 | 源码、Python、Node.js、Chromium，不需要 API Key | 教师登录、演示案例复用、A/B/C 编辑审核、两版 PDF、重新打开后的保存结果 |
| 真实教师分析 | 上述环境、分析服务凭证、作业图片 | 首图模板、逐份批改、有效作业统计、真实分层练习；手动生成插图还需图片服务 |
| 真实学生流程 | 学生账号、分析及图片服务凭证、同一人的同一次作业 | 多页分析、个人建议、自动配图、练习及答案解析 PDF |

“无模型演示”指运行时不调用模型，首次安装依赖和浏览器仍需联网。学生端没有内置演示作业。演示案例不能证明模型的识别质量；真实模型输出的措辞、练习和图片可能不同，验收应检查流程、计算依据及内容正确性，而非逐字相同。

## 一、取得完整源码

下载项目源码压缩包并解压，或从交付者提供的仓库地址克隆；进入包含 `main.py`、`requirements.txt`、`web/` 的项目根目录。后续命令均在该目录执行。

若通过 Git 获取，记录交付版本，便于他人重跑同一份代码：

```bash
git rev-parse HEAD
git status --short
```

若工作区还有修改，提交编号不能唯一代表当前文件内容，应在交付记录中说明。无需获取作者的数据库、账号、`.env` 或原始学生作业。

## 二、安装运行环境

支持下列操作路径：macOS 终端，或 Linux 的 Bash。Windows 用户使用 WSL2 的 Ubuntu，在 WSL 内安装依赖、运行命令和保存项目；本文命令不适用于直接粘贴到 PowerShell。WSL2 路径尚未在本次核验中实测。

| 依赖 | 要求 | 检查命令 |
| --- | --- | --- |
| Python | 3.12 | `python3.12 --version` |
| Node.js | 22.12 或以上，用于前端构建 | `node --version` |
| npm | 随 Node.js 安装，使用仓库锁文件 | `npm --version` |
| Chromium | 由当前虚拟环境的 Playwright 安装 | 见下面命令 |
| 数据库 | Python 自带 SQLite，无需单独启动数据库服务 | 首次运行自动建表 |

先创建隔离的 Python 环境：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
```

预期：Python 安装无错误，Vite 构建成功并生成 `web/dist/index.html`。前端依赖版本由 `web/package-lock.json` 固定，使用 `npm ci`。Python 依赖约束见 `requirements.txt`，其中 Pydantic 及部分间接依赖不是精确锁定；若需留存本次环境，可把 `python -m pip freeze` 的结果附在交付记录中。

macOS 安装 PDF 浏览器：

```bash
python -m playwright install --only-shell chromium
```

Ubuntu / Debian 安装 PDF 浏览器、系统库和字体：

```bash
python -m playwright install --with-deps --only-shell chromium
sudo apt-get update
sudo apt-get install -y fonts-noto-cjk fonts-stix
```

浏览器须以运行应用的用户安装。不要用另一个 Python 环境安装后再启动应用；更新 Playwright 版本后也需重新安装匹配的浏览器。

## 三、配置与创建账号

首次创建配置文件；已有配置时保留原文件：

```bash
test -f .env || cp .env.example .env
```

无模型演示可以保持示例中的 Key 为空。真实分析需在 `.env` 填入自己的凭证，详见 [配置参考](CONFIGURATION.md)。不要把真实凭证写进文档、截图或提交包。

在同一终端设置数据库路径并创建账号：

```bash
export SQLITE_DB_PATH="$PWD/data/app.db"
python manage_accounts.py create teacher1 --type teacher
python manage_accounts.py create student1 --type student
python manage_accounts.py list
```

两个创建命令分别交互式输入密码并确认，长度为 8 至 256 位。教师和学生的账号类型不同，没有网页注册入口，也没有默认密码。已存在同名账号时无需重复创建，忘记密码可用 `python manage_accounts.py reset-password teacher1`。

**数据库路径必须一致**：账号 CLI 不读取 `.env`，后端会读取；此处显式导出的路径对两者都生效，且优先于 `.env`。若需另一个全新复现库，可以把路径改为 `$PWD/data/reproduce.db` 后重新创建账号。不要为了重跑而删除已有数据库。另开终端时需再次激活虚拟环境并导出同一路径。

## 四、启动并检查

```bash
PYTHON_BIN="$PWD/.venv/bin/python" DEPLOY_RUN_PORT=8767 bash ./start.sh
```

保持终端运行。`start.sh` 从 shell 环境读取端口，把端口仅写进 `.env` 不会改变该脚本的监听端口。端口占用时替换命令中的 `8767`，同时替换访问地址和下面检查命令的端口。

在另一终端执行：

```bash
curl --fail http://127.0.0.1:8767/healthz
```

预期返回 `{"status":"ok"}`。这只说明应用可响应，不证明模型、账号或 PDF 可用。

| 地址 | 预期页面 |
| --- | --- |
| `http://127.0.0.1:8767/` | 产品介绍页，提供教师和学生入口 |
| `http://127.0.0.1:8767/teacher` | 教师登录，登录后为工作台 |
| `http://127.0.0.1:8767/student` | 学生登录，登录后为个人作业本 |
| `http://127.0.0.1:8767/docs` | 自动生成的 API 文档；大部分业务请求仍需要登录 Cookie |

同一个浏览器会话共用登录 Cookie。要同时演示两类账号，可以使用两个独立浏览器上下文，或先退出再切换账号。

## 五、无需模型凭证的演示验收

使用教师账号登录 `/teacher`，执行以下检查：

| 步骤 | 操作 | 应看到的结果 |
| --- | --- | --- |
| 1 | 点击“载入演示案例” | 显示演示来源、班级概览和 A/B/C 练习；不会调用分析模型 |
| 2 | 依次切换 A、B、C 层和不同题目 | A 学有余力、B 中等水平、C 基础薄弱；题干、选择题选项、答案及解析完整 |
| 3 | 修改一道题并保存、审核 | 修改被保留，审核数随操作变化；再次编辑已审核题会回到待审核 |
| 4 | 切换题目后返回，刷新后重新打开案例 | 已保存内容仍在；未保存草稿的保留只适用于当前页面，不能据此承诺刷新后恢复 |
| 5 | 再次点击“载入演示案例” | 复用自己的已有演示案例，保留已保存修改和审核状态 |
| 6 | 预览并下载学生版和教师版 PDF | 两版都有 A/B/C；学生版隐藏答案解析，教师版包含；未审核内容标注为草稿 |
| 7 | 退出教师账号并用学生账号登录 `/student` | 显示独立学生作业本；新学生账号没有教师演示案例 |

首次空数据库生成的演示案例没有远程插图，可在没有模型凭证时导出 PDF。不要在此路径点击“生成插图”，该操作调用外部图片服务；曾生成的远程图也可能在导出时需要联网下载。

## 六、使用合成样例进行真实分析

仓库提供 [样例说明及答案](examples/README.md) 和三张不含个人信息的合成作业 PNG。它们是测试输入，不是模型生成结果或真实教学成效证据。

### 教师批量

1. 配好分析服务凭证并重启后端。
2. 使用教师账号新建分析，填写“复现测试班、数学、六年级”，主题留空；按 `submission-01.png`、`submission-02.png`、`submission-03.png` 顺序选择三张图片。
3. 首图应建立三道题的模板并批改，后两张继续核对批改。核对每份结果的原题、参考答案和作答状态。
4. 三份都被正确识别且为 `valid` 时，预期共 9 个可判读作答位置，5 个正确、2 个错误、2 个未作答；总正确率为 `5 / 9`，约 55.6%。首图只能计一次。
5. 生成报告，检查 A/B/C 练习和来源标识为真实分析，再按教师操作流程审核和导出。

如果出现 `needs_review` 或 `failed`，先检查具体原因，不强行把结果当作成功。只有 `valid` 纳入统计；无法判读项不进分母，未作答进分母。模型判断与上述人工答案不符时，应记录差异，不能修改期望结果来配合模型输出。

额外的异常验收可使用另一份不同题目的作业，验证它不会被混入同一模板统计；刷新后重试需重新选择原图。无需为验证重试而人为消耗多次模型调用。

### 学生单次作业

1. 退出教师账号，使用学生账号进入 `/student`。
2. 仅上传 `submission-02.png`，预期个人原题结果为一题正确、一题错误、一题未作答，并出现个人建议及 A/B/C 练习。
3. 等待作业状态为 `ready`，下载“练习 PDF”和“答案解析 PDF”。若生成练习需要图示，应用会自动请求图片服务；图片失败时通过“重试配图”补齐，不重复分析。
4. 多页验收时，应另备同一个人同一次作业的 1 至 6 页。不要把上述三个人工提交样例一起当作一个人的多页作业。

真实流程耗时和费用取决于外部服务。本文不承诺固定生成时间或模型准确率；一次合成样例成功也不能替代真实作业质量评估。

## 自动化验证

在项目根目录、已激活虚拟环境的终端运行：

```bash
python -m unittest discover -s tests
npm --prefix web run build
```

预期的完整通过标准是 unittest 输出 `OK`，并且构建进程返回 0。测试使用临时数据库、模拟 Provider 或 HTTP 响应验证数据和错误分支，不需要真实模型凭证。PDF 单元测试包含模拟渲染，不能代替实际 Chromium 下载文件和排版验收。

前端目前没有单独的 `npm test` 脚本。交互验收按上面的流程，在桌面和窄屏检查；涉及插图异步行为时，使用模拟延迟响应，检查 A → B → A、保存与重新打开、生成过程中编辑，以及两版 PDF。无界面变更的文档核验不等于完成了这些交互回归。

### 本次文档核验记录

核验日期：2026-10-15。本记录描述本次检查，不是持续集成状态；后续修改后应重新运行。

| 项目 | 结果及边界 |
| --- | --- |
| 本机工具版本 | Python 3.12.8、Node.js 22.22.0、npm 10.9.4 |
| 前端生产构建 | 通过 |
| Python 回归 | 共 117 项，110 项通过，6 项断言失败、1 项错误，尚未全绿 |
| 已知失败原因 | 下列旧接口测试未提供登录态，先返回 401；PDF 并发测试等待的模拟渲染未被触发而超时 |
| 独立启动与账号 | 临时运行目录、空数据库、空模型 Key，实际执行账号 CLI 和 `start.sh`；健康检查、页面入口、登录和退出通过 |
| 教师案例与隔离 | 经 HTTP 检查演示复用、保存及重新读取通过；另一教师不能读取该案例，学生访问教师接口返回 403 |
| 实际 PDF 生成 | 使用现有前端导出模板生成两版 HTML，再调用真实 Chromium 导出，均返回有效 PDF；模板的答案块显隐已检查，未进行逐页视觉验收 |
| 文档与样例 | 本地链接、章节锚点、代码围栏及配置重复项检查通过；三张 PNG 均低于 1 MB，排版抽查通过 |

启动核验使用本机已安装的 Python 依赖和本轮构建产物，没有重新从网络安装全部依赖；未执行新 Linux/Docker 部署、WSL2、完整浏览器交互回归或付费模型调用。现有业务数据库及 `.env` 未修改。

未通过的测试为：

- `test_api_run_fallback.ApiRunFallbackTests.test_teacher_legacy_route_does_not_expose_validation_error`
- `test_demo_fallback.DemoFallbackTests.test_fallback_can_be_disabled_without_leaking_provider_error`
- `test_illustration_endpoint.IllustrationEndpointTests.test_invalid_question_position_is_rejected`
- `test_pdf_export.PdfEndpointTests` 中的全部四项测试。

这些失败在本轮文档编辑前已复现，尚需后续修订测试的认证准备并重新验证对应行为。本轮不关闭认证或跳过失败来获得“通过”。历史部署文档中的测试数量不是本轮结果。

## 常见问题

| 现象 | 检查与处理 |
| --- | --- |
| 首页报 `Frontend build missing` / 503 | 在根目录运行 `npm --prefix web ci` 和 `npm --prefix web run build`，确认部署包含 `web/dist` |
| 已创建账号却登录失败 | CLI 与服务必须使用同一 `SQLITE_DB_PATH`；检查是否换终端、换目录或改了容器挂载 |
| 提示账号类型不匹配 / 403 | 教师账号进 `/teacher`，学生账号进 `/student`；退出当前会话后换账号 |
| 业务接口返回 401 | 先登录，检查请求是否携带 Cookie；`/healthz` 正常不代表已登录 |
| 分析服务未配置 | 核对 `AI_PROVIDER` 及对应 Key，重启后端；演示按钮仍可使用 |
| 上游 401/403、429 或超时 | 分别检查凭证与权限、额度与限流、网络和服务状态；详见 [日志排查](../README.md#排查分析失败) |
| 图片过大 / 413 | 重新选择更小、更清晰的图片；单图上传压缩后不得超过 1,000,000 字节，Base64 体积不是文件体积 |
| 刷新后提示重新选图 | 原图不落盘；重选原图用于尚未上传或失败项，已完成的结果保留 |
| PDF 失败、Chromium 缺失或中文方框 | 在应用所用 Python 环境、运行用户下安装 Chromium 和字体；检查日志 `pdf.failed` |
| 学生导出按钮不可用 | 必须为 `ready` 且必要配图齐全；先处理分析或配图失败 |
| 重启后页面仍是旧版本 | 改前端后显式重新构建；只重启 Python 不会更新已存在的 `web/dist` |
| 新机器上 Compose 外部网络不存在 | 使用 [通用部署指南](DEPLOYMENT.md)，仓库 Compose 是已有服务器的专用配置 |

## 参赛交付清单

- 交付当前完整源码：根目录 Python 模块、`providers/`、`web/src/`、前端构建配置、`requirements.txt`、`web/package.json`、`web/package-lock.json`、`start.sh`、`tests/` 和本文档目录。
- 附 `.env.example`、[样例图片及参考答案](examples/README.md)，注明源码版本与验证日期。预构建交付可另附 `web/dist/`；仅交付构建产物不能替代源码。
- 如需 Docker 路径，包含 `Dockerfile` 和 `.dockerignore`，并附 [通用部署指南](DEPLOYMENT.md)。不要求复用作者的服务器、域名或网络名。
- 不包含 `.env`、API Key、会话 Cookie、数据库、真实学生作业、个人账号密码、日志、`.venv` 或 `node_modules`。使用新建账号在评审环境演示。
- 附教师演示案例的学生版和教师版 PDF、必要的脱敏截图，并注明是演示输出还是真实模型输出；本轮没有把历史申报材料自动打包。
- 如实附测试结果及未通过项，区分“能启动”“演示流程完成”“真实分析完成”和“已部署”。当前测试尚未全绿，不能把此指南写成全部验收通过的证明。

完整代码是本项目的应用代码。模型权重、外部服务账户与服务部署不包含在仓库中；真实分析的复现依赖可用的模型服务。仓库目前没有单独的开源许可证文件，比赛交付不等同于已授予任意公开再分发授权。
