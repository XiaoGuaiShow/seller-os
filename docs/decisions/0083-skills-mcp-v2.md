# 0083 数据源协议与内置技能更新

2026-12-16 · 已采纳

## 取证与费用

[卖家精灵迁移指南](https://www.sellersprite.com/v3/knowledge/feature/MCP-V1-V2-Migration-Guide)要求切换 V2 地址，原密钥和额度可沿用。看板、调研、共享数据源、智能体连接和旧版 stdio 入口统一使用 V2。手工维护的外部客户端需要按[接口说明](https://www.sellersprite.com/v3/knowledge/feature/mcp-interface-description)重新列出工具并核对参数。英国站使用 UK。

- 商品快照和榜单逐行保留卖家精灵的 monthlySalesScope，representative_variant 显示为“代表变体”。缺失或未知标识显示“口径未确认”，不沿用旧记录中写死的父体标签。月趋势明确读取 parentSales，显示为“父体”。不同口径分线展示，不混算均值和涨跌。关键词购买量与商品样本销量分开。标题匹配按商品销售额排序，商品列表和关键词月购买各查询一次。查询类目名需要先取得完整节点路径，同名歧义请用完整路径或真实 ASIN。
- [SIF 安装文档](https://blog.sif.com/article/mcp-install/Sif-MCP%E5%AE%89%E8%A3%85%E6%96%87%E6%A1%A3)列出了 secret-key。新连接使用请求头。旧版自动注册的 sif-mcp 在官方地址兼容原 Bearer 配置，不触发额外采样。管理员修改密钥后，原有的自动映射流程仍可能进行真实查询。
- [西柚计费说明](https://platform.xydc.com/docs/billing)区分类目评价分布和商品评论原文。选品仅在勾选 asin_reviews 后查询 get_asin_reviews，并先检查当前目录能否明确限量。单个竞品最多 10 条，按每 10 条 5 积分估算，以实际 cost_credits 和平台账单为准。1–2 星和 4–5 星分别展示低分和高分样本，3 星保留原文。星级不能证明差评原因。该选项不改变单独的评论聚类报告。
- MCP 工具目录按游标翻页，重复游标视为失败。兼容[旧版握手及新版协商](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)和[服务发现](https://modelcontextprotocol.io/specification/2026-07-28/server/discover)。工具列表沿用令牌权限过滤。连接检查只验证目录，无法证明某个工具的业务权限和额度。协议协商不会重发业务请求。

## 广告与技能

广告八表方案读取本次报告的原始文件名和表头，按目标活动生成本次专用输入。未识别类型、缺列、歧义列和数字格式错误都在调用智能体前提示。文件路径、八张表的名称和顺序、标题样式、内容和目标 ASIN 校验通过后才替换下载文件。结构校验不能确认投放建议的效果，系统不会据此自动修改广告。

[Amazon Ads 的 SP 指南](https://advertising.amazon.com/library/guides/sponsored-products-best-practices)将手动广告位加价上限列为 900%。取消加价设为 0%，动态竞价和基础出价单独评估。主图不添加宣传角标。审计报告使用 [Alexa for Shopping](https://www.aboutamazon.com/news/retail/alexa-for-shopping-ai-assistant) 的现名，保留旧 Rufus 字段和技能标识。SellerAgent 的 ASIN 审计仍走运行时内置技能，外部执行器使用技能库副本。

首次安装只补缺失目录。已有副本在能力市场的「技能 → 管理 → 更新与保留策略」查看差异。手动更新以此前发布的文件 SHA-256 校验值为依据，写入前复查预览摘要。已修改、删除的原件或含链接的目录不自动覆盖，额外添加的文件原样保留。可用技能编辑器的快照功能恢复。

## 安装与回退

使用 Python 3.12+ 的独立环境安装 server/requirements.txt。显式提供 pandas、Beautiful Soup、xlrd、PyYAML，分别用于表格、页面内容、旧版 Excel 和配置处理。前端使用 Node.js 22.12+ 和 Vite 7，锁文件使用公共 npm 源。容器前端构建使用 Node 22。IvyeaAgent 继续使用 deploy/ivyea-agent.ref 固定的版本。

更新前保留旧代码、虚拟环境、构建目录以及智能体配置备份。先在独立目录检查依赖、前端构建与工具目录，取得业务授权后再做真实数据验证。服务端发布时需要重启 SellerOS。回退时恢复先前的代码、依赖、网页和对应配置，必要时恢复技能快照。卖家精灵 V1 停服后不能通过回退恢复其访问。本次无数据库迁移。
