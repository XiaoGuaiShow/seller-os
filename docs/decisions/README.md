# 架构决策记录（ADR）

每份文件记一个决策：当时的背景、决定了什么、为什么这么选、后来付出了什么代价。

git log 记得住「改了什么」，记不住「为什么不选另一条路」。这个目录补的就是后者。

## 什么时候写一份新的

- 选了 A 方案而否掉了 B 方案，且这个选择会长期影响后面的代码
- 引入或移除一个重量级依赖
- 改变了某个东西的边界（谁负责什么、数据从哪来）
- 踩了一个坑，而这个坑的根因值得让未来的自己记住

日常改 bug、加功能不用写 —— 那些看 [CHANGELOG](../../CHANGELOG.md) 和
维护者本机私有的开发时间线。

## 索引

| 编号 | 决策 | 日期 |
|---|---|---|
| [0001](./0001-self-hosted-web-workbench.md) | 做成自托管 Web 工作台，而不是桌面软件 | 2026-04-19 |
| [0002](./0002-own-the-frontend.md) | 放弃反向代理别人的 Dashboard，自己拥有整个前端 | 2026-05-03 |
| [0003](./0003-unify-under-one-workbench.md) | 所有 Web 能力收编到一个工作台 | 2026-05-09 |
| [0004](./0004-five-step-dev-flow.md) | 五步开发流：未经确认不得跳步写代码 | 2026-05-12 |
| [0005](./0005-agpl-license.md) | 许可证选 AGPL-3.0 | 2026-06-07 |
| [0006](./0006-rename-to-ivyeaops.md) | 更名 ops-hub → IvyeaOps | 2026-06-03 |
| [0007](./0007-lingxing-gateway.md) | 领星 ERP 走自建网关，写操作一律人工确认 | 2026-06-04 |
| [0008](./0008-lockfile-public-registry.md) | package-lock 必须指向公共 registry | 2026-06-08 |
| [0009](./0009-build-own-agent.md) | 自己做 agent，而不是一直依赖外部 CLI | 2026-06-16 |
| [0010](./0010-knowledge-base-front-door.md) | 知识库前门从 GBrain 切到 IvyeaAgent | 2026-07-10 |
| [0011](./0011-agent-chat-reliability.md) | 会话可靠性：断链不重发，改轮询落盘结果 | 2026-07-16 |
| [0012](./0012-sorftime-contract.md) | 外部数据源的真实契约要用测试钉住 | 2026-07-29 |
| [0013](./0013-drop-hermes-from-auto-paths.md) | 自动链路全面去 Hermes，统一走 IvyeaAgent | 2026-08-06 |
| [0014](./0014-drop-gbrain.md) | 彻底摘掉 GBrain | 2026-08-16 |
| [0015](./0015-fold-assistant-and-imagegen-into-console.md) | AI 问答与 AI 生图并入任务台 | 2026-08-17 |
| [0016](./0016-sync-hub-skills-into-agent.md) | Skill 中心的 amazon 技能注册进 IvyeaAgent 技能库 | 2026-08-17 |
| [0017](./0017-lucent-theme-shares-quiet-shape-layer.md) | 琉璃主题复用静谧的形状层，只加材质/高度/动效/排版 | 2026-08-21 |
| [0018](./0018-token-stats-count-cache-tokens.md) | Token 统计把缓存计入总量，并接入 IvyeaAgent / DeepSeek Harness | 2026-08-21 |
| [0019](./0019-bundle-webfonts.md) | 界面字体自带字库，直接放 public/fonts | 2026-08-21 |
| [0020](./0020-attached-image-readout-belongs-to-the-user-message.md) | 附图的文字版归属于 user 消息，不再塞进 system | 2026-08-21 |
| [0021](./0021-model-switch-is-per-session-not-global.md) | 任务台切模型只影响当前会话，改全局是另一条明路 | 2026-08-21 |
| [0022](./0022-subscription-login-in-the-web-ui.md) | 订阅制模型的登录搬进网页，且只给管理员 | 2026-08-21 |
| [0023](./0023-dock-renders-the-console-itself.md) | 悬浮球不再自己实现对话，直接渲染任务台 | 2026-08-21 |
| [0024](./0024-one-feishu-config-two-places-to-land.md) | 飞书只填一次；凭据落两处，看门狗那份不许依赖 agent | 2026-08-23 |
| [0025](./0025-scrape-without-docker.md) | Listing 采集去掉 Docker，兜底改用本机浏览器 | 2026-08-23 |
| [0026](./0026-cockpit-daily-ops-panels.md) | 驾驶舱接日常运营数据：促销倒计时、广告看板、小幅止血直调走快车道 | 2026-08-23 |
| [0027](./0027-a-turn-reads-as-it-happened.md) | 一轮任务按发生顺序读（正文与工具交错），直播和刷新后是同一个东西 | 2026-08-27 |
| [0028](./0028-you-can-talk-to-a-running-turn.md) | 任务跑着的时候不该闭麦：追加指令、真停止、选项卡、正在跑的标记、时刻 | 2026-08-28 |
| [0029](./0029-merge-lingxing-into-cockpit.md) | 领星 ERP 并入运营驾驶舱：同一个工单系统不该跨两个板块 | 2026-08-29 |
| [0030](./0030-show-image-reuses-workspace-binding.md) | Agent 给用户看图，权限复用「工作区绑目录」 | 2026-08-30 |
| [0031](./0031-uploads-default-to-this-conversation.md) | 上传的文件默认只属于这次对话 | 2026-08-30 |
| [0032](./0032-drop-restated-drafts.md) | 模型把同一段整段重抄时，只留最后一份（逐字前缀判据） | 2026-09-02 |
| [0033](./0033-console-artifacts-are-addressed-by-id.md) | 任务台产物按 id 寻址，路径永不来自前端；html 永不 inline | 2026-09-10 |
| [0034](./0034-custom-mcp-data-sources.md) | 自定义 MCP 数据源做成注册表+映射配置，内置三家保持写死 | 2026-09-10 |
| [0035](./0035-artifacts-live-under-the-answer.md) | 产物卡片挂在回答下面；命令写出来的文件也要记 | 2026-09-10 |
| [0036](./0036-board-consolidation.md) | 板块收缩：一件事只留一个入口 | 2026-11-29 |
| [0037](./0037-ivy-default-theme.md) | 默认主题换成「常春藤」，与 Ivyea 全系列站点同色 | 2026-11-29 |
| [0038](./0038-inbox-and-store-insights.md) | 收件箱只聚合不复制；店铺数据连不上时退回旧缓存并照实说 | 2026-11-29 |
| [0039](./0039-bi-warehouse.md) | 经营分析：领星「产品表现」按天入本地数据仓 | 2026-11-29 |
| [0040](./0040-design-system-v2.md) | 界面规范 v2：一层设计系统样式收敛全部板块 | 2026-11-29 |
| [0041](./0041-design-system-v3-craft.md) | 界面规范 v3：精装组件与逐页重排 | 2026-11-29 |
| [0042](./0042-ivy-palette-contrast.md) | 常春藤 v3.1 配色：拉开底 / 卡 / 字的层次 | 2026-11-29 |
| [0043](./0043-connection-center.md) | 系统配置改成连接中心：首屏连接卡 + 折叠项 | 2026-11-29 |
| [0044](./0044-buyer-mail.md) | 买家来信：IMAP 只读收亚马逊邮件，回复只能人点发送 | 2026-11-29 |
| [0045](./0045-automation-steps.md) | 「定时任务」升级为「自动化」：环节、五态、试运行只给会写的环节 | 2026-11-29 |
| [0046](./0046-console-capabilities-from-routes.md) | 任务台能力从业务接口自动生成 | 2026-11-30 |
| [0047](./0047-console-evals-on-fixed-data.md) | 任务台评测：真模型 + 隔离环境 + 固定假数据 | 2026-11-30 |
| [0048](./0048-result-cards-known-fields-only.md) | 结果卡片只画认识的字段 | 2026-11-30 |
| [0049](./0049-automation-reports-engine.md) | 自动化：程序取数和判断，AI 只看算好的数 | 2026-12-01 |
| [0050](./0050-three-model-slots.md) | 模型只有三槽：主脑、看图、生图 | 2026-12-01 |
| [0051](./0051-external-agents-only-driven.md) | 外部智能体只列有驱动的 | 2026-12-01 |
| [0052](./0052-product-selection-sop.md) | 选品分析：SOP 每一步由程序取数打分，AI 只写解读 | 2026-12-02 |
| [0053](./0053-visual-refine-layer.md) | v4 精装层：refine.css 收口字重、字体、圆角、按钮和图标 | 2026-12-02 |
| [0054](./0054-color-and-dataviz.md) | v4.1 配色与图表：中性色收回纯灰，颜色交给品牌和数据（家族色、柱图、占比条） | 2026-12-02 |
| [0055](./0055-source-health.md) | 数据源健康：接口契约每天比、金丝雀每周跑、解析为空即上报；修 Sorftime 2026 年 6 处静默失效 | 2026-12-02 |
| [0056](./0056-insight-report-engine.md) | 统一报告引擎：市场调研 / 打法推荐 / 深度分析改为程序算数、AI 只解读的后台任务；查实 Sorftime 金额为站点本币等口径 | 2026-12-02 |
| [0057](./0057-multi-erp-accounts.md) | 真·多店铺：一个实例接多个领星账号（全局 SID 偏移、网关分发、跨账号写拒绝）；其它 ERP 复用业务层只换适配器 | 2026-12-03 |
| [0058](./0058-mcp-oauth-helium10.md) | MCP 数据源支持 OAuth 登录（发现 / 动态注册 / PKCE / 自动续期）；预置 Helium 10 | 2026-12-03 |
| [0059](./0059-keyword-strategy-and-agent-tools.md) | 关键词策略（程序分组、否定词、出价压线、批量表）；Agent 毛利拆解 / 关键词策略 / 上架可行性三件工具 | 2026-12-03 |
| [0060](./0060-one-row-header-and-white-theme.md) | 页头全站一行吸顶、放不下逐级收紧不折行；默认主题改为常春藤·白；经营分析表格压缩 | 2026-12-03 |
| [0061](./0061-chunk-load-resilience-and-delivery.md) | 分块加载失败自愈（lazyRetry + 自动刷新一次）；构建不清空 dist；/assets 强缓存 + nginx gzip；背景画只给 classic 皮肤 | 2026-12-08 |
| [0062](./0062-layering-and-decoupling.md) | 分层解耦：路由只做传输层、业务层不认识 HTTP（ServiceError / ContractError）、前端只走 api 层、不留兼容转发；后端与前端分层守卫测试 | 2026-12-08 |
| [0063](./0063-pluggable-global-agent.md) | 全局智能体可插拔：AgentBackend 协议 + 注册表；ops MCP 当共享层（知识库/记忆/技能对所有智能体通用）；能看图就由全局智能体看；任务台外部智能体桥（ops 自存 ext- 会话、流式 + 原生续聊、断开不打断；Claude 经 stdin 控制协议真审批 / 提问卡 / 插话，接不上的按只读并说明） | 2026-12-09 |
| [0064](./0064-agent-capabilities-not-identities.md) | 调用方只认能力不认是哪一家：Capabilities 加 builtin_shared / model_override / native_console / native_knowledge / vision_chain；审计统一执行器 audit_runner（只调 run_task，停止 = 取消协程由适配器真停）；适配器只经 ops_port 要 ops 的东西；前后端守卫（禁按 id 分叉、适配器不往上依赖、Console.tsx ≤400 行） | 2026-12-09 |
| [0065](./0065-keyword-strategy-reads-the-product.md) | 关键词策略先读懂产品（画像：AI 抽取 + 程序核实出处）再逐词核对（程序挡属性冲突 + AI 判其余），冲突词进否定（词组 / 精准按是否误伤自动选）；数据源走 KeywordSource 协议、分析智能体可选；Listing 采集 Sorftime 兜底读 product_content、全空就失败并写明原因 | 2026-12-09 |
| [0066](./0066-theme-family-zhumo-and-quota-monitor.md) | 主题家族（`family` + `[data-family]`，守卫测试防手抄成员 id 和透色）+ 朱墨主题（一屏只亮一处朱红）；AI 命令行额度监控只走各家官方命令行的本地接口（零 OAuth），后台随机 20–40 分钟、阈值进收件箱、通知默认不开 | 2026-12-09 |
| [0067](./0067-zhumo-own-family-browser-tabs-fab-accessories-keyword-sources.md) | 朱墨独立成家（`family: zhumo` + 自己的令牌和全站皮肤，不读 `--rf-*`，通用组件只认 `--x-data/--x-hatch` 等通用令牌）；页内标签做成居中的浏览器标签（右栏溢出要让 useHeaderFit 量得到）；悬浮标挂件槽（浮标发布位置、挂件注册、外壳渲染，三方互不认识）；关键词数据源 Sorftime / Helium 10 / 西柚可插拔；自动配置三个候选择优 | 2026-12-09 |
| [0068](./0068-report-agent-and-source-pickers-dashboard-presets-quota-used.md) | 报告的「谁来写」「从哪取数」由引擎统一收（`jobs.clean_params`，智能体经 ContextVar 下发，`Kind.sources/source_note` 声明可用源）；竞品反查 / Listing 改写取数挪到 `deep_inputs`；看板认得的数据源 = 按域名的提示表 `custom_source_presets`（真调验证，不是写死）；自定义源限流自学；额度一律显示已用 + 各家标志注册表 | 2026-12-10 |
| [0069](./0069-audit-follows-global-sources-tool-glyphs-logo-tone.md) | 审计「跟随全局」就是全局智能体（`audit_default_runner` 进 RETIRED）；ASIN 审计数据源 = 提示词里的偏好 + 标出处，选品数据源按 SOP 必需能力判定、缺的灰显；分析工具图标自绘注册进 Icon；Logo 色调是主题属性（mask 着色、可锁回品牌绿）；额度长条贴边横排 | 2026-12-10 |
| [0070](./0070-selection-adapters-h10-xiyou-dashboard-preset-layering-fab-stack.md) | 选品数据源改注册表 + 每家一个适配器（Helium 10 / 西柚接上，类目报告由 Top100 现算 `selection/topn`，机会池口径照实标、只有销量不打分）；看板补数随提示表即时生效（`runtime_spec` 只加不改：`totals` / `also` / `per`、新能力 `home_market_sales_series`、导入历史按列 UPSERT）；额度长条贴边仍上下叠（球让出预留高度）；部分取代 0069 | 2026-12-10 |
| [0071](./0071-zhumo-only-browser-tabs-quota-pop-follows-fab-xiyou-insight-option.md) | 浏览器式页头标签只属于朱墨（其它主题恢复原样、守卫测试）；额度弹窗订阅 `useFabPos` 跟着浮标、按半屏左右对齐；选品数据源可登记「附加项」`sources.Option`（勾上才解锁能力、计入估算、出现对应步骤），西柚「类目洞察」约 550 积分、整个类目口径单独成卡不进打分；更正 0070：西柚没有买家声音 | 2026-12-10 |
| [0072](./0072-source-all-option-zhumo-default-tab-strip-color-only.md) | 数据源下拉第一项「全部已接的」统一选品 / 市场调研 / 打法推荐 / 关键词策略（默认那家出报告 + 其余已接的交叉验证；选一家只用一家；定义只在 `cross_source.ALL` + `lib/sourceScope`），删掉问询小窗，打法新流程补交叉验证；灰底标签条只给朱墨、标签样式全主题保留（部分取代 0071）；朱墨设为默认（迁移 v6 白名单）、Logo 枯叶深棕（`logo: theme`）；朱墨胶囊选择器字对齐 SheetSelect；系统配置智能体成卡；验证台迁移版本号不再写死 | 2026-12-10 |
| [0073](./0073-cli-subscription-accounts-switch.md) | AI 命令行多账号：存几个订阅账号、额度用完一键切换（只换当前生效的登录，对话 / 记忆 / 正在跑的任务不动）；新账号在临时目录里网页登录（不先退出当前号）；切换先存回续期后的登录、核对不上就回滚；当前账号只认生效登录里的账号 UUID；默认什么都不做、自动切换默认关；细化 0066 的凭据边界（整份原子搬运、只读标识字段） | 2026-12-13 |
| [0074](./0074-resume-after-usage-limit.md) | 撞到额度上限后自动接着做：适配器只认出来（kind=limit），换号 / 等重置由账号库登记进智能体层；任务台同一轮换号续跑、没号就排到重置后自动续一轮；后台报告换号重跑；终端会话靠 Claude Code 的 StopFailure 异步唤醒钩子（默认不装，走文件不走 HTTP）；Codex 进多账号（只换 auth.json、设备码登录、codex login 会删现有登录） | 2026-12-15 |
| [0075](./0075-selleros.md) | SellerOS 独立命名与更新来源，保留旧部署和智能体协议兼容 | 2026-12-16 |
| [0076](./0076-web-only.md) | SellerOS 仅通过浏览器使用，服务器管理员统一部署应用并管理 IvyeaAgent | 2026-12-16 |
| [0077](./0077-ivy-workbench-defaults.md) | 网页首次加载统一启用常春藤·绿和任务台，保留后续手动选择 | 2026-12-16 |
| [0078](./0078-release-from-main.md) | 正式发版先提交并通过 PR 合并到 main，再按合并后的提交构建和部署 | 2026-12-16 |
| [0079](./0079-windows-zoneinfo.md) | Windows 服务器显式安装 tzdata，供站点和额度重置时间解析使用 | 2026-12-16 |
| [0080](./0080-company-knowledge.md) | 企业知识按编号同步，预览确认后写入本机知识库，保留固定版本的原文与历史 | 2026-12-16 |
| [0081](./0081-seller-agent.md) | 内置智能体显示为 SellerAgent，在 SellerOS 的安装副本中扩展审批名称识别 | 2026-12-16 |
| [0082](./0082-product-evidence.md) | 通过现有企业依据入口按完整型号只读查询产品资料，区分卡片引用与原件读页 | 2026-12-16 |
| [0083](./0083-skills-mcp-v2.md) | 升级 MCP 与广告技能，按文件比对并手动更新内置副本 | 2026-12-16 |
| [0084](./0084-listing-review.md) | 按销售子体审核 Listing（专用流程已由 0085 撤销） | 2026-12-17 |
| [0085](./0085-retire-listing-review.md) | 移除独立的 Listing 事实审核流程，沿用原有分析、文案和图片质检 | 2026-12-17 |
| [0086](./0086-retire-web-terminal-and-host-monitor.md) | 下线独立网页终端和主机运维功能，保留 AI 用量与账号管理 | 2026-12-17 |
| [0087](./0087-single-ivy-workbench.md) | 只维护常春藤·绿和任务台布局，保留字号和侧栏偏好 | 2026-12-17 |
| [0088](./0088-orca-quota.md) | 只读显示宿主机 Orca 的额度，账号管理保留在各自环境 | 2026-12-17 |
| [0089](./0089-host-codex-switch.md) | 允许管理员手动选择本机新启动的 Codex 所用账号 | 2026-12-17 |
| [0090](./0090-product-sales-lookup.md) | 用登记的 MSKU 或 ASIN 查资料，按店铺记录核对套装部件 | 2026-12-17 |
| [0091](./0091-host-text-agents.md) | 本机文本智能体与服务端智能体分开管理 | 2026-12-17 |
| [0092](./0092-product-cache.md) | 产品资料在内存中复用 5 分钟，批量读取缺少的部件卡 | 2026-12-17 |
| [0093](./0093-workbench-width.md) | 工作台使用可用全宽，字段与长文各自限制行长 | 2026-12-17 |
| [0094](./0094-subscription-model-catalog.md) | 任务台、系统配置和能力市场共享按服务端登录隔离的订阅模型清单 | 2026-12-17 |
| [0095](./0095-model-access.md) | 管理员统一控制 SellerAgent 服务商、型号与本机文本入口 | 2026-12-17 |
| [0096](./0096-ads-monthly-fx.md) | 广告看板按领星账号和报表月份折算跨店金额 | 2026-12-17 |
| [0097](./0097-indigo-workbench.md) | 靛蓝交互色与业务状态、图表系列分开，统一白色侧栏和冷灰工作区 | 2026-12-17 |
| [0098](./0098-ads-types.md) | 广告看板汇总三类广告，预算操作限于商品推广 | 2026-12-17 |
| [0099](./0099-text-model-directory.md) | 按来源和型号选择文本模型，保留会话边界 | 2026-12-17 |
| [0100](./0100-backup-integrity.md) | 逐库生成快照，恢复只用新目录 | 2026-12-17 |
| [0101](./0101-local-codex-images.md) | 在已有 Mac 执行通道中单独授权本机 Codex 生图 | 2026-12-17 |
| [0102](./0102-antigravity-desktop-chat.md) | Antigravity 文本请求使用独立的桌面会话，工具权限由桌面端管理 | 2026-12-17 |
| [0103](./0103-ads-cache-refresh.md) | 广告看板复用自动化预热，按业务日更新日报和汇率 | 2026-12-17 |
| [0104](./0104-direct-image-generation.md) | 直连对话按所选来源生成图片，保留全局出图设置 | 2026-12-17 |
| [0105](./0105-daily-backup-retention.md) | 每日自动备份保留一份，发版不创建数据副本 | 2026-12-17 |
| [0106](./0106-shared-typography.md) | 网页共用一套字体和字号，保留浏览器缩放 | 2026-12-17 |
| [0107](./0107-company-evidence.md) | 企业知识按本轮问题选取，营销技能与分析解读复用现行正文 | 2026-12-18 |
| [0108](./0108-linked-knowledge.md) | 按路径与技能限定关联知识，区分内置覆盖、企业清单和来源时效 | 2026-12-18 |
| [0109](./0109-tabbed-page-headers.md) | 带标签的页头按内容分配空间，共用选中线和窄屏导航 | 2026-12-18 |
| [0110](./0110-knowledge-source-review.md) | 按文件补充企业依据，单独检查动态官方页面 | 2026-12-18 |
| [0111](./0111-suite-procurement-trace.md) | 通过专用只读 MCP 按店铺追踪采购单、发货单和货件物流 | 2026-12-18 |
| [0112](./0112-fba-coverage.md) | 按分站近 30 天销量估算 FBA 可售天数，分开显示覆盖缺口和领星建议 | 2026-12-18 |
| [0113](./0113-console-results.md) | 会话按查询范围展示经营结果，保留完整明细并精简首次回执 | 2026-12-23 |
| [0114](./0114-tradeos-login.md) | 可选的 TradeOS 统一登录，按稳定身份自动开通普通账号 | 2026-12-29 |
| [0115](./0115-account-media-isolation.md) | 会话附件、参考图和生图任务按本地账号隔离 | 2026-12-29 |
| [0116](./0116-account-session-isolation.md) | 会话、报告任务和浏览器草稿按账号隔离 | 2026-12-29 |
| [0117](./0117-tradeos-admin.md) | 统一登录账号的平台管理和定时任务停用联动 | 2026-12-29 |
| [0118](./0118-account-bi.md) | 单实例下统一账号的领星只读连接和经营分析 | 2026-12-29 |
| [0119](./0119-account-business.md) | 个人工作区的资料、任务与共享智能体边界 | 2026-12-29 |
| [0120](./0120-personal-tasks.md) | 统一账号的对话、定时任务和个人凭据 | 2026-12-29 |
| [0121](./0121-account-operations.md) | 个人店铺、分析工具、经营计划和知识上下文 | 2026-12-29 |
| [0122](./0122-sync-owner.md) | 内置经营分析与驾驶舱预热的统一账号归属 | 2026-12-29 |
| [0123](./0123-desktop-workbench.md) | 工作台使用桌面交互，与 TradeOS 对齐密度、导航和状态色 | 2026-12-29 |
| [0124](./0124-platform-maintenance.md) | TradeOS Admin 管理主机策略与独立目录恢复 | 2026-12-29 |
| [0125](./0125-unified-workbench.md) | TradeOS 统一登录与工作台的主机权限边界 | 2026-12-29 |
| [0126](./0126-personal-settings.md) | 个人连接与主机管理分开配置 | 2026-12-30 |
| [0127](./0127-direct-tradeos-auth.md) | SellerOS 直接进入 TradeOS 统一授权，退出后返回官网 | 2026-12-31 |
| [0128](./0128-ad-profit-specialist.md) | 广告盈利优化专员沿用主机任务和工单，按父体核对，逐项审批 | 2027-01-01 |
| [0129](./0129-ai-employee-center.md) | AI 员工中心按岗位组织主机任务、会话和原工单 | 2027-01-01 |
| [0130](./0130-ad-profit-trends.md) | 广告专员分开处理亏损预警、跟踪和调价 | 2027-01-01 |
| [0131](./0131-product-profit.md) | 经营助理复用主机广告任务，分开经营复核、执行和人工核验 | 2027-01-01 |
| [0132](./0132-profit-brief.md) | 只读试用按店铺和父体汇报决策，自动复查售后与 FBA | 2027-01-01 |
| [0133](./0133-profit-research.md) | 商品盈利限期试用允许大模型选择只读调查和复查条件 | 2027-01-02 |
| [0134](./0134-restock-review.md) | 只读经营助理先判断缺货商品的补货方向，分开显示模拟和供给缺口 | 2027-01-02 |
| [0135](./0135-line-strategy.md) | 同店领星分类的经营策略及补货建议约束 | 2027-01-02 |
| [0136](./0136-trial-monitor.md) | 限期日巡、重点归属、经营影响排序及建议复查 | 2027-01-02 |

## 模板

```markdown
# ADR-00XX · 一句话说清决定了什么

- **日期**：
- **状态**：已采纳 / 已废弃 / 被 ADR-00YY 取代
- **依据**：提交、PR 或会话日期

## 背景
当时遇到了什么问题。写清楚约束，不写方案。

## 决策
决定做什么。一两句话。

## 理由
为什么是这个而不是别的。把否掉的选项也写出来。

## 后果
这个决定带来了什么，包括代价和后来踩的坑。
```
