# ADR-0127 · SellerOS 直接进入 TradeOS 统一授权

2026-12-31，已采纳。沿用 [ADR-0125](0125-unified-workbench.md) 的身份和权限边界，更新 [ADR-0123](0123-desktop-workbench.md) 中的公共登录入口。

## 背景

账号已经统一由 TradeOS 管理。SellerOS 仍要求访客在单独页面点击一次登录按钮。删除按钮后，如果退出仍回到登录入口，有效的 TradeOS 会话会立刻重新授权。

## 决定

- 打开工作台时，已有会话照常进入。只有会话校验明确返回 401 时才自动前往 `/api/auth/tradeos/start`。业务接口单独返回 401 时先复核会话。网络或服务短暂故障沿用原有重试。
- 保留 TradeOS 登记的 `/login` 回调地址。普通书签回到工作台入口。收到授权片段后立即从地址栏移除，授权码只兑换一次。成功后重新校验当前会话，避免复用网页预加载的旧身份。
- 配置错误、账号不可用、回调失败或兑换后会话未建立时，停止自动授权并提示用户。重试会发起新的授权。
- 退出成功后，当前标签和收到退出通知的工作台标签访问 `/api/auth/tradeos/home`。服务端只允许跳到配置的 TradeOS 签发方首页。退出仅清除 SellerOS 会话。退出请求失败时，保留工作台并提示用户。

## 验证与回退

前后端一起交付。检查 `server/tests/test_tradeos_sso.py` 和 `client/e2e/` 下的 `first-load.mjs`、`account-isolation.mjs`、`workbench-defaults.mjs`。线上按[统一登录配置](../CONFIG.md)复核实际域名与会话。需要回退时切回上一版应用，无需变更账号、授权密钥或业务数据。
