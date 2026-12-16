# 升级到 SellerOS

SellerOS 的代码、安装包和更新渠道统一使用 `XiaoGuaiShow/seller-os`。只有目标仓库和对应资产可访问后，下载及更新入口才可用。旧版的自动更新仍会访问原项目，首次切换请使用已核对来源的 SellerOS 版本。

## 切换前

1. 记录现用程序版本、安装目录、服务名、实际数据路径和访问地址。保留旧程序及可还原的备份，包括 `server/.env`、完整数据目录、隐藏文件 `.master.key` 和自定义技能目录。Docker 另需记录 Compose 项目名、根目录 `.env` 和挂载到 `/app/data` 的物理卷名。
2. 等当前任务结束，停用原实例后再切换。两个版本不要同时访问同一数据目录。更名不需要改数据库，也不要求先批量修改旧配置。
3. 用原访问地址验证登录、店铺和知识库，核对已有业务记录。首次验证不要执行广告写入、发信或补跑任务。

## 配置与登录

- 新安装使用 `SELLER_OS_*`。原 `IVYEA_OPS_*` 配置可继续读取，启动过程不会改写旧配置文件。保持原 `SECRET`、`PASSWORD_HASH` 和数据路径，勿用示例值替换。如果新旧的账号、密钥或数据位置冲突，程序会指出变量名并停止启动。
- 常规设置同时存在两个前缀时使用新值。环境变量和文件配置混用时，建议每个设置只保留一处。旧 Cookie 在原签名密钥、域名和有效期内可用。重新登录签发新 Cookie，退出清除两个版本的 Cookie。
- 浏览器在同一站点首次载入时复制旧版偏好，保留原值，不覆盖新设置。待发指令沿用同一队列，避免重复发送。一次性交接消息不会复制，升级前请完成交接。
- 原有备份仍可在列表中查看。新备份使用 `seller-os-backup-` 前缀，自动清理只处理新前缀。

## 按平台切换

| 平台 | 检查要点 |
|---|---|
| Windows | 核对原目录的 `server\.env`、`data\` 和 `logs\`。保留这些内容，改用 `SellerOS.exe` 或相应的 SellerOS 启动脚本。多个副本并存时，核对快捷方式的目标路径。 |
| macOS | 新包为 `SellerOS.app`。旧包内可能存在 `Contents/Resources/server/.env`、`Contents/Resources/data` 或 `Contents/MacOS/data`。先核实实际使用的目录并保留完整旧包，再将原配置和数据接入新包。不要在空配置下直接首次启动。 |
| Linux | 旧目录可继续用。按原路径填写 `deploy/install.conf`，重新渲染模板，核对 `seller-os.service`、反向代理和定时任务，停用重复入口。新装默认路径为 `/opt/seller-os`。 |
| Docker Compose | 原 `.env` 不包含新版卷选项时，使用外部卷 `<原项目名>_ivyea-ops-data`。项目改名时在根目录 `.env` 中明确设置 `SELLER_OS_VOLUME=原物理卷全名` 和 `SELLER_OS_EXTERNAL_VOLUME=true`。按下方命令核对物理卷名。卷不存在时停止，勿以创建空卷替代。 |
| Docker 全新安装 | 安装器或 `.env.example` 中的 `SELLER_OS_VOLUME_SUFFIX=seller-os-data` 与 `SELLER_OS_EXTERNAL_VOLUME=false` 允许创建新卷。旧安装不要用示例文件覆盖原 `.env`。 |

### 核对 Docker 物理卷

在新版 Compose 目录中使用实际部署的项目名和配置文件。下面的命令只显示物理卷名。先和旧实例挂载在 `/app/data` 的卷名比对，再用 `docker volume inspect <物理卷全名>` 确认卷已存在。若启动时指定了 `-p` 或 `--env-file`，检查时也要传入相同参数。

```bash
docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["volumes"]["seller-os-data"]["name"])'
```

## 回退

停止 SellerOS，恢复原程序、启动配置和原数据挂载。若新版本已产生业务记录，先保存现有数据并核对差异，避免用旧备份直接覆盖。回到旧版后可能需要重新登录。确认旧版可用后再决定是否清理新版文件。
