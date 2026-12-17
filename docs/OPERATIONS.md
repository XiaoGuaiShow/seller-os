# 运维手册 · 备份、配置与部署

> 从 README 拆出来的进阶内容。安装入门见 [README](../README.md#快速开始)，排障见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

## 备份与迁移

管理员通过 `POST /api/admin/backup` 或 `scripts/migrate.py export` 创建 ZIP。顶层和各用户目录内的 SQLite 库都单独生成在线快照，包含已提交到写入日志的记录。不同库的快照时刻可能不同。跨库需要严格同步时，应先停写再备份。

- **换机前保管好主密钥。** 提供口令时，备份包会包含加密的 `.master.key`。口令只保护主密钥，归档中仍有业务数据。默认不带图片等媒体，需要时开启 `include_media`。未设口令时，需要另行保管原主密钥，或在恢复后重新填写凭据。
- 每天凌晨 3 点按服务本地时间自动备份。新包成功发布并通过校验后，只留本次生成的一份有效每日包。删除旧包失败时任务会报错，新包仍可用。损坏的包不计数，需人工处理。
- 发版不创建业务数据备份，也不预留回退卷。回切程序版本时保留当前数据卷，先核实数据兼容性。程序回切无法撤销数据变更。
- 手动导出按带口令和不带口令分别保留，每类默认 7 份，`keep` 最低为 1。自动轮换不删除手动包、旧版未分类 ZIP 或历史部署卷。需要长期保存的包请另存到受保护的位置。
- 读取数据库、处理配置或写入校验失败时，本次任务失败并停止轮换。查看任务账本和管理员接口响应。每日包里的任务记录取自备份时刻，可能显示当时仍在执行，最终结果应核对包外记录。

### 离线恢复

1. 保留原数据和归档原件。在隔离环境选用可写父目录下的全新子目录。同级目录要有足够的解压空间。已有数据、残留的写入日志和符号链接都会阻止恢复，`confirm=true` 也不能绕过。请勿清空正在使用的目录。
2. 用 `SELLER_OS_DATA_DIR` 指向该子目录，确保没有指向其他目录的旧环境变量。使用同一份 ZIP 和口令先预演，核对目标和清单后再加 `--yes`。无口令包省略口令参数。以下示例以已在隔离环境设置的变量为准。

```sh
export SELLER_OS_DATA_DIR=/srv/restore/new-data
python scripts/migrate.py import "$ARCHIVE" --passphrase "$BACKUP_PASSPHRASE"
python scripts/migrate.py import "$ARCHIVE" --passphrase "$BACKUP_PASSPHRASE" --yes
```

3. 逐库比对表结构、行数和关键记录，再核对配置解密、用户历史、技能和附件。旧 ZIP 可以读取，但包内校验无法发现生成时就遗漏的记录。通过外部对照后再安排停服切换，并保留原目录作为回退点。详见[备份与恢复边界](decisions/0100-backup-integrity.md)。

## 网页部署

管理员统一维护服务。发布前记录所用的 Git 提交、部署参数和备份位置，按[部署指南](INSTALL.md#部署变更与回退)替换静态文件或重启后端。团队成员保存编辑内容后刷新网页即可。刷新不会改变服务器上的程序或依赖。

健康检查和诊断包仍保留构建标识，用于排障和核对备份。需要确认精确部署内容时，以实际部署的 Git 提交或镜像标识为准。

## 配置模型（两层）

SellerOS 采用两层配置：

**第一层 · 启动配置（`server/.env`）**：仅启动时读取一次。
必填：`SELLER_OS_SECRET`、`SELLER_OS_PASSWORD_HASH`、`SELLER_OS_ALLOWED_ORIGINS`。
首次通过 `scripts/install.sh` 部署时可自动生成。Docker 使用仓库根目录的 `.env`。

**第二层 · 运行时配置（`data/hub_settings.json`）**：在网页「系统配置」里编辑。
存放各类 API 密钥、集成路径、告警阈值等。留空时自动回退到对应的 `SELLER_OS_*` 环境变量，
再回退到内置默认值。该文件已 gitignore，不入代码库。

> 完整配置项参考 [`docs/CONFIG.md`](CONFIG.md)。

---

## AI 智能体

默认的 SellerAgent 由管理员在服务器上配置。前往「系统配置 → 连接 → AI 模型 → SellerAgent 服务」可测试地址、设置本机自动启动或填写访问凭据。自动启动仅拉起已经安装的本机服务。无法连接时先检查服务状态、地址和认证。

SellerAgent 使用 [固定版本](../deploy/ivyea-agent.ref) 的 IvyeaAgent 运行时。Linux 安装脚本和仓库 Dockerfile 会验证版本、策略文件及身份提示所在的文件，再对独立安装副本应用名称补丁。脚本还会检查实际加载的系统提示是否以 SellerAgent 自称。已有会话中的历史回复保持原样。已有的可编辑安装应换成项目专用虚拟环境里的普通安装。若版本或文件不匹配，停止切换，保留旧服务，先复核依赖和审批流程。

**部署前检查**

- 源码部署在仓库根目录运行 `server/.venv/bin/python -I -B scripts/seller_agent_compat.py --apply`。对已安装的候选环境去掉 `--apply` 可只读复查。不要操作共享解释器、上游源码或仍在使用的环境。
- 自定义镜像在安装依赖后把脚本复制到 `/app/scripts/seller_agent_compat.py`，在构建时运行 `python -I -B /app/scripts/seller_agent_compat.py --image-build`。切换前用候选镜像执行 `docker run --rm --network none --entrypoint python "$IMAGE" -I -B /app/scripts/seller_agent_compat.py`。该检查无需模型密钥或生产数据卷。
- 对已有部署，等任务完成后，在已获授权的发布窗口切换环境并重新启动对应的智能体服务。核实进程使用候选环境的 `ivyea`，在测试会话复核审批、拒绝和普通操作。刷新网页无法替换已运行的服务进程。
- 单独配置的远程服务保持原样。由其管理员在实际服务端单独验证同等的审批行为。仅凭网页中的名称或健康检查无法确认远端已具备兼容能力。

首启向导和系统状态中保留的安装按钮仅用于可选的服务器工具。

| 智能体 / 组件 | 说明 |
|---|---|
| **SellerAgent** | 默认服务器依赖，提供对话、知识库、上传文档、本地检索和 SellerOS 桥接 API |
| **Hermes Agent** | 旧兼容 / 可选增强，支持 MCP / 工具调用 / Skill |
| **Ollama** | 可选本地模型运行环境；用于本地模型工作流 |
| **Claude Code** | 「外部智能体」原生移植 claudecodeui，走 stream-json 结构化输出，支持会话 resume、工具调用可视化 |
| **Codex** *(可选)* | OpenAI Codex CLI；如不使用可忽略 |

安装后 SellerOS 会从 `$PATH` 自动探测，多数情况下无需手动配置路径。

---

## 领星 ERP 接入

「领星 ERP」板块经领星**官方 OpenAPI**把店铺数据与广告操作接入工作台，覆盖四类需求，
并以**自建网关作唯一咽喉**做安全隔离：

- **浏览分析**：数据浏览 / 大盘 / 多店铺对比，只读拉取真实经营与广告数据。
- **优化引擎**：确定性**规则引擎**产出否词 / 出价 / 加词等建议（数据不足不动手），LLM 仅复核。
- **自动化建议**：定时分析产出优化建议（仅建议，不直接写入）。
- **受控写操作**：默认**双开关全关**；开启后写操作强制**三重复核 + 确定性护栏 + 人工确认**，
  执行前抓回滚快照、失败自动熔断、全程审计。

> 详细使用说明见 [`docs/lingxing-erp-guide.md`](lingxing-erp-guide.md)，或板块内「帮助」tab。
> 凭证（AppID / AppSecret 等）写入后端 `data/hub_settings.json`，不入代码库。

---

## 生产环境部署（Linux）

生产环境推荐 nginx 反向代理 + Let's Encrypt + systemd：

```bash
cp deploy/install.conf.example deploy/install.conf
$EDITOR deploy/install.conf   # 设置 SERVER_NAME、INSTALL_DIR 等
bash scripts/render-deploy.sh
# 按打印出的 sudo cp 指引落地 nginx / systemd 配置
```

服务以 systemd 单元 `seller-os` 运行（监听 :8001，托管 `client/dist`）。
完整指南见 [`docs/INSTALL.md`](INSTALL.md)，可选集成见 [`docs/INTEGRATIONS.md`](INTEGRATIONS.md)。

---

## 项目结构

```
SellerOS/
├── server/                FastAPI 后端（Python）
│   ├── app/
│   │   ├── core/          配置、设置、安全、集成
│   │   ├── routers/       各功能的路由（lingxing / brain / market / listing / ivyea_agent …）
│   │   ├── services/      各功能的业务逻辑
│   │   └── agents/        智能体（providers / projects 等）
│   ├── .env.example
│   └── requirements.txt
├── client/                React + Vite 前端（TypeScript）
│   └── src/
│       ├── pages/workbench/   各工作台板块
│       ├── agents/            「外部智能体」原生移植子应用
│       ├── components/        通用组件
│       ├── layouts/           侧边栏 / 主框架
│       └── api/               类型化 API 客户端
├── data/                  运行时数据（SQLite、hub_settings.json）— gitignore
├── deploy/                nginx / systemd / cron / docker 模板
├── scripts/
│   ├── install.sh         安装服务器依赖并构建网页
│   ├── install-components.ps1  Windows 服务器上的可选工具
│   ├── start.sh           启动 Web 服务
│   └── render-deploy.sh   渲染生产部署配置
└── docs/
    ├── CONFIG.md          完整配置参考
    ├── INSTALL.md         生产部署指南
    ├── INTEGRATIONS.md    可选集成
    ├── OPERATIONS.md      运维手册（备份 / 配置 / 部署）
    ├── TROUBLESHOOTING.md 常见问题排查
    └── lingxing-erp-guide.md  领星 ERP 使用文档
```
