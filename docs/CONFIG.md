# 配置项参考

> 管理员首次运行 `bash scripts/install.sh` 时会生成 `server/.env`。登录后通过左下角齿轮进入「个人配置」。仅绑定管理员可打开「主机管理」维护共享连接。Docker 的启动配置见[部署指南](INSTALL.md)。

个人配置的填写方式见[使用手册](USAGE.md)，权限和数据归属见[个人连接与主机管理](decisions/0126-personal-settings.md)。下文介绍部署配置，原「系统配置」入口现为「主机管理」。

## 第 1 层 · 启动环境变量（`server/.env`）

服务启动时读取一次，是 SellerOS 能跑起来的前提。改完文件后需重启服务才生效。

旧安装可以沿用 `IVYEA_OPS_*`。请保留原密钥、账号关联和数据路径，切换前先看[迁移与回退指南](SELLEROS-UPGRADE.md)。

| 键 | 用途 | 说明 |
|---|---|---|
| `SELLER_OS_HOST` | 监听地址（默认 `127.0.0.1`） | 不要直接对外暴露，由 nginx 反代。 |
| `SELLER_OS_PORT` | 监听端口（默认 `8001`） | 必须与 nginx + systemd 模板一致。 |
| `SELLER_OS_DEV` | `1` 时允许 Vite 开发服务器跨域，统一登录仍要求 HTTPS | 生产环境填 `0`。 |
| `SELLER_OS_SECRET` | 会话 cookie 的 itsdangerous 签名密钥 | 必须稳定；重新生成会让所有人退出登录。 |
| `TRADEOS_SSO_ENABLED` | 统一登录开关 | 设为 `1`。关闭或缺少配置时无法登录。 |
| `TRADEOS_SSO_ISSUER` | TradeOS 的 HTTPS 源 | 例如 `https://trade.example.com`，不含路径或末尾斜杠。 |
| `TRADEOS_SSO_SELLER_ORIGIN` | SellerOS 的 HTTPS 源 | 例如 `https://ops.example.com`。必须与浏览器访问地址和代理转发的 Host 一致，且和签发方不同。 |
| `TRADEOS_SSO_SECRET` | 两端约定的单点登录密钥 | 43 至 128 个字母、数字、下划线或短横线，独立于会话密钥。 |
| `SELLER_OS_ADMIN_BRIDGE_SECRET` | TradeOS 平台管理密钥 | 两端一致，格式同上，须独立生成。留空时平台管理接口不可用。 |
| `SELLER_OS_PROFIT_TRIAL_RESEARCH_UNTIL` | 商品盈利限期只读研判 | 默认不启用。填写与已配置的 `lingxing_profit_trial_until` 完全相同的未来 Unix 时间戳（秒），仅对已核验同步主体的主机试用生效。移除后重建应用即可关闭后续研判。不会延长试用、开启排程或允许写操作。 |
| `SELLER_OS_HOST_ADMIN` | 唯一的主机管理员绑定 | 可选。留空不授予任何用户主机权限。 |
| `SELLER_OS_USER` | 原主机会话和任务的历史归属标记 | 旧部署保留原值，不用于认证或授权。 |
| `SELLER_OS_ALLOWED_ORIGINS` | 允许发起 POST 的来源（逗号分隔） | 包含 `TRADEOS_SSO_SELLER_ORIGIN` 填写的完整来源。 |
| `SELLER_OS_COOKIE_DOMAIN` | 会话 cookie 的域 | 必须留空，登录会话只发给当前主机。 |
| `SELLER_OS_DATA_DIR` | SQLite、上传、hub_settings.json 的存放目录 | 默认 `<repo>/data/`。 |

### 统一登录与主机权限

1. 对照实际域名填写两个 HTTPS 源，确认 TradeOS 已登记相同的 SellerOS 地址。会话密钥至少 32 个字符。新部署可分别运行 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成各自独立的密钥，分别安全配置，勿将密钥写进仓库或日志。
2. 访问 SellerOS 的 HTTPS 根地址，浏览器会自动发起 TradeOS 统一授权。保留 `/login` 供授权回调，反向代理须将其交给工作台前端。`/api/auth/tradeos/status` 的 `available` 只反映本机配置和请求地址是否匹配。实际验收要检查未登录访问、授权后返回、退出后到达已配置的 TradeOS 首页，以及再次进入工作台。
3. 仅需启用主机管理时，在目标环境核验统一 admin 的身份及其已关联的 **SellerOS 数字 ID**。在 `server` 目录用服务虚拟环境运行 `python -m app.host_binding <SellerOS数字ID>`，将输出的 `tradeos:<SellerOS数字ID>:<sha256>` 填入 `SELLER_OS_HOST_ADMIN` 并重启服务。不得依据显示名、邮箱相似性或 TradeOS 的编号代填。
4. 以统一 admin 复核主机功能和本人业务记录，再用其他账号确认只能看到本人获准的功能和数据。绑定本身不会迁移数据、改变历史归属或恢复停用任务。

