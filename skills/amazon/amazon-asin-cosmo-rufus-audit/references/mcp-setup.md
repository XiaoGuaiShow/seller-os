# 审计取证连接

1. 在 SellerOS 系统设置核对所选数据源。密钥只由设置和连接适配器管理，禁止写入提示词、报告和日志。
2. 使用当前执行器的工具目录或 SellerOS 共享数据源接口。按协商版本初始化或发现服务，读取所有工具目录页。目录可见仅表示可发现，不证明配额和业务权限。
3. 按当前 inputSchema 组参。Sorftime 商品概览用 product_detail，图片和五点用 product_content。product_customers_say 的站点参数为 site。SIF 官方端点使用 secret-key 请求头。卖家精灵 V2 使用 asin.detail 和 asin.content.list，英国站使用 UK。
4. 只有本次授权的查询才可执行。核对返回的站点、ASIN、时间窗与口径，标明来源。不要从商品概览推测主图或评论，未经许可不跨源补查。
