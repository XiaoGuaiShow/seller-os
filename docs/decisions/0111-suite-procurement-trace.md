# ADR-0111 · 通过专用只读 MCP 追踪采购单发货

2026-12-18

## 使用方式

配置连接后，管理员可在「我的店铺 → 库存 → 采购追踪」选一家店铺，输入完整采购单号，或从领星待到货明细选单。已有采购明细显示订购、已入库和未交数量，另列 Suite 保存的采购批次信息、发货单、货件、货代单号、运输阶段、最近轨迹、预计到达和同步时间。查询时间、轨迹时间和同步时间含义不同。

任务台登记了管理员只读能力 `store.procurement_trace`。可问「查店铺 SID 101 的采购单 PO-DEMO，列出每票货件和最近轨迹」。示例值须替换成实际数据。沿用任务台身份和审批策略，模型可能收到查询结果。启用前确认所选模型及对话留存策略适合处理这些经营数据。库存页查询不需要模型。

一张采购单可能分多次发货。分组多单、来源不一致或关联不完整时，请核对 Suite 原记录。多票共享同一报关单时，采购批次不能累加。未找到关联货件并不能确定未发货。查询不分摊数量，不更改在途计算，不向 Suite、领星或货代下发业务指令。

## 连接与权限

管理员在 Suite 使用当前归属账号创建只含 `procurement_shipping_query` 的专用 MCP 凭据，显式指定允许的一组店铺 `store_sids` 和有效期。旧的账号级发货工具不适用于此入口。通过服务端受控配置注入以下变量，服务启动时读取。不要把凭据写入源码、客户端配置、共享数据源或智能体的 MCP 配置。

| 变量 | 用途 |
| --- | --- |
| `SELLER_OS_SUITE_MCP_URL` | 固定 HTTPS 地址，形如 `https://suite.example/api/enterprise-assistant/mcp`，不含查询串、用户名或密码 |
| `SELLER_OS_SUITE_MCP_TOKEN` | Suite 创建时一次性显示的专用凭据。按 SellerOS 的凭据处理流程从进程环境摘除 |

管理员接口 `POST /api/store/inventory/procurement-trace` 通过请求体接收正整数 `sid`、完整 `procurement_order_no` 和可选的库存页 `scope`。仅支持库存页已启用的单一领星主连接。服务端从最近五分钟的本地目录核对唯一店铺、卖家 ID 和站点 ID，在交付前复查。目录过期或身份不全时提示刷新库存页，不自动补采。连接地址、卖家和站点不能由模型或浏览器指定。

复用现有 MCP 客户端握手、列工具、调用。上游必须只列出一项指定的只读工具。核验回执内的四个请求字段、数据来源、状态、时间和请求编号，不把上游原始错误、凭据或内部元数据转给用户。仅在显式查询时连接。此功能不转发 Suite 凭据，不扩展 SellerOS 对外 MCP 工具清单。

## 验证与停用

在隔离环境分别运行服务端 `python -m pytest tests/test_procurement_trace.py app/tests/test_capabilities.py` 和前端 `npm run build`。在 `client` 启动 `npx vite --config vite.harness.config.ts` 后运行 `node e2e/procurement-trace.mjs`，测试依赖 PATH 中的 `google-chrome`。测试包含一单多票、切换店铺和待核状态。生产启用后需另行核对一张已知采购单的各票货件、同步时间和同一请求编号的 Suite 审计。

可在 Suite 即时撤销专用凭据。移除两项配置并重启 SellerOS 后隐藏查询入口。未新增业务表或迁移。