`.env.example` 里列出的其他项（`SELLER_OS_HERMES_BIN`、`APIMART_KEY`…）都是
**可选**的，仅当对应的 hub_settings.json 条目为空时作为兜底使用。

## 第 2 层 · 运行时设置（`data/hub_settings.json`）

在网页「系统配置」里修改，以 JSON 持久化。读取时若某个键为空，进程内的辅助逻辑
会回退到环境变量（再不行用内置默认值）。

UI 的结构（ADR-0043）：

- **连接卡**（首屏）：
  - **AI 模型** —— 主脑：厂商 + Key + 模型；卡内「SellerAgent 服务」「订阅登录」
  - **领星** —— AppID + AppSecret；卡内「高级设置」是数据开关、执行档位、预热、优化参数、复核模型、规则文档；
    「更多领星账号」是另外的领星账号（`lingxing_accounts`，JSON 数组，AppSecret 加密落盘；删掉的编号记在
    `lingxing_accounts_retired`，不复用；主账号显示名 `lingxing_primary_name`），见 ADR-0057
  - **亚马逊官方 API** —— 三样 LWA 凭据 + 站点；卡内「高级」是 Seller ID、SID 对应、广告档案
  - **市场数据** —— Sorftime / SIF / 卖家精灵的 Key（任填一家）；卡内「其他数据源」是
    **自定义数据源**：任意 MCP 数据源，端点 + 鉴权 + 工具名 + 字段映射，配好后与内置三家一样
    出现在各板块的数据源下拉里。配置存 `hub_settings.json` 的 `custom_data_sources`
    （JSON 数组，其中的凭据加密落盘），设计取舍见 ADR-0034。认证方式选「账号登录授权（OAuth）」的
    （Helium 10 预选项就是），令牌不在这里：存 `data/mcp_oauth.json`（权限 600，令牌加密，自动续期），见 ADR-0058。
  - **邮箱** —— 邮箱地址 + 授权码（`mail_address` / `mail_password`），收发服务器自动识别；
    卡内「高级」可手填 IMAP / SMTP 服务器和端口（`mail_imap_*` / `mail_smtp_*`，端口 0 = 自动）、
    收信间隔（`mail_poll_minutes`，默认 5 分钟）、新邮件自动起草（`mail_auto_draft`，默认关）。
    `mail_enabled` 默认关，点「连接」成功后才打开。只处理亚马逊发来的邮件，见 ADR-0044。
  - **飞书 / Lark** —— 自建应用（app_id + app_secret + chat_id）或群机器人 webhook
- **更多设置**：看图模型、生图模型、通知与 AI 预算、功能开关（能力市场 / 自动修复）、对外 MCP、账号权限
- **运维**：系统状态（含外部 CLI 安装修复）、路径（外部 CLI、用量监控读的数据库），全部可留空自动查找

连接卡的状态来自 `GET /api/connections`，存储键与以前完全相同，只是界面重排。

### 推荐 AI 配置阶梯（开源用户从这里开始）

不需要 Claude / Codex 账号。按预算三档，全部在「系统配置」里填（AI 模型卡 + 更多设置 → 看图模型）：

