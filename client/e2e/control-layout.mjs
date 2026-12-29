/** HARNESS_PORT=5297 node e2e/control-layout.mjs。真实 App + 验证台模拟数据，不保存任何表单。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-control-layout-"));
let browser;
try {
  browser = await WsCDP.launch(chromeArgs(profile));
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => cdp.send(method, params, sessionId);
  const read = (fn, ...args) => evaluate(send, `(${fn})(...${JSON.stringify(args)})`);
  const resize = async width => {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
    await delay(200);
  };
  const ready = selector => waitFor(send, `!!document.querySelector(${JSON.stringify(selector)})`, selector, 30000);
  const go = async (route, selector, action) => {
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route });
    if (action) {
      const button = `[...document.querySelectorAll(".content button")].find(e=>e.innerText.trim()===${JSON.stringify(action)})`;
      await waitFor(send, "!!" + button, action, 30000);
      await evaluate(send, button + ".click()");
    }
    await ready(selector);
    await evaluate(send, "document.fonts.ready.then(() => true)");
    await delay(200);
    assert.equal(await read(() => document.documentElement.dataset.family), "ivy");
  };

  await resize(1280);
  await go("/capabilities&tab=mcp", ".cap-form-row", "添加 MCP 服务器");
  for (const width of [1024, 1280, 1440]) {
    await resize(width);
    assert.deepEqual(await read(() => [...document.querySelectorAll(".cap-form .inp")].map(e => e.offsetHeight)),
      [32, 32, 32], "MCP 的列宽不能变成单行输入框高度");
  }
  await go("/capabilities&tab=agents", ".cap-persona-input", "新建预设");
  for (const width of [1440, 1024]) {
    await resize(width);
    assert.ok(await read(() => {
      const e = document.querySelector(".cap-persona-input");
      e.value = "观察指标\n判断条件\n给出建议";
      return e.clientHeight >= e.scrollHeight && e.clientHeight >= parseFloat(getComputedStyle(e).lineHeight) * 3;
    }), "人设框应完整显示三行");
  }
  await go("/capabilities&tab=skills&seg=manage", ".sks-form-pair", "从 GitHub 导入");
  for (const width of [1024, 1280, 1440]) {
    await resize(width);
    assert.ok(await read(() => {
      const body = document.querySelector(".sks-modal-body");
      const [a, b] = document.querySelectorAll(".sks-form-pair input");
      return body.scrollWidth <= body.clientWidth + 1 && a.offsetTop === b.offsetTop;
    }), "分支和目标名并排");
  }
  await resize(1280);
  await go("/users", ".usx-email");
  assert.ok(await read(() => {
    const wrap = document.querySelector(".usx-card .dsx-table-wrap");
    return wrap.querySelectorAll(".usx-email").length > 0 && wrap.getBoundingClientRect().right <= innerWidth;
  }), "用户表格位于可滚动区域内");

  for (const width of [911, 1024, 1093]) {
    await resize(width);
    await read(() => document.querySelector(".usx-more").click());
    await ready(".usx-more-actions");
    assert.ok(await read(() => {
      const row = document.querySelector(".usx-act");
      const wrap = row.closest(".dsx-table-wrap");
      wrap.scrollLeft = wrap.scrollWidth;
      const buttons = [...row.querySelectorAll("button")];
      return buttons.some(b => b.innerText === "删除") && buttons.every(button => {
        const r = button.getBoundingClientRect();
        return r.left >= wrap.getBoundingClientRect().left && r.right <= innerWidth &&
          r.width > 0 && button.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
      });
    }), width + " 分屏时账号操作完整可达");
    await read(() => document.querySelector(".usx-more").click());
    await waitFor(send, "!document.querySelector('.usx-more-actions')", "收起账号操作");
  }
  await go("/brain&tab=pages", ".brx-preview-md");
  await go("/brain&tab=company", ".brx-company-title");
  assert.ok(await read(() => document.querySelector(".brx-company").scrollWidth <= document.querySelector(".brx-company").clientWidth + 1));

  await resize(1440);
  await go("/servmon", ".qp-actions .dsx-btn");
  assert.deepEqual(await read(() => {
    const el = document.querySelector(".qp-actions .dsx-btn"), css = getComputedStyle(el);
    return [el.offsetHeight, css.borderRadius, css.fontSize];
  }), [32, "6px", "13px"], "额度页刷新按钮沿用工具栏规格");
  await ready(".smx-token-grid .tbl tbody");
  for (const width of [1024, 1093, 1366]) {
    await resize(width);
    assert.ok(await read(() => {
      const grid = document.querySelector(".smx-token-grid");
      const [left, right] = grid.children;
      const table = left.querySelector(".tbl");
      const last = table.querySelector("th:last-child");
      const wrap = table.closest(".dsx-table-wrap");
      wrap.scrollLeft = wrap.scrollWidth;
      return grid.scrollWidth === grid.clientWidth && last.textContent === "会话" &&
        last.getBoundingClientRect().right <= wrap.getBoundingClientRect().right + 1 &&
        (innerWidth < 1100 ? left.offsetTop < right.offsetTop : left.offsetTop === right.offsetTop);
    }), width + " 额度明细最后一列在卡片内可达");
  }
  await resize(1440);
  for (const [route, selector, height] of [
    ["/capabilities&tab=skills&seg=run", ".skx-toolbar .dsx-picker", 32],
    ["/capabilities&tab=skills&seg=manage", ".sks-list-toolbar .xsel-wrap", 32],
    ["/tools", ".tlx-f .xsel-wrap", 32],
    ["/listing", ".lst-rail-create .xsel-wrap", 32],
    ["/store&tab=ads&panel=config", ".lxc .xsel-wrap", 32],
  ]) {
    await go(route, selector);
    await read(s => document.querySelector(s).focus(), selector);
    await delay(200);
    assert.deepEqual(await read(s => {
      const el = document.querySelector(s), css = getComputedStyle(el);
      return [el.offsetHeight, css.borderRadius, css.outlineStyle, css.boxShadow !== "none"];
    }, selector), [height, "6px", "none", true], route);
    if (route === "/tools") {
      const key = async (key, windowsVirtualKeyCode) => {
        const code = key === " " ? "Space" : key;
        const text = key === "Enter" ? "\r" : key === " " ? " " : "";
        const event = { key, code, windowsVirtualKeyCode };
        await send("Input.dispatchKeyEvent", { ...event, type: text ? "keyDown" : "rawKeyDown", text });
        await send("Input.dispatchKeyEvent", { ...event, type: "keyUp" });
      };
      const selected = () => read(s => document.querySelector(s + " .xsel-label").textContent, selector);
      const original = await selected();
      await key("Enter", 13);
      await ready(".xsel-option.active:focus");
      await key("ArrowDown", 40);
      const next = await read(() => document.activeElement.querySelector(".xsel-option-label").textContent);
      assert.notEqual(next, original);
      await key("Enter", 13);
      await ready(".tlx-f .xsel-wrap:focus[aria-expanded=false]");
      assert.equal(await selected(), next, "从选项按回车应选中站点，并把焦点交回触发器");
      await key(" ", 32);
      await ready(".xsel-option.active:focus");
      await key("Home", 36);
      await key("Escape", 27);
      await ready(".tlx-f .xsel-wrap:focus[aria-expanded=false]");
      assert.equal(await selected(), next, "Escape 取消，不提交高亮的选项");
      await key("ArrowUp", 38);
      await ready(".xsel-option.active:focus");
      await key("Home", 36);
      await key(" ", 32);
      await ready(".tlx-f .xsel-wrap:focus[aria-expanded=false]");
      assert.equal(await selected(), original, "空格应选中聚焦的站点");
    }
  }
  assert.ok(await read(() => [...document.querySelectorAll(".lxc input.dsx-input")].every(e => e.offsetHeight === 32)), "领星配置同行控件等高");
  for (const [route, selector] of [
    ["/market", ".market-history-item-del"], ["/playbook", ".market-history-item-del"],
    ["/keywords", ".market-history-item-del"], ["/listing", ".lst-project-del"],
    ["/capabilities&tab=skills&seg=run", ".skx-del"],
  ]) {
    await go(route, selector);
    await read(s => document.querySelector(s).focus(), selector);
    assert.ok(await read(s => {
      const el = document.querySelector(s);
      return document.activeElement === el && getComputedStyle(el).opacity === "1" && el.offsetWidth >= 30 && el.offsetHeight >= 30;
    }, selector), route + " 聚焦后删除按钮可见");
  }
  for (const route of ["/store&tab=ads", "/store&tab=inventory", "/store&tab=promo", "/dashboard&tab=keyword"]) {
    await go(route, ".dsx-row-toggle");
    // 库存页默认展开首行，其余看板默认收起。先切换，再回到初始状态。
    const initial = await read(() => document.querySelector(".dsx-row-toggle").getAttribute("aria-expanded") === "true");
    for (const open of [!initial, initial]) {
      await read(() => document.querySelector(".dsx-row-toggle").click());
      await waitFor(send, `document.querySelector(".dsx-row-toggle")?.getAttribute("aria-expanded")==="${open}"`, route);
    }
  }
  console.log("control-layout: ok");
} finally {
  browser?.chrome.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 3 }).catch(() => undefined);
}
