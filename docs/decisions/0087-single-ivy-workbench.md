# 0087 只维护常春藤·绿和任务台布局

2026-12-17 · 已决定

## 背景

[ADR-0077](0077-ivy-workbench-defaults.md) 将常春藤·绿和任务台设为默认外观，用户仍可切换到其他主题和经典侧栏。团队决定在这一版上持续优化，停止维护其他外观组合。

## 决定

- 网页首帧固定使用常春藤·绿。入口设置 `data-family="ivy"`，颜色由 CSS 提供。保留 [基础形状](../../client/src/styles/base-skin.css)、[浮层和动效](../../client/src/styles/lucent-skin.css)与[控件排版](../../client/src/styles/refine.css)的加载顺序。修改颜色时先看[色阶](../../client/src/styles/lucent-tokens.css)和组件使用的公共变量。
- 根路径进入任务台。市场看板仍可由工具分组或 `/dashboard` 打开，已有会话、业务链接和权限判断沿用原路径。保留侧栏拖动与折叠、手机抽屉和本机字体偏好。
- 删除其他配色、经典侧栏、主题迁移提示、Logo 换色、编辑器主题开关及相应资源。外部智能体沿用工作台配色，插件收到浅色标记。项目终端继续使用原来的 xterm 配置。
- 删除对 `@codemirror/theme-one-dark` 的直接依赖。`@uiw/react-codemirror` 仍间接依赖它，锁文件保留对应条目。
- 不再用浏览器旧配色或布局值决定页面显示，也不清空这些值。Skill Studio 只提交仍能编辑的三个设置，保留服务端旧字段以兼容旧客户端。

## 验证和回退

在 `client` 下执行 `npm run typecheck`、`npm run build` 和 `node e2e/workbench-defaults.mjs`。用历史偏好检查根路径、市场看板、利润链接、会话、侧栏和字号。页面对照及其他用例见[精简计划第 17 节](../CODE-REDUCTION-PLAN.md)。

本次只变更前端和配套测试、说明。需要回退时恢复本批之前的完整前端源码及锁文件，重新构建。无需改数据库或清除浏览器存储。