| 档位 | 配置 | 能力 |
|---|---|---|
| 零 Key | 什么都不填 | 各板块用内置规则兜底；Listing 套图走内置精品叙事库策划 + 人工复核，流程完整可跑 |
| **最低配（推荐）** | 一个 [DeepSeek](https://platform.deepseek.com) key，填在 AI 模型卡 | AI 分析 / 文案 / 套图策划 / 各板块报告全部满血 |
| 视觉增强 | 再加一个[硅基流动](https://siliconflow.cn) key：在「**看图模型**」里选「硅基流动」，模型填 `Qwen/Qwen3-VL-30B-A3B-Instruct`（免费档即可用，无需充值） | Listing 成图质检 + 按质检意见自动重画闭环、图片视觉分析全部启用 |

说明：
- 所有文字类 AI 只走主脑，没有兜底和降级顺序（ADR-0050）。以前配过的兜底 / Apimart / OpenAI 视觉 Key
  升级时会自动搬到对应的槽，老值仍留在 `hub_settings.json` 里（回退版本还读得到），但不再生效；
- 硅基流动 / 阿里云百炼 / 智谱在 Provider 下拉里有预设，任何 OpenAI 兼容端点也可用「自定义」接入。

#### 视觉能力的三档降级

视觉不是"配了才有、没配就没有"。SellerAgent 内部按三档自动降级，
「系统配置 → 运维 → 系统状态 → 看图」会直接显示当前在哪一档：

| 档 | 触发条件 | Listing 能做什么 |
|---|---|---|
| **T1 主脑直读** | SellerAgent 主脑自带视觉（`gpt-4o` / `claude` / `gemini` / `*-VL` 等） | 全部 |
| **T2 视觉旁路** | 主脑不支持图片，但配了「看图模型」 | 全部 |
| **T3 本地量化** | 两者都没配 | 合规/比例/主体占比/配色/图上文字**照常分析**；版式逆向与审美判断跳过并明确告知 |

- **T3 不是"坏了"**：图片在本机被 CV + OCR 量化成读数（尺寸、白底合规、主体占比与
  偏移、主色板、OCR 文字及其版面分布、套图查重），再交给文本模型判断。图片不出网。
  主图促销文字、白底不合规、主体过小这类最常见的问题，T3 都能查出来。
- **T3 查不了的**：这是什么产品、竞品套图版式逆向、审美好坏。这些会在方案里
  标注「本项已跳过」并说明原因，不会给你一个编出来的假结果。
- 想从 T3 升到 T2：在「**看图模型**」区块配一个视觉模型即可（硅基流动免费档
  的 `Qwen/Qwen3-VL-30B-A3B-Instruct` 就够）。**这个配置会自动下推给 SellerAgent**，
  网页和命令行共用同一个视觉模型，不用配两遍。
- 若 SellerAgent 服务未连接，视觉链退到 **OpenAI → 看图模型** 两档直连；
  都没有时成图质检降级为人工复核（勾选「已核对」即可交付），不会卡死流程。
- 文本和视觉可以用不同平台，互不影响。

### SellerAgent 知识库

新知识库由 SellerAgent 管理，默认文件夹是 `~/.ivyea/knowledge`。右下角的 SellerAgent 悬浮窗支持上传文档、预览导入草稿、确认入库、搜索知识卡和查看最近上传。安装脚本会创建目录并启动本地服务；如果服务暂时没起来，SellerOS 的状态检查会自动重试拉起。

### 语义检索（embedding）

知识库的语义检索归 SellerAgent 自己管，SellerOS 这边**不需要配置任何 embedding**。
以前这里有一组「知识库语义检索」的服务商/模型/Key 设置，它写的是 GBrain 的
`~/.gbrain/config.json`，对 SellerAgent 毫无作用——配了也不生效，纯误导，已移除。

要查看或调整 agent 的检索后端，用它自己的命令：

```bash
ivyea retrieval embeddings          # 看当前后端与是否真的生效
ivyea retrieval embeddings --probe  # 实际编码一次做验证
```

### 取值优先级

对任意运行时取值 `X`：

1. `hub_settings.json["X"]` 非空 → 用它
2. 否则用 `_ENV_MAP` 里列出的环境变量（`SELLER_OS_X` 或其别名）
3. 再否则用 `_DEFAULTS` 里的内置默认值

也就是说：在 `.env` 里设好合理默认值让全新安装就能跑，再到 UI 里细调。

## 跨进程：cpu_alert cron

`scripts/cpu_alert.py` 通过 `/etc/cron.d/` 在进程外运行。它 import
`app.core.hub_settings` 读取与在线服务相同的值，所以在 UI 里改阈值/通道后，
下一分钟即生效，无需重启任何东西。

`cpu_alert.py` 的兜底链：

1. hub_settings.json
2. `SELLER_OS_ALERT_*` 环境变量
3. `/root/.hermes/.env`（Hermes 同机安装时的便利——`FEISHU_APP_ID` 等）。
   若 Hermes 装在别处或想完全禁用此兜底，用 `HERMES_ENV=` 环境变量覆盖。

## 部署期模板

`deploy/install.conf`（已 gitignore）喂给 `scripts/render-deploy.sh`，后者把
`${VAR}` 占位替换进：

- `deploy/nginx/seller-os.conf.template`
- `deploy/systemd/seller-os.service.template`
- `deploy/cron.d/seller-os-cpu-alert.template`

渲染产物落在 `deploy/dist/`。脚本会打印把它们安装到 `/etc/` 的 sudo 命令。

部署配置这一层刻意与 `.env`、hub_settings 分开——后两者由**应用**读取，
而 `install.conf` 由**安装器**读取。

## 速查：改 X 去哪改？

| 想改… | 在哪改 | 要重启吗？ |
|---|---|---|
| 登录账号 | TradeOS 统一管理 | 否 |
| 个人功能权限 | 主机管理员打开「账号权限」 | 否 |
| 主脑 / 看图 / 生图 / Sorftime 等 key | UI → 连接卡 / 更多设置 | 否 |
| CPU 报警阈值 | UI → 高级/运维 | 否（下一次 cron） |
| 飞书报警通道 | UI → 飞书 / Lark 通知 | 否（下一次 cron） |
| 内嵌 iframe 地址 | UI → 高级/运维 | 仅刷新页面 |
| 外部工具路径 | UI → 智能体（外部集成路径） | 否 |
| 监听端口 | `server/.env` `SELLER_OS_PORT` + render-deploy.sh | 是（systemd + nginx reload） |
| 公网域名 | `deploy/install.conf` SERVER_NAME + render-deploy.sh | nginx reload |
| 会话密钥 | `server/.env` `SELLER_OS_SECRET` | 是（强制重新登录） |
