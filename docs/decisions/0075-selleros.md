# 0075 SellerOS 独立命名与更新来源

日期 2026-12-16 · 已采纳

> 桌面分发、应用更新和依赖管理部分已由 [ADR-0076](0076-web-only.md) 取代。

## 背景

本项目从 [Hector-xue/IvyeaOps](https://github.com/Hector-xue/IvyeaOps) 独立维护。过去工作台名称也用在本地配置、会话签名、浏览器存储、部署路径和外部工具协议中。直接改掉所有字符串会让旧安装找不到数据，或者让智能体找不到工具。

## 决定

- 产品名称统一为 **SellerOS · 卖家操作系统**，简介为「AI 驱动的电商运营平台」。采用「流线 S」，以 [selleros.svg](../../client/public/selleros.svg) 为图形源。网页、主题蒙版、PNG、浏览器和 Windows 的 ICO、macOS 的 ICNS 使用同一轮廓。
- 仓库、服务和路径使用 `seller-os`，Python 标识和日志使用 `seller_os`，新配置使用 `SELLER_OS_*`。桌面打包入口为 `server/selleros_server.py`（已移除）。
- 工作台安装、更新和发布统一指向 `XiaoGuaiShow/seller-os`。目标仓库或对应版本的安装包不可用时，提示用户并停止更新，禁止从原项目下载替代包。源码更名、远端仓库改名和发布安装包分别执行。
- 内置智能体 IvyeaAgent 及其他外部服务沿用各自的名称、图标、地址和接口。工作台发版仍需解析 IvyeaAgent 的发布标签。

## 旧标识保留范围

| 用途 | 兼容策略 |
|---|---|
| 启动配置 | 在内存中读取 `IVYEA_OPS_*` 别名，保留旧文件。普通设置优先新值，关键身份、密钥或数据路径冲突时阻止启动，报错只列变量名。安装、部署和敏感信息检查也需要认识旧键。 |
| 登录与连接 | HTTP 和 WebSocket 兼容旧 Cookie 与签名，新 Cookie 存在时优先使用它，退出清除两种 Cookie。兼容旧桥接签名和旧 Android 客户端标识。 |
| 浏览器状态 | 首次载入复制旧偏好，不覆盖新值。待发指令共用原 `ivyea-ops.console.queue`，避免重复消费。一次性交接消息不复制。 |
| 文件和容器 | 保留旧审计目录、备份文件名和技能挂载标记的识别逻辑。旧 Compose 配置按外部卷读取原有数据，原卷不存在时停止。新装才创建新卷。 |
| 智能体和自动化 | 识别原 MCP 注册名、旧任务提示尾注和终端钩子标记。IvyeaAgent 提供的 `ivyea_ops_list_tools`、`ivyea_ops_call_tool` 和 `ivyea_ops_read_result` 是实际工具名，调用、提示和契约测试都保留这些拼写。 |
| 来源和历史 | 保留 README 署名、既有更新记录、[早期更名决定](./0006-rename-to-ivyeaops.md) 等历史 ADR，以及技能来源审计。 |

## 验收和发布前提

升级验证要覆盖原密码、会话有效期、退出、浏览器偏好、存量文件和物理卷名。按[升级与回退指南](../SELLEROS-UPGRADE.md)逐平台核对，切换时只允许一个版本访问原数据。

本次核对的独立依赖 IvyeaAgent `v1.16.12` 中，`policy.touches_workbench` 单独检查旧名称时可识别工作台，检查 `seller-os` 和 `SELLER_OS` 时未识别。涉及工作台的额外确认可能因此不同。发布前需核对所选依赖版本对新旧名称的识别，并实际复测确认流程。本次未改动上游依赖。
