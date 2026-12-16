# 生产环境部署

团队成员只需在浏览器打开服务地址。以下操作由服务器管理员执行。已有部署先按[迁移与回退指南](SELLEROS-UPGRADE.md)核对数据路径、密钥和备份。

Linux 快速试用可在仓库根目录依次执行 `bash scripts/install.sh` 和 `bash scripts/start.sh`。安装脚本创建虚拟环境、安装依赖、构建网页，并在没有启动配置时生成 `server/.env`。服务启动后，在同一台机器访问 `http://127.0.0.1:8001`。

下文介绍手动部署 Linux、nginx 和 systemd 的方式。将 `ops.example.com` 替换为自己的域名。使用容器可直接查看 [Docker Compose](#docker-compose)。

## 0. 前置依赖

确认 Python 至少为 3.12，Node.js 至少为 22.12，并能使用 npm。发行版默认版本可能较旧，请另行安装符合要求的运行时。已有环境先保留旧虚拟环境和锁文件，在独立目录验证新依赖。升级方式和内置技能更新见 [ADR-0083](decisions/0083-skills-mcp-v2.md)。

```bash
# 安装系统依赖（以 CentOS/RHEL/Fedora 为例，其他发行版自行调整）
sudo dnf install -y git python3.12 python3.12-pip nodejs npm nginx certbot \
                    python3-certbot-nginx gettext

# 选一个目录克隆仓库
sudo mkdir -p /opt && cd /opt
git clone https://github.com/XiaoGuaiShow/seller-os.git
cd seller-os
```

## 1. 后端

依赖装进独立虚拟环境（避免污染系统 Python，也绕开 Debian/Ubuntu/Fedora 的
`externally-managed-environment` 限制）：

```bash
cd server
python3.12 -m venv .venv  # 使用更高版本时换成对应解释器
.venv/bin/pip install -r requirements.txt
```

使用本机 SellerAgent 时，在全新虚拟环境中安装项目指定的依赖。已有远程服务可以跳过这一步，登录后前往「系统配置 → 连接 → AI 模型 → SellerAgent 服务」填写服务地址和认证信息。

```bash
ref="$(cat ../deploy/ivyea-agent.ref)" && test -n "$ref" &&
  .venv/bin/python -m pip install "git+https://github.com/Hector-xue/ivyea-agent.git@${ref}" &&
  .venv/bin/python -I -B ../scripts/seller_agent_compat.py --apply
```

SellerAgent 使用 IvyeaAgent 运行时。上面的命令只适用于 SellerOS 专用虚拟环境。安装脚本和仓库 Dockerfile 已集成补丁，已有独立服务、第三方镜像及版本变更见[运维说明](OPERATIONS.md#ai-智能体)。切换前务必核对实际启动命令来自已验证的安装目录。

仅在全新部署时生成密钥。已有部署继续使用原配置。

```bash
test ! -e .env && cp .env.example .env

# 会话签名密钥
.venv/bin/python -c "import secrets; print('SELLER_OS_SECRET=' + secrets.token_urlsafe(32))"
# 把这行粘进 .env

# 管理员密码
PYTHONPATH=. .venv/bin/python -m app.core.hashpw
# 把输出的 SELLER_OS_PASSWORD_HASH=... 粘进 .env
```

编辑 `.env`：

- `SELLER_OS_USER` —— 管理员登录名
- `SELLER_OS_ALLOWED_ORIGINS=https://ops.example.com` —— 你的公网地址
- `SELLER_OS_COOKIE_DOMAIN=` —— 留空即可，除非需要子域共享
- `SELLER_OS_DEV=0` —— 生产模式

## 2. 前端

```bash
cd ../client
npm ci
npm run build
```

产物在 `client/dist/`，由 FastAPI 直接托管。

## 3. 渲染部署模板

```bash
cd ..
cp deploy/install.conf.example deploy/install.conf
$EDITOR deploy/install.conf
# 至少设置 SERVER_NAME=ops.example.com、INSTALL_DIR=/opt/seller-os
# 并把 PYTHON_BIN 指向 server/.venv/bin/python

bash scripts/render-deploy.sh
# → 把 nginx / systemd / cron.d 模板渲染到 deploy/dist/
```

## 4. DNS + certbot

在你的 DNS 服务商处，为 `ops.example.com` 添加一条指向服务器公网 IP 的 A 记录。
等 `dig ops.example.com` 能解析到该 IP 后：

```bash
sudo certbot certonly --nginx -d ops.example.com
# 若 nginx 还没起来：
# sudo certbot certonly --standalone -d ops.example.com
```

## 5. 安装渲染好的配置

```bash
# nginx
sudo cp deploy/dist/nginx/seller-os.conf /etc/nginx/conf.d/
sudo nginx -t && sudo systemctl reload nginx

# systemd
sudo cp deploy/dist/systemd/seller-os.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now seller-os.service

# CPU 告警 cron（可选，建议开启）
sudo mkdir -p /var/log/SellerOS
sudo cp deploy/dist/cron.d/seller-os-cpu-alert /etc/cron.d/
```

## 6. 冒烟测试

```bash
# 本地健康检查
curl -sS http://127.0.0.1:8001/api/health

# 公网地址
curl -sSI https://ops.example.com/ | head -5
```

浏览器打开 `https://ops.example.com`，登录后进入「系统配置」：最上面那排连接卡
会写明每项连没连上、出错时是哪一类错和下一步怎么做；更细的逐项状态在
「运维 → 系统状态」。

## Docker Compose

以下步骤仅用于全新部署。在仓库根目录准备 `.env`，设置管理员密码 `ADMIN_PASSWORD`、固定会话密钥 `SELLER_OS_SECRET`、访问端口 `PORT` 以及与实际访问地址相符的 `SELLER_OS_ALLOWED_ORIGINS`。不要提交此文件。原有部署必须保留原卷和配置，详见[核对 Docker 物理卷](SELLEROS-UPGRADE.md#核对-docker-物理卷)。

```bash
test ! -e .env && cp .env.example .env
# 编辑 .env 完成上述配置后再继续
docker compose config --quiet
docker compose up -d --build
```

默认端口为 8080。请限制访问范围，团队共享通过 HTTPS 反向代理。Compose 将工作台数据挂载在 `/app/data`。默认容器中的 SellerAgent 使用 `/root/.ivyea`，这个路径不在工作台数据卷内。需要保留本机智能体数据时，请提前单独配置持久挂载与备份，已有容器重建前先核实其中的文件。

## 部署变更与回退

1. 核对目标提交、运行目录、数据和备份，等当前任务完成。把选定的 SellerOS 源码放入准备部署的目录，不要覆盖原配置、数据或自定义技能。
2. 源码部署在 `client` 目录运行 `npm ci && npm run build`。前端单独变更时，用新的 `client/dist` 替换站点资源，保留旧页面仍需加载的哈希文件。后端变更时在 `server` 目录运行 `.venv/bin/python -m pip install -r requirements.txt` 并重启对应服务，例如 `sudo systemctl restart seller-os.service`。模板如有变化，按上文重新渲染并核对差异。
3. 容器部署先确认项目名和物理卷，再用已核对的源码、原环境文件和相同 Compose 参数重建服务。不要移除原数据卷。
4. 确认 `/api/health`、登录、店铺记录和 AI 连接正常，通知用户保存工作并刷新网页。异常时按[回退步骤](SELLEROS-UPGRADE.md#回退)恢复原服务。

## 常见问题排查

- **登录 403 / “origin not allowed”** —— `.env` 里的 `SELLER_OS_ALLOWED_ORIGINS`
  没包含浏览器实际访问的地址。加进去后 `systemctl restart seller-os`。
- **nginx 返回 502** —— 看 `systemctl status seller-os` 和
  `journalctl -u seller-os -n 50`。多半是缺 Python 依赖或 PYTHONPATH 不对。
- **Cookie 不生效** —— 如果你用的子域和配置的不一致，把 `SELLER_OS_COOKIE_DOMAIN`
  设成共同的上级域（如 `.example.com`）。
- **systemd `Restart=on-failure` 反复重启** —— 通常是 `.env` 语法错误（值里有未加
  引号的空格）。在 shell 里 `set -a; . .env; set +a` 可复现解析错误。
