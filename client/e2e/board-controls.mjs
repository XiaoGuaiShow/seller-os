/** HARNESS_PORT=5297 node e2e/board-controls.mjs。真实 App，验证台模拟数据，不提交预算或同步。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, click, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-controls-"));
let browser;
try {
  browser = await WsCDP.launch(chromeArgs(profile));
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => cdp.send(method, params, sessionId);
  const read = (fn) => evaluate(send, "(" + fn.toString() + ")()");
  const resize = (width, height) =>
    send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  const go = async (route, selector, width, height = 844) => {
    await resize(width, height);
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route });
    await waitFor(send, "!!document.querySelector(" + JSON.stringify(selector) + ")", route, 30000);
    await evaluate(send, "document.fonts.ready.then(() => true)");
    await delay(300);
    assert.equal(await read(() => document.documentElement.dataset.family), "ivy");
  };
  const key = async (name, shift = false) => {
    const code = { Tab: 9, Escape: 27, Enter: 13, Space: 32 }[name];
    for (const type of ["keyDown", "keyUp"]) {
      await send("Input.dispatchKeyEvent", {
        type, key: name === "Space" ? " " : name, code: name, modifiers: shift ? 8 : 0,
        windowsVirtualKeyCode: code, nativeVirtualKeyCode: code,
        text: type === "keyDown" ? { Enter: "\r", Space: " " }[name] : undefined,
      });
    }
    await delay(50);
  };
  const tabVisible = () => read(() => {
    const rows = document.querySelectorAll(".dsx-seg,.dsx-tabs");
    return [...rows].some(e => e.scrollLeft > 0) && [...rows].every(row => {
      const item = row.querySelector('[aria-selected="true"]');
      if (!item) return false;
      const rect = item.getBoundingClientRect(), box = row.getBoundingClientRect();
      return rect.left >= box.left - 1 && rect.right <= box.right + 1;
    });
  });

  for (const [mode, expected, width] of [
    ["partial", "待审批未能读取", 1280], ["failed", "领星工单", 390],
    ["http", "收件箱读取失败", 390], ["partial&filter=todo", "待审批未能读取", 390],
  ]) {
    await go("/inbox&inbox=" + mode, ".ib-page .dsx-notice", width);
    const state = await read(() => {
      const notice = document.querySelector(".ib-page .dsx-notice");
      const box = notice.getBoundingClientRect();
      const first = document.querySelector(".ibx-item");
      return {
        text: document.querySelector(".ib-page").innerText,
        visible: getComputedStyle(notice).visibility === "visible" && box.height > 0
          && box.left >= 0 && box.right <= innerWidth && box.bottom < innerHeight
          && (!first || box.bottom <= first.getBoundingClientRect().top),
      };
    });
    assert.ok(state.visible && state.text.includes(expected), JSON.stringify(state));
    assert.doesNotMatch(state.text, /没有要处理的|收件箱是空的|这一类没有消息|全部已读|private detail/);
    if (mode === "partial") assert.match(state.text, /商品异动 0/);
  }
  await go("/inbox&inbox=empty", ".ib-page .dsx-empty", 390);
  assert.match(await read(() => document.querySelector(".ib-page").innerText), /收件箱是空的/);
  await go("/inbox&inbox=many", ".ib-page .dsx-head-actions button", 1280);
  assert.equal(await read(() => document.querySelectorAll(".ibx-item").length), 202);
  assert.match(await read(() => document.querySelector(".ib-page").innerText), /202 条未读/);
  await click(send, ".ib-page .dsx-head-actions button");
  await waitFor(send, 'document.querySelectorAll(".ibx-unread").length === 0', "普通消息已读", 5000);
  assert.equal(await read(() => document.querySelectorAll(".ibx-item.sticky").length), 1);
  assert.match(await read(() => document.querySelector(".ib-page").innerText), /1 条未读/);
  console.log("inbox: partial, failed, http, filtered, empty, 202 unread → 1 sticky: ok");

  await go("/inbox&filter=quota", ".ib-page .dsx-seg .on", 390);
  assert.ok(await tabVisible(), "链接进入时 AI 额度应已可见");
  assert.equal(await read(() => document.querySelector(".ib-page .dsx-seg .on").textContent.includes("AI 额度")), true);
  for (let i = 0; i < 9; i++) {
    await key("Tab");
    assert.ok(await read(() => !document.activeElement.closest(".sb")), "Tab 进入已收起的侧栏");
  }
  await click(send, ".topbar [aria-controls=workbench-sidebar]");
  await delay(300);
  for (const back of [true, false]) {
    await key("Tab", back);
    assert.ok(await read(() => !!document.activeElement.closest(".sb")), "打开侧栏后焦点应留在抽屉内");
  }
  await key("Escape");
  assert.ok(await read(() => document.querySelector(".sb").inert && document.activeElement.matches(".topbar button")));

  await go("/brain&tab=governance", ".kgx-views", 360);
  // 模拟从治理指标跳转，避免浏览器的自动聚焦替组件滚动。
  await read(() => document.querySelector(".kgx-views button:last-child").click());
  await delay(150);
  assert.ok(await tabVisible(), "知识库两排选中标签都要可见");

  // 两店最后完整日分别为 11-28、11-29。外部 ASIN 深链带来的搜索不能污染整店汇总。
  await go("/bi&tab=detail&q=B0DEMO0002", ".bi-tbl tbody tr", 1440, 900);
  const rangeTitle = () => read(() => document.querySelector(".bi-page .dsx-range").title);
  assert.equal(await rangeTitle(), "2026-11-22 ~ 2026-11-28");
  assert.equal(await read(() => document.querySelector(".bi-page .dsx-search input").value), "B0DEMO0002");
  const biButton = (name) => evaluate(send, `[...document.querySelectorAll(".bi-page button")]
    .find(b => b.innerText.trim() === ${JSON.stringify(name)}).click()`);
  await biButton("按店铺");
  await waitFor(send, 'document.querySelectorAll(".bi-tbl tbody tr").length === 2', "店铺汇总");
  assert.equal(await read(() => !!document.querySelector(".bi-page .dsx-search input")), false);
  await click(send, ".bi-tbl th[aria-sort=descending] button");
  await waitFor(send, '!!document.querySelector(".bi-tbl th[aria-sort=ascending]")', "升序");
  // 只截取下载参数，不把文件写进用户的下载目录。
  await read(() => {
    const original = window.fetch;
    window.fetch = async (url, options) => {
      if (!String(url).startsWith("/api/bi/export?")) return original(url, options);
      window.fetch = original;
      window.biExport = Object.fromEntries(new URL(url, location.origin).searchParams);
      return new Response("CSV");
    };
    document.addEventListener("click", (e) => {
      if (e.target.closest("a[download]")) e.preventDefault();
    }, true);
  });
  await waitFor(send, '[...document.querySelectorAll(".bi-page button:enabled")].some(b => b.innerText.trim() === "导出 CSV")', "升序数据加载完毕可导出");
  await biButton("导出 CSV");
  await waitFor(send, "!!window.biExport", "导出参数");
  assert.deepEqual(await read(() => window.biExport), {
    dim: "store", sort: "amount", desc: "false", q: "", compare: "true", sids: "",
    start: "2026-11-22", end: "2026-11-28",
  });
  await biButton("按 ASIN");
  assert.equal(await read(() => document.querySelector(".bi-page .dsx-search input").value), "B0DEMO0002");

  // 等数据卡片撑起滚动区，避免把系统滚动条出现时的 3px 宽差计入按钮位移。
  await go("/bi", "button.bi-overview-metric", 1440, 900);
  await read(() => document.querySelector(".dsx-range").focus());
  for (const type of ["keyDown", "keyUp"]) {
    await send("Input.dispatchKeyEvent", { type, key: "k", code: "KeyK", modifiers: 2, windowsVirtualKeyCode: 75 });
  }
  await waitFor(send, '!!document.querySelector(".pop-dir.is-center input:focus")', "全部工具的搜索框");
  await key("Tab", true);
  assert.ok(await read(() => !!document.activeElement.closest(".pop-dir")), "反向 Tab 不能落到背景");
  await key("Tab");
  assert.ok(await read(() => document.activeElement.matches(".pop-dir input")));
  await key("Escape");
  assert.ok(await read(() => !document.querySelector(".pop-dir") && document.activeElement.matches(".dsx-range")));
  assert.deepEqual(await read(() => {
    const header = document.querySelector(".bi-page .dsx-head");
    const store = header.querySelector(".dsx-multi .dsx-picker");
    return [store.innerText.trim(), store.title, header.querySelector(".bi-currency .dsx-picker").innerText.trim()];
  }), ["全部店铺", "全部店铺", "USD"], "经营分析页头只显示当前店铺和币种");
  const checkPicker = async (selector) => {
    const x = await evaluate(send, `document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect().left`);
    await click(send, selector);
    await delay(220);
    const result = await read(() => {
      const picker = document.querySelector(".dsx-picker.open");
      const pop = document.querySelector(".dsx-pop");
      const r = pop.getBoundingClientRect();
      return {
        x: picker.getBoundingClientRect().left,
        expanded: picker.getAttribute("aria-expanded"),
        fits: r.top >= 0 && r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
          pop.scrollWidth <= pop.clientWidth + 1,
        blocked: [...pop.querySelectorAll("button,input")].filter(el => {
          const b = el.getBoundingClientRect();
          return !el.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2));
        }).map(el => el.innerText || el.className),
      };
    });
    assert.deepEqual(result, { x, expanded: "true", fits: true, blocked: [] }, selector + " 展开时按钮不移动，选项都可以点击");
  };
  await checkPicker(".dsx-range");
  await key("Tab");
  assert.ok(await read(() => document.activeElement.matches(".dsx-range-presets button")));
  await key("Escape");
  assert.ok(await read(() => document.activeElement.matches(".dsx-range") && !document.querySelector(".dsx-pop")));
  await click(send, ".dsx-head-actions button[aria-haspopup=dialog]");
  await delay(250);
  for (const back of [true, false, true]) {
    await key("Tab", back);
    assert.ok(await read(() => !!document.activeElement.closest(".app-dialog")), "焦点不应落到背景");
  }
  assert.ok(await read(() => document.querySelector(".bi-scope").innerText.includes("请选择要同步的店铺") &&
    !document.querySelector(".bi-scope-actions")), "全部店铺只可查看历史，不能直接同步");
  await click(send, ".bi-sync-stores .dsx-picker");
  await delay(200);
  assert.equal(await read(() => getComputedStyle(document.querySelector(".bi-sync-stores .dsx-menu")).position), "static");
  await click(send, ".bi-sync-stores .check input");
  await delay(100);
  // 第一项是店铺组，选中后页头与弹框都应显示这一组的两个站点。
  assert.deepEqual(await read(() => [
    document.querySelector(".dsx-head .dsx-multi .dsx-picker").innerText.trim(),
    document.querySelector(".bi-sync-stores .dsx-picker").innerText.trim(),
  ]), ["2 个店铺", "2 个店铺"], "弹框与页头共用店铺范围");
  assert.ok(await read(() => document.querySelector(".bi-scope").innerText.includes("未核验") &&
    !document.querySelector(".bi-scope-actions")), "未核验的店铺仍禁止同步");
  await key("Escape");
  assert.ok(await read(() => document.activeElement.matches(".bi-sync-stores .dsx-picker") && !document.querySelector(".bi-sync-stores .dsx-menu")));
  await key("Escape");
  assert.ok(await read(() => !document.querySelector(".app-dialog") && document.activeElement.matches(".dsx-head-actions button[aria-haspopup=dialog]")));

  await go("/bi", "button.bi-overview-metric", 670, 375);
  await checkPicker(".dsx-range");
  const comparison = () => read(() => document.querySelector(".dsx-range-compare button").getAttribute("aria-checked"));
  const initial = await comparison();
  await click(send, ".dsx-range-compare button");
  assert.notEqual(await comparison(), initial);
  await click(send, ".dsx-range-presets button:nth-child(2)");
  assert.ok(await read(() => document.activeElement.matches(".dsx-range") && document.activeElement.innerText.includes("近 30 天")));
  await resize(320, 568);
  await delay(300);
  await checkPicker(".dsx-range");
  await click(send, ".dsx-range-custom button");
  assert.ok(await read(() => document.activeElement.matches(".dsx-range") && document.activeElement.innerText.includes("自定义")));
  await click(send, ".dsx-range");
  await delay(220);
  await click(send, ".dsx-range-presets button:nth-child(3)");
  await click(send, ".dsx-range");
  await delay(220);
  assert.ok(await read(() => {
    const pop = document.querySelector(".dsx-range-pop");
    const label = pop.querySelector(".dsx-menu-item.on .dsx-menu-text");
    const range = document.createRange();
    range.selectNodeContents(label);
    pop.scrollTop = pop.scrollHeight;
    return label.innerText === "近 90 天" && range.getClientRects().length === 1 &&
      pop.scrollWidth <= pop.clientWidth + 1 && pop.getBoundingClientRect().bottom <= innerHeight;
  }), "窄屏下已选日期预设不折行，面板在窗口内");
  await click(send, ".dsx-range-compare button");
  assert.equal(await comparison(), initial, "滚到面板底部仍能操作对比开关");
  await key("Escape");

  await go("/dashboard&tab=keyword", ".dsx-flag-label", 810, 768);
  await checkPicker(".dsx-head .dsx-picker[title='选择数据源']");
  await key("Escape");
  await click(send, ".dsx-head .dsx-picker:has(.dsx-flag-label)");
  await resize(360, 330);
  await delay(300);
  assert.ok(await read(() => {
    const pop = document.querySelector(".dsx-pop");
    const rect = pop.getBoundingClientRect();
    pop.scrollTop = pop.scrollHeight;
    return rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight && pop.scrollTop > 0;
  }), "缩小窗口后，站点菜单应在屏内独立滚动");
  await click(send, ".dsx-menu button:last-child");
  await waitFor(send, 'document.querySelector(".dsx-head .dsx-flag-label").innerText.includes("IT")', "选择最后一个站点");

  // 页头收紧后，在较矮的窗口中让店铺菜单下方仍然没有足够空间。
  await go("/store&tab=inventory", ".inv-board .inv-summary", 390, 565);
  await checkPicker(".dsx-picker");
  assert.ok(await read(() => document.querySelector(".dsx-pop").getBoundingClientRect().bottom <=
    document.querySelector(".dsx-picker.open").getBoundingClientRect().top), "底部店铺选择器应该向上展开");
  await click(send, ".dsx-title");
  assert.ok(await read(() => !document.querySelector(".dsx-pop")), "点击菜单外应关闭");

  await go("/store&tab=ads", ".ads-actions", 1440, 886);
  await waitFor(send, '!!document.querySelector(".qfab")', "额度浮标");
  for (const top of [0, 65, 150, 0]) {
    await evaluate(send, "document.querySelector('.content').scrollTop = " + top);
    await delay(120);
    const clear = await read(() => {
      const rows = [...document.querySelectorAll(".ads-row")];
      const types = rows.map(row => row.querySelector(".ads-camp-sub").innerText.match(/\b(SP|SB|SD)\b/)?.[0]);
      if (types.slice().sort().join(",") !== "SB,SD,SP,SP") return false;
      return rows.every((row, i) => {
        const buttons = [...row.querySelectorAll(".ads-actions button")];
        if (types[i] !== "SP") return !buttons.length && row.querySelector(".ads-actions").innerText === "仅查看";
        if (buttons.map(button => button.innerText.trim()).join(",") !== "小时,调预算") return false;
        return buttons.every(button => {
          const r = button.getBoundingClientRect();
          return [.1, .3, .5, .7, .9].every(f => button.contains(document.elementFromPoint(r.x + r.width * f, r.y + r.height / 2)));
        });
      }) && !localStorage.getItem("ivyea-agent-fab-pos");
    });
    assert.ok(clear, "滚动后小时与调预算按钮都应可点，自动避让不写入拖动位置");
  }
  await go("/store&tab=inventory", ".inv-board .inv-summary", 390);
  await read(() => { document.querySelector(".content").scrollTop = 1e5; });
  await delay(150);
  assert.ok(await read(() => document.querySelector(".dsx-table-foot").getBoundingClientRect().bottom <=
    document.querySelector(".ivyea-agent-fab").getBoundingClientRect().top), "库存末行和页脚应能滚到悬浮组上方");
  const approval = () => read(() => {
    const mode = document.querySelector(".cc-chip-menu.cc-chip-mode .cc-chip-label");
    const bar = mode.closest(".cc-bar");
    const reachable = [...bar.querySelectorAll("button")].every(b => {
      const r = b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    });
    return [mode.innerText, mode.clientWidth > 0 && mode.clientWidth >= mode.scrollWidth, reachable];
  });
  await click(send, ".ivyea-agent-fab");
  await waitFor(send, "!!document.querySelector('.ivyea-agent-panel .cc-bar')", "悬浮窗输入框");
  await delay(300);
  assert.deepEqual(await approval(), ["只读", true, true]);
  for (const width of [1440, 390]) {
    await go("/console", ".cc-scenes", width);
    const rows = await read(() => [...document.querySelectorAll(".cc-scene")].map(e => e.offsetTop));
    const counts = [...new Set(rows)].map(top => rows.filter(y => y === top).length);
    assert.deepEqual(counts, width === 1440 ? [3, 3] : [2, 2, 2]);
    assert.deepEqual(await approval(), ["只读", true, true]);
  }
  await click(send, ".cc-chip-goal");
  await waitFor(send, "document.querySelector('.cc-chip-goal').ariaPressed === 'true'", "目标模式");
  assert.deepEqual(await approval(), ["完全放行", true, true]);

  await go("/store&panel=browse&multi=1", ".lxu-table tbody tr", 1280);
  await read(() => document.querySelector(".lxu-table th button").focus());
  for (const [code, order, sid] of [["Enter", "descending", "100000202"], ["Space", "ascending", "101"]]) {
    await key(code);
    const sorted = await read(() => [
      document.querySelector(".lxu-table th:has(button:focus)")?.getAttribute("aria-sort"),
      document.querySelector(".lxu-table tbody td").innerText,
    ]);
    assert.deepEqual(sorted, [order, sid], "领星工具的排序、首行与焦点");
  }
  await key("Escape");
  // 我的店铺记住上次打开的标签。确保这两种模拟响应都由广告看板读取。
  await go("/store&tab=ads&lxoff=1", ".dsx-empty-action", 390);
  assert.ok(await read(() => document.querySelector(".dsx-empty").innerText.includes("去配置领星")));
  await go("/store&tab=ads&lxerr=1", ".dsx-notice.bad", 390);
  assert.ok(await read(() => document.querySelector('.dsx-notice[role="alert"]').innerText.includes("504 upstream")
    && !document.querySelector(".dsx-empty-action")), "接口错误应保留原始原因");

  await go("/bi", ".bi-currency .dsx-infotip", 320);
  await read(() => document.querySelector(".bi-currency .dsx-infotip").focus());
  for (const [width, height] of [[320, 680], [320, 270], [390, 680]]) {
    await resize(width, height);
    await delay(150);
    assert.ok(await read(() => {
      const box = document.querySelector('[role="tooltip"]').getBoundingClientRect();
      return box.left >= 7 && box.right <= innerWidth - 7 && box.top >= 7 && box.bottom <= innerHeight - 7;
    }), "金额口径提示在视口内");
  }
  await key("Escape");
  assert.ok(await read(() => !document.querySelector('[role="tooltip"]') && document.activeElement.matches(".dsx-infotip")));
  console.log("board-controls: ok");
} finally {
  browser?.chrome.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 3 }).catch(() => undefined);
}
