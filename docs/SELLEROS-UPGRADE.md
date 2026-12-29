# 从旧部署迁移到 SellerOS 网页版

本文供管理员迁移原 IvyeaOps 或早期 SellerOS 实例时使用。团队成员使用管理员提供的网址即可。切换前先确认源代码来自 `XiaoGuaiShow/seller-os` 并记录选定的提交。

## 切换前

1. 记录现用程序版本、安装目录、服务名、实际数据路径和访问地址。保留旧程序及可还原的备份，包括 `server/.env`、完整数据目录、隐藏文件 `.master.key` 和自定义技能目录。Docker 另需记录 Compose 项目名、根目录 `.env` 和挂载到 `/app/data` 的物理卷名。
2. 等当前任务结束，停用原实例后再切换。两个版本不要同时访问同一数据目录。更名不需要改数据库，也不要求先批量修改旧配置。
3. 用原访问地址验证登录、店铺和知识库，核对已有业务记录。首次验证不要执行广告写入、发信或补跑任务。

## 配置与登录

- 原有 `IVYEA_OPS_*` 配置可继续读取。保留原签名密钥、历史归属标记、账号关联和数据路径，旧配置留作回退。旧本地会话无法登录新版。上线前按[配置项参考](CONFIG.md) 核对 TradeOS 统一登录、HTTPS 和主机绑定。
- 原管理员的历史业务数据只归已经核实的统一 admin。切换前逐项核对原会话、任务、店铺和配置的归属及接管情况，发现缺失或冲突先暂停切换。不要按同名自动合并，也不要启用旧的停用任务。
- 验证统一 admin 和普通账号都进入完整工作台，各自只能访问本人的业务数据。共享智能体、自动化模板、终端等主机级操作只向已核验绑定的统一 admin 开放。
- 浏览器在同一站点首次载入时复制旧版偏好，保留原值，不覆盖新设置。待发指令沿用同一队列，避免重复发送。一次性交接消息不会复制，升级前请完成交接。
- 旧版 ZIP 保留并继续列出。每日包、带口令手动包和无口令手动包按新文件名分别轮换。恢复时使用[独立空目录](OPERATIONS.md#离线恢复)，保留原目录。

## 核对原有部署

旧桌面程序可能把配置或数据留在程序目录中。Windows 上先检查原目录中的 `server\.env`、`data\` 和 `logs\`。macOS 上还要检查旧应用内的 `Contents/Resources/server/.env`、`Contents/Resources/data` 和 `Contents/MacOS/data`。以实际使用的路径为准，完整保留原目录、隐藏文件和独立的 IvyeaAgent 数据。先用副本验证，再按[部署指南](INSTALL.md)连接到目标服务，避免以空配置启动。

| 目标环境 | 检查要点 |
|---|---|
| Linux | 旧目录可继续用。按原路径填写 `deploy/install.conf`，重新渲染模板，核对 `seller-os.service`、反向代理和定时任务，停用重复入口。新装默认路径为 `/opt/seller-os`。 |
| Docker Compose | 原 `.env` 不包含新版卷选项时，使用外部卷 `<原项目名>_ivyea-ops-data`。项目改名时在根目录 `.env` 中明确设置 `SELLER_OS_VOLUME=原物理卷全名` 和 `SELLER_OS_EXTERNAL_VOLUME=true`。按下方命令核对物理卷名。卷不存在时停止，勿以创建空卷替代。 |
| Docker 全新安装 | 全新部署的 `.env.example` 中的 `SELLER_OS_VOLUME_SUFFIX=seller-os-data` 与 `SELLER_OS_EXTERNAL_VOLUME=false` 允许创建新卷。旧安装不要用示例文件覆盖原 `.env`。 |

### 核对 Docker 物理卷

在新版 Compose 目录中使用实际部署的项目名和配置文件。下面的命令只显示物理卷名。先和旧实例挂载在 `/app/data` 的卷名比对，再用 `docker volume inspect <物理卷全名>` 确认卷已存在。若启动时指定了 `-p` 或 `--env-file`，检查时也要传入相同参数。

```bash
docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["volumes"]["seller-os-data"]["name"])'
```

## 回退

停止 SellerOS，恢复原程序、启动配置和原数据挂载。若新版本已产生业务记录，先保存现有数据并核对差异，避免用旧备份直接覆盖。回到旧版后可能需要重新登录。确认旧版可用后再决定是否清理新版文件。
