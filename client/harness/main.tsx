// 验证台入口 —— 渲染**真实的 <App/>**，只把 HTTP 层换成假的。
//
// 用法：`npx vite --config vite.harness.config.ts`，然后
//   http://127.0.0.1:5199/?r=/console
//   ?r = 初始路由（默认 /console）
//
// 和产品的唯一差别是 mockApi 换掉了 axios 适配器与 /api 的 fetch。
// 组件树、路由、懒加载、样式引入顺序全部走 src/main.tsx 的真实路径。
import { installMockApi, mockAccountId } from "./mockApi";

installMockApi();

// URL 里的路由要在 App 挂载前写进 history —— App 用的是 BrowserRouter，
// 它读的是真实地址栏。
const q = new URLSearchParams(location.search);
// 直接访问回调地址时保留真实路径和授权片段。
const route = q.get("r") || (location.pathname === "/" ? "/console" : location.pathname);
if (location.pathname !== route) {
  history.replaceState(null, "", route + location.search + location.hash);
}

// 未指定侧栏状态时沿用浏览器偏好，以便验证刷新后的行为。
if (q.has("sb")) {
  localStorage.setItem("seller-os.sidebar.collapsed", q.get("sb") === "collapsed" ? "1" : "0");
}

// 模拟首次访问，跳过验证台预设的偏好和引导记录。
const fresh = q.get("wn") === "fresh";
const consoleTour = `seller-os.account.${mockAccountId}:seller-os-tour:/console`;
if (fresh) localStorage.removeItem(consoleTour);
else if (q.get("wn") !== "keep") localStorage.setItem(consoleTour, "1");
if (fresh) {
  for (const k of ["lingxing.ui.v1", "seller-os-home-tab", "seller-os-tour:/dashboard", "seller-os-tour:/console"]) {
    localStorage.removeItem(k);
  }
}

// 各板块的首次引导弹层会盖住半个屏幕 —— 它是要验的界面之外的东西，
// 直接标记成"看过了"。（真实使用中它只出现一次，不是常态。）
if (!fresh) {
  for (const p of ["/console", "/dashboard", "/market", "/tools", "/agents",
                   "/servmon", "/listing", "/skill-hub", "/hub-settings"]) {
    localStorage.setItem("seller-os-tour:" + p, "1");
  }
}

// ?open=tools —— 页面稳定后按一下 ⌘K 把「全部工具」浮层打开。
// 不做这个就只能验首页，而上一轮改坏的搜索框恰恰在浮层里。
if (q.get("open") === "tools") {
  setTimeout(() => {
    // 先 blur：⌘K 的处理器在输入框里是**故意不接管**的（用户正在打字时按 ⌘K
    // 几乎不可能是想换板块）。不 blur 就永远打不开，看起来像功能坏了。
    (document.activeElement as HTMLElement | null)?.blur();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, bubbles: true }));
  }, 1800);
}
// ?open=account —— 打开左下角账户菜单。
if (q.get("open") === "account") {
  setTimeout(() => {
    document.querySelector<HTMLElement>(".sb-acct")?.click();
  }, 1800);
}

// ?probe=[["选择器",["属性",…]],…] —— 页面稳定后把 computed 值吐进一个隐藏 <pre>，
// 外面用 --dump-dom 捞。**判据要读数，不能靠肉眼裁图猜**：边框到底是 0 还是
// 透明的 1px、圆角到底是 0 还是 10px，这些看图分辨不了。
const probe = q.get("probe");
if (probe) {
  setTimeout(() => {
    let out: string[] = [];
    try {
      for (const [sel, props] of JSON.parse(probe) as [string, string[]][]) {
        const el = document.querySelector(sel);
        if (!el) { out.push(sel.padEnd(24) + ":: 页面上没有这个元素"); continue; }
        const cs = getComputedStyle(el);
        out.push(sel.padEnd(24) + props.map((p) => `${p}=${cs.getPropertyValue(p)}`).join("  "));
      }
    } catch (e) {
      out = ["探针参数解析失败: " + String(e)];
    }
    const pre = document.createElement("pre");
    pre.style.cssText = "position:fixed;left:-9999px";
    pre.textContent = "PROBE_BEGIN\n" + out.join("\n") + "\nPROBE_END";
    document.body.appendChild(pre);
  }, 2500);
}

// ?overflow=1 —— 找出**谁把页面撑宽了**。出现横向滚动条时，肉眼只能看到
// 最外层被撑开，看不出源头在哪一层。这里从 body 往下走，报告所有右边界越过视口
// 的元素，并带上它自己的 min-width / width —— 撑宽的那一层通常就是链条里
// **最深的那个**（再往里的孩子只是跟着被拉宽）。
if (q.get("overflow") === "1") {
  setTimeout(() => {
    const vw = document.documentElement.clientWidth;
    const rows: string[] = [];
    document.querySelectorAll<HTMLElement>("body *").forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.right <= vw + 0.5) return;
      const cs = getComputedStyle(el);
      if (cs.position === "fixed" || cs.position === "absolute") return;  // 浮层不算撑宽
      const name = el.tagName.toLowerCase()
        + (el.className && typeof el.className === "string" ? "." + el.className.trim().split(/\s+/).join(".") : "");
      rows.push(
        `${name.slice(0, 60).padEnd(62)} right=${r.right.toFixed(0)} w=${r.width.toFixed(0)}` +
        ` min-w=${cs.minWidth} flex=${cs.flex} overflow-x=${cs.overflowX}`,
      );
    });
    const pre = document.createElement("pre");
    pre.style.cssText = "position:fixed;left:-9999px";
    pre.textContent = `OVERFLOW_BEGIN\nviewport=${vw}\n` + rows.join("\n") + "\nOVERFLOW_END";
    document.body.appendChild(pre);
  }, 2500);
}

// 灯箱直通车：`window.__openLightbox(src)`。
//
// /agents 那棵树（#ccui-root，作用域化 Tailwind）验证台不覆盖，而那边最容易翻的
// 车恰恰是 **data: URI**：老代码 `window.open(data:...)` 被浏览器当顶层 data: 导航
// 拦掉，点了没反应。灯箱换掉它之后，"data: 图到底显不显示得出来"必须真在浏览器里
// 点一次才算数 —— 这个入口就是给那次点击用的，不进产品构建。
import("../src/lib/lightbox").then(({ openLightbox }) => {
  (window as unknown as Record<string, unknown>).__openLightbox = openLightbox;
});

// 真实入口。放在最后 import：它内部会立刻跑主题启动逻辑并 render。
import("../src/main");

export {};
