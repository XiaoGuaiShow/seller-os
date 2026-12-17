import "./lib/migrateBrandStorage";
import { BRAND } from "./lib/brand";
import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
// 基础形状在前，材质和排版在后。相同权重的规则按此顺序覆盖。
import "./styles/lucent-tokens.css";
import "./styles/workbench.css";
import "./styles/base-skin.css";
import "./styles/lucent-skin.css";
import "./styles/polish.css";
import "./styles/overhaul.css";
import "./styles/ds.css";
import "./styles/ds-craft.css";
import "./styles/selection.css";
import "./styles/insight.css";
import "./styles/refine.css";
import "./styles/browser-tabs.css";
import { applyAppearance } from "./lib/appearance";
import "./widgets";

document.title = BRAND.title;
document.documentElement.dataset.family = "ivy";

// 系统标记：Windows 上字体要换系统字体才清楚（refine.css 的 html[data-os="win"]）。
// 必须在第一次渲染前写上，否则会先用 Inter 画一帧再跳字体。
{
  const ua = navigator.userAgent;
  const os = /Windows/i.test(ua) ? "win" : /Android/i.test(ua) ? "android" : /iPhone|iPad|iPod/i.test(ua) ? "ios" : /Mac OS X/i.test(ua) ? "mac" : "other";
  document.documentElement.setAttribute("data-os", os);
}

// 首帧前应用已保存的字体、字重和缩放。
applyAppearance();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
