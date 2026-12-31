# SellerOS · 卖家操作系统

**AI 驱动的电商运营平台**

[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Stars](https://img.shields.io/github/stars/XiaoGuaiShow/seller-os?style=flat&logo=github)](https://github.com/XiaoGuaiShow/seller-os/stargazers)
![Platform](https://img.shields.io/badge/platform-Web-lightgrey)

SellerOS 是面向亚马逊卖家的开源自托管工作台。广告巡检与优化、Listing 整套主图、市场调研、知识库，
用一句话交给 AI 去做；动真实店铺的每一步都要你点头。数据和密钥只留在你自己的机器上。

<p align="center">
  <img src="docs/assets/screenshot-console.png" alt="SellerOS 任务台" width="100%" />
  <br />
  <sub>在任务台发起广告诊断、市场调研或 Listing 分析，查看任务记录和交付文件。</sub>
</p>

- **经营分析**：销售、流量、广告、利润按天存在本机，任意时间段对比上一期，按 ASIN / 店铺下钻，可导出。
- **广告**：经领星官方 OpenAPI 接入，多店铺广告看板、优化引擎、搜索词巡检；改竞价、加否词先进待审批，人工确认才执行。
- **Listing**：一张白底图锁定产品真值，整套主图 / A+ 一次直出，逐张质检、人工复核后交付；一键翻译成多站点语言。
- **自托管**。管理员在服务器上部署一次，团队通过浏览器使用同一个工作台。业务数据由部署方管理。
- **浏览器访问**。管理员完成部署后，保存手头的工作并刷新页面即可使用新功能。

---

## 界面预览

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-bi.png" alt="经营分析 · 总览" width="100%" />
      <br />
      <sub><strong>经营分析</strong>：销售、广告、利润放在一张指标面板里，点哪个指标画哪条线，叠上一期对比</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-cockpit-ads.png" alt="我的店铺 · 广告" width="100%" />
      <br />
      <sub><strong>我的店铺</strong>：广告花费、ACOS 与目标对比，异常活动直接给出处理建议</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-listing-main-images.png" alt="Listing 工作台 · 视觉套图" width="100%" />
      <br />
      <sub><strong>Listing 工作台</strong>：整套主图逐张质检、人工核对后交付</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-approvals.png" alt="待审批" width="100%" />
      <br />
      <sub><strong>待审批</strong>：AI 要动真实数据时停下来问你，同意了才执行</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-capabilities.png" alt="能力市场 · 技能" width="100%" />
      <br />
      <sub><strong>能力市场</strong>：把好用的方法固化成技能，在任务台一句话调用</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/assets/screenshot-knowledge.png" alt="知识库 · 知识卡" width="100%" />
      <br />
      <sub><strong>知识库</strong>：团队打法、政策、税务资料集中管理，AI 回答时引用</sub>
    </td>
  </tr>
</table>

> 截图使用演示数据，不含任何真实店铺信息。

---

## 功能一览

| 板块 | 能做什么 |
|---|---|
| **任务台** | 用一句话交代任务：广告巡检、竞品分析、出图、写周报……AI 自己调工具做完，产物可下载 |
| **自动化** | 按业务线看 AI 在跑哪些活：类目机会扫描、广告巡检、否词周清理、库存预警、补货建议、买家来信分类与起草……每项写明状态、完成多少、几条在等你 |
| **收件箱 / 待审批** | 待确认的操作、工单、买家来信、数据源故障、ASIN 异动集中到一处；写操作先停下来等你确认 |
| **能力市场** | 技能、MCP 数据源、外部智能体统一管理；一句话生成新技能 |
| **经营分析** | 销售、流量、广告、利润的总览与明细，对比上一期，导出 CSV |
| **市场看板** | 大盘、关键词、竞品监控、自有 ASIN（Sorftime） |
| **我的店铺** | 广告看板与优化建议、利润、库存与补货、促销日历、工单（领星） |
| **Listing 工作台** | 采集 → 文案（标题 / 五点 / 描述）→ 整套主图与 A+ → 交付 |
| **一键图片翻译** | 一套图批量翻译成多站点语言，产品、版式、配色不变 |
| **市场调研 / 打法推荐 / 分析工具** | 关键词与类目洞察、品类打法、ASIN 深度审计、搜索词诊断、评论聚类 |
| **知识库工作台** | 上传、编辑、检索；治理中心做变更审核、时效看板、冲突检查 |
| **AI 用量与账号** | 查看订阅额度、重置时间和 Token 用量。管理员可管理账号并查看最近的 AI 调用 |
| **外部智能体** | 使用 Claude Code、Codex 等命令行工具，管理项目文件和会话 |

每个板块的用法见 [`docs/USAGE.md`](docs/USAGE.md)。

---

## 快速开始

**团队成员**直接打开管理员提供的网址，使用自己的 TradeOS 账号登录，无需在电脑上安装 SellerOS。

**管理员**初次部署可以在 Linux 或 macOS 上运行以下命令。请准备好 Git、Python 3.12+ 和 Node.js 22.12+。

```bash
git clone https://github.com/XiaoGuaiShow/seller-os.git
cd seller-os
bash scripts/install.sh
# 按 docs/CONFIG.md 在 server/.env 配置 TradeOS 统一登录并接入 HTTPS
bash scripts/start.sh
```

打开已配置的 SellerOS HTTPS 地址，浏览器会自动通过 TradeOS 验证身份。首次使用可在 TradeOS 注册。进入工作台后，在「系统配置 → 连接」中设置 AI 模型和所需的数据源。

- 已有 IvyeaOps 实例请先阅读[迁移与回退](docs/SELLEROS-UPGRADE.md)，保留登录配置和原始数据。
- 团队共享和容器部署见[部署指南](docs/INSTALL.md)。遇到问题可查阅[故障排查](docs/TROUBLESHOOTING.md)。

---

## 团队使用

- 所有成员通过 TradeOS 统一登录，进入同一套工作台。会话、自动化、店铺和业务配置按账号隔离。
- 仅绑定的统一 admin 可以分配个人功能权限，管理共享智能体、自动化模板和终端等主机功能。主机权限与个人数据归属分开核验，详见[配置项参考](docs/CONFIG.md)。
- **审计流水**：谁在哪个板块做了什么都有记录，凭据自动脱敏。
- **写操作护栏**：领星写操作默认关闭；开启后受店铺白名单、单次改动幅度上限、多模型复核与人工确认约束。

配置项、模型接入、领星对接、备份与部署见 [`docs/CONFIG.md`](docs/CONFIG.md)、
[`docs/lingxing-erp-guide.md`](docs/lingxing-erp-guide.md)、[`docs/OPERATIONS.md`](docs/OPERATIONS.md)。

---

## 二次开发

后端 FastAPI（Python），前端 React + Vite（TypeScript），后端直接托管前端构建产物。
前后端按板块拆分，路由、服务、页面一一对应，新增一个板块就是加一组这三样再挂到导航上。
目录结构与开发约定见 [`AGENTS.md`](AGENTS.md) 和 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

---

## 交流与反馈

请先查阅[故障排查](docs/TROUBLESHOOTING.md)。报告问题时，请附上浏览器、复现步骤和可选的服务器构建信息，去掉账号、密钥与业务数据。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

---

## 安全须知

- `server/.env`、`data/` 已加入 gitignore，**切勿提交**；备份时别漏 `data/.master.key`（配置里的密钥靠它解密）。
- 请谨慎授予管理员和外部智能体权限。智能体可在服务账号的权限范围内读写文件和运行命令。
- 威胁模型和漏洞报告方式见 [SECURITY.md](SECURITY.md)。

---

## 致谢

SellerOS 基于 [Hector-xue / IvyeaOps](https://github.com/Hector-xue/IvyeaOps) 独立维护，保留原作者和贡献者的工作记录。内置智能体 **SellerAgent** 使用 [IvyeaAgent](https://github.com/Hector-xue/ivyea-agent) 运行时。SellerOS 在自己的安装副本中扩展了工作台名称的审批识别，详见 [ADR-0081](docs/decisions/0081-seller-agent.md)。

- CloudCLI UI (https://github.com/siteboon/claudecodeui) —— 「外部智能体」板块移植自该项目（AGPL-3.0）。本项目对其做了修改，并非 CloudCLI UI 原版。
- [Hermes Agent](https://github.com/NousResearch/hermes-agent)（NousResearch）—— 可选的外部智能体，作为独立程序调用，未内置其源码。
- FastAPI · React · Vite · xterm.js 等开源项目。

## 许可证

[AGPL-3.0](LICENSE)。可自由使用、修改、自托管；若修改后作为网络服务提供给他人使用，须向这些用户提供对应源码（第 13 条）。
版本变更见 [CHANGELOG.md](CHANGELOG.md)。
