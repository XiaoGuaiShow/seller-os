import "./lib/migrateBrandStorage";
import { BRAND } from "./lib/brand";
import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
// 基础形状在前，材质和排版在后。相同权重的规则按此顺序覆盖。
import "./styles/lucent-tokens.css";
import "./styles/typography.css";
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
import "./styles/dialogs.css";
import "./widgets";

document.title = BRAND.title;
document.documentElement.dataset.family = "ivy";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
