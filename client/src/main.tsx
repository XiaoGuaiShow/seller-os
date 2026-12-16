import "./lib/migrateBrandStorage";
import { BRAND } from "./lib/brand";
import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
// 先调色板、后接线层：先有"门道有哪些颜色"，再有"ops 的哪个位置用哪一支"。
//
// **顺序在这里不是审美问题。** `:root` 和 `[data-theme=x]` 的特异性同为
// (0,1,0)，同一个属性谁后写谁赢 —— tokens 文件先引入，它里面的
// `[data-theme=mendao-*]{--ag-n900:…}` 就会被 workbench.css 里 `:root` 的
// 默认值盖掉（实测过：agents 的灰阶在门道主题下纹丝不动）。
// 所以 mendao-tokens.css 里一律写成 `:root[data-theme=…]`(0,2,0) 提权，
// 让它与引入顺序无关。这行注释是给下一个想调换顺序的人看的。
import "./styles/mendao-tokens.css";
import "./styles/lucent-tokens.css";
import "./styles/workbench.css";
// 形状层最后引入：它们靠 !important 压过一切，放最后只是让阅读顺序和生效顺序一致。
// 两张皮肤各自绑死在自己的主题上（data-skin=flat / quiet），互不相干，谁先谁后无所谓。
import "./styles/mendao-skin.css";
import "./styles/quiet-skin.css";
// 琉璃的增量层**必须排在 quiet-skin 之后**：两边选择器特异性完全相同
// （都是 0,1,1），谁覆盖谁只由顺序决定。调换的后果不是报错，是琉璃的
// 半径刻度、焦点环、卡片阴影全部静默失效，看起来"和静谧一模一样"。
import "./styles/lucent-skin.css";
// 视觉整理层（页标题 / 驾驶舱排版），排在所有皮肤之后。见 polish.css 顶部说明。
import "./styles/polish.css";
import "./styles/overhaul.css";
import "./styles/ds.css";
import "./styles/ds-craft.css";
import "./styles/selection.css";
import "./styles/insight.css";
// v4 常春藤精装层：只管 ivy-light，必须最后加载。见 refine.css 顶部说明与 ADR-0053。
import "./styles/refine.css";
// 朱墨（独立的一家，不借常春藤精装层）：调色板 + 全站外观，只认 [data-family="zhumo"]。见 zhumo-tokens.css 顶部。
import "./styles/zhumo-tokens.css";
import "./styles/zhumo-skin.css";
import "./styles/browser-tabs.css";
// Logo 跟主题配色（components/BrandLogo）
import "./styles/brand-logo.css";
import { applyAppearance } from "./lib/appearance";
import "./widgets";
import { DEFAULT_THEME, THEME_KEY, applyThemeAttrs, isThemeId, migrateWorkbenchDefaults } from "./lib/themes";

document.title = BRAND.title;

// 系统标记：Windows 上字体要换系统字体才清楚（refine.css 的 html[data-os="win"]）。
// 必须在第一次渲染前写上，否则会先用 Inter 画一帧再跳字体。
{
  const ua = navigator.userAgent;
  const os = /Windows/i.test(ua) ? "win" : /Android/i.test(ua) ? "android" : /iPhone|iPad|iPod/i.test(ua) ? "ios" : /Mac OS X/i.test(ua) ? "mac" : "other";
  document.documentElement.setAttribute("data-os", os);
}

// 在品牌偏好复制之后、路由和首帧渲染之前，统一应用默认主题和布局。
const migrated = migrateWorkbenchDefaults();
const saved = localStorage.getItem(THEME_KEY);
applyThemeAttrs(isThemeId(saved) ? saved : DEFAULT_THEME);
// 只切换经典布局原来的默认首页，保留具体业务链接和已打开的会话。
if (migrated?.wasClassic && location.pathname === "/dashboard" && !location.search && !location.hash) {
  history.replaceState(history.state, "", "/console");
}
if (migrated?.previousTheme) {
  (window as unknown as { __sellerOsThemeMigrated?: string }).__sellerOsThemeMigrated = migrated.previousTheme;
}

// Apply persisted appearance (user font override + global zoom) before mount,
// same reason as theme — avoid a flash of the wrong font/size.
applyAppearance();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
