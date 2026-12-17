/**
 * 在真实 <App/> 中逐页检查标题裁切、宽屏可用宽度和库存加载前后的卡片边距。
 *
 * 2026-12-10 两次栽在这里：
 *   · 图片翻译页外框 overflow-x:hidden → 变成滚动容器，吸顶页头（负外边距贴顶）的上半截被裁；
 *   · 手机上带标签的页头改成 position:relative 却留着吸顶用的 top:-16px，整块再往上挪，标题被裁。
 *
 * 跑：HARNESS_PORT=5298 node e2e/header-clip.mjs
 */
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { WsCDP, chromeArgs, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const NAV = await readFile(new URL("../src/lib/navRegistry.ts", import.meta.url), "utf8");
const ROUTES = [...new Set([...NAV.matchAll(/to: "(\/[^"]*)"/g)].map((m) => m[1]))];
// 整页工具，没有标准页头
const NO_HEADER = new Set(["/console", "/terminal", "/agents"]);

// 部分页面挂在 display:contents 的保活容器里，直接测实际页面和页头内行。
async function checkPageWidth(send, route) {
  const gaps = await evaluate(send, `(() => {
    const content = document.querySelector(".content");
    const head = content.querySelector(".dsx-head");
    const page = head?.parentElement ?? content.querySelector(".ad-page");
    const left = content.getBoundingClientRect().left;
    const right = left + content.clientWidth;
    return [page, head?.querySelector(".dsx-head-row")].filter(Boolean).map(el => {
      const box = el.getBoundingClientRect();
      return [box.left - left, right - box.right];
    });
  })()`);
  assert.equal(gaps.length, route.startsWith("/asin/") ? 1 : 2, route + " 页面结构异常");
  for (const [left, right] of gaps) {
    assert.ok(Math.abs(left - 16) <= 1 && Math.abs(right - 16) <= 1, `${route} 左右边距应各为 16px，实测 ${left} / ${right}`);
  }
}

// 宽屏上同时量页头和卡片，避免外层限宽把多余空间全留在右侧。
async function checkInventoryWidth(send) {
  await send("Emulation.setDeviceMetricsOverride", { width: 1912, height: 654, deviceScaleFactor: 1, mobile: false });
  await evaluate(send, 'localStorage.setItem("seller-os.sidebar.width", "257")');
  await send("Page.navigate", { url: `${ORIGIN}/?r=/store&tab=inventory` });
  for (const [stage, selector] of [["加载中", ".dsx-skel"], ["明细", ".inv-tbl tbody tr"]]) {
    await waitFor(send, `!!document.querySelector(".home-ops-scroll ${selector}")`, "库存" + stage, 30_000);
    const gaps = await evaluate(send, `(() => {
      const content = document.querySelector(".content");
      const left = content.getBoundingClientRect().left;
      const right = left + content.clientWidth;
      const header = content.querySelector(".dsx-head").getBoundingClientRect();
      const card = content.querySelector(".home-ops-scroll ${selector}").closest(".dsx-card").getBoundingClientRect();
      return [header.left - left, right - header.right, card.left - left, right - card.right];
    })()`);
    const [headLeft, headRight, cardLeft, cardRight] = gaps;
    assert.ok(Math.abs(headLeft) <= 1 && Math.abs(headRight) <= 1, `库存${stage}页头没有铺满内容区，边距 ${headLeft} / ${headRight}`);
    assert.ok(Math.abs(cardLeft - 16) <= 1 && Math.abs(cardRight - 16) <= 1, `库存${stage}卡片左右边距应各为 16px，${cardLeft} / ${cardRight}`);
  }
}

async function run() {
  const harness = await startHarness();
  const profile = await mkdtemp(path.join(os.tmpdir(), "ivyea-header-clip-"));
  const { cdp, chrome } = await WsCDP.launch(chromeArgs(profile));
  try {
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params = {}) => cdp.send(method, params, sessionId);
    const errors = [];
    cdp.on("Runtime.exceptionThrown", (params, s) => {
      if (s === sessionId) errors.push(params.exceptionDetails?.exception?.description || params.exceptionDetails?.text);
    });
    await Promise.all([send("Page.enable"), send("Runtime.enable")]);
    const bad = [];
    let checked = 0;
    for (const [w, h, mobile] of [[1912, 820, false], [1440, 900, false], [390, 844, true]]) {
      await send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile });
      const routes = ROUTES.filter((x) => !NO_HEADER.has(x.split("?")[0]));
      if (w === 1912) routes.push("/users", "/hub-settings");
      for (const r of routes) {
        // 开发服务器偶尔取不到模块（Failed to fetch dynamically imported module），页面白屏：重开一次，
        // 两次都没有页头才算失败。生产是构建好的文件 + lazyRetry，不受这个影响
        let ok = false;
        for (let attempt = 0; attempt < 2 && !ok; attempt++) {
          await send("Page.navigate", { url: `${ORIGIN}/?t=zhumo-light&r=${encodeURIComponent(r)}` });
          ok = await waitFor(send, `!!document.querySelector(".content .dsx-title")`, `${w}px ${r} 的页头`, 60_000)
            .then(() => true, () => false);
        }
        assert.ok(ok, `${w}px ${r} 两次都没等到页头：` + errors.slice(-2).join(" | ").slice(0, 600));
        await delay(800);
        await checkPageWidth(send, r);
        const clips = await evaluate(send, `(() => {
          const t = document.querySelector(".content .dsx-title").getBoundingClientRect();
          const out = [];
          for (let el = document.querySelector(".content .dsx-title").parentElement; el && el !== document.body; el = el.parentElement) {
            const cs = getComputedStyle(el);
            if (cs.overflowY === "visible" && cs.overflowX !== "hidden") continue;
            const r = el.getBoundingClientRect();
            if (t.top < r.top - 0.5) out.push(String(el.className).slice(0, 40) + "：标题顶 " + Math.round(t.top) + " < 容器顶 " + Math.round(r.top));
          }
          return out;
        })()`);
        if (r === "/hub-settings") {
          await waitFor(send, '!!document.querySelector(".cnx-card:not(.cnx-skel)")', "连接卡");
          const rows = await evaluate(send, 'new Set([...document.querySelectorAll(".cnx-card")].map(el => el.offsetTop)).size');
          assert.equal(rows, 1, "宽屏下六张连接卡应排在同一行");
          await evaluate(send, 'document.querySelector("#vision > .hsf-hd[aria-expanded=false]")?.click()');
          await waitFor(send, '!!document.querySelector("#vision .hs-pp")', "服务商选择框");
          const width = await evaluate(send, 'document.querySelector("#vision .hs-pp").offsetWidth');
          assert.ok(width > 0 && width <= 720, "配置页铺满工作区，单个输入控件应限制宽度");
        }
        checked++;
        if (clips.length) bad.push(`${w}px ${r} → ${clips.join("；")}`);
      }
    }
    assert.ok(checked >= 20, `只量了 ${checked} 页，导航表没读对`);
    assert.deepEqual(bad, [], "页头标题被裁：\n" + bad.join("\n"));
    await checkInventoryWidth(send);
    await send("Page.navigate", { url: `${ORIGIN}/?r=/asin/B0DEMO0001` });
    await waitFor(send, '!!document.querySelector(".ad-page .adx-title")', "ASIN 详情", 30_000);
    await checkPageWidth(send, "/asin/B0DEMO0001");
    console.log(`header-clip: ok（${checked} 页次、ASIN 详情、库存加载和明细）`);
  } finally {
    chrome.kill("SIGKILL");
    harness.kill("SIGTERM");
    await rm(profile, { recursive: true, force: true }).catch(() => undefined);
  }
}

run().catch((e) => { console.error(e); process.exit(1); });
