/** 本地真实组件树 + 模拟接口。运行 HARNESS_PORT=5297 node e2e/board-layout.mjs */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-layout-"));
const harness = await startHarness();
let browser;
try {
  browser = await WsCDP.launch(chromeArgs(profile));
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => cdp.send(method, params, sessionId);
  const read = (fn) => evaluate(send, "(" + fn.toString() + ")()");
  const resize = async (width) => {
    await send("Emulation.setDeviceMetricsOverride", {
      width, height: width < 600 ? 844 : 900, deviceScaleFactor: 1, mobile: width < 600,
    });
    await delay(300);
  };
  const open = async (route, selector) => {
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route });
    await waitFor(send, "!!document.querySelector(" + JSON.stringify(selector) + ")", route, 30000);
    await evaluate(send, "document.fonts.ready.then(() => true)");
    await delay(300);
    assert.equal(await read(() => document.documentElement.dataset.family), "ivy");
  };
  const noOverflow = async () => {
    const extra = await read(() => {
      const c = document.querySelector(".content");
      return c.scrollWidth - c.clientWidth;
    });
    assert.ok(extra <= 1, "整个内容区被撑宽 " + extra + "px");
  };
  const checkAdsStats = async (cols) => {
    const values = await read(() => {
      const cells = [...document.querySelectorAll(".dsx-stat")];
      const clipped = cells.filter(cell => [...cell.querySelectorAll(".dsx-metric-label, .dsx-metric-value")].some(e =>
        e.scrollWidth > e.clientWidth + 1 || e.getBoundingClientRect().right > cell.getBoundingClientRect().right + 1));
      return [cells.length, cells.filter(c => c.offsetTop === cells[0].offsetTop).length, clipped.map(c => c.innerText)];
    });
    assert.deepEqual(values, [6, cols, []]);
    const overview = await read(() => {
      const panel = document.querySelector(".ads-board");
      return [panel.querySelector(".ads-currency .dsx-picker").innerText,
        panel.querySelectorAll(".dsx-stat-notice, .dsx-notice.warn").length,
        [...panel.querySelectorAll(".dsx-stat .dsx-metric-value")].map(el => el.innerText)];
    });
    assert.deepEqual(overview, ["美元 USD", 0, ["$1,162.57", "$4,393.64", "173", "26.5%", "$0.48", "2,416"]]);
    await noOverflow();
  };

  await resize(1440);
  await open("/store&tab=ads", ".ads-row");
  await checkAdsStats(6);
  const chooseType = async (label, amount) => {
    const target = JSON.stringify(label);
    await evaluate(send, `[...document.querySelectorAll(".ads-types button")].find(e => e.innerText === ${target}).click()`);
    await waitFor(send, `document.querySelector(".ads-types [aria-selected=true]")?.innerText === ${target} &&
      document.querySelector(".dsx-stat .dsx-metric-value")?.innerText === ${JSON.stringify(amount)}`, label);
    await noOverflow();
  };
  assert.equal(await read(() => document.querySelector(".ads-types [aria-selected=true]").innerText), "全部广告");
  assert.equal(await read(() => document.querySelectorAll(".ads-row").length), 4);
  assert.equal(await read(() => document.querySelectorAll(".ads-row .ads-actions button").length), 4);
  await chooseType("SB", "$2.73");
  assert.equal(await read(() => document.querySelector(".ads-row").innerText.includes("JP-品牌视频")), true);
  assert.equal(await read(() => !!document.querySelector(".ads-actions, .ads-issues")), false);
  await chooseType("SD", "$260.49");
  assert.equal(await read(() => !!document.querySelector(".ads-actions, .ads-issues")), false);
  await chooseType("SP", "$899.36");
  assert.equal(await read(() => document.querySelectorAll(".ads-row .ads-actions button").length), 4);
  await chooseType("全部广告", "$1,162.57");
  const statSize = () => read(() => getComputedStyle(document.querySelector(".dsx-stat .dsx-metric-value")).fontSize);
  assert.equal(await statSize(), "26px", "常春藤宽屏保留原来的字阶");
  const actionsPinned = () => read(() => {
    const actions = document.querySelector(".ads-actions");
    const wrap = actions.closest(".dsx-page-table");
    return getComputedStyle(actions).position === "sticky" &&
      Math.abs(actions.getBoundingClientRect().right - wrap.getBoundingClientRect().right) < 1;
  });
  assert.ok(await actionsPinned(), "宽表固定操作列");
  await resize(1024);
  await checkAdsStats(3);
  await read(() => document.querySelector(".sb-toggle").click());
  await delay(350);
  await checkAdsStats(6);
  await read(() => document.querySelector(".sb-toggle").click());
  await resize(901);
  await checkAdsStats(3);
  await resize(390);
  await checkAdsStats(2);
  assert.equal(await statSize(), "20px", "主题不能覆盖窄卡片字号");
  assert.equal(await actionsPinned(), false, "窄表给数据列留出空间");

  await read(() => document.querySelector(".ads-currency .dsx-picker").click());
  await waitFor(send, '!!document.querySelector(".ads-currency .dsx-menu-item")', "显示汇总币种");
  await read(() => document.querySelectorAll(".ads-currency .dsx-menu-item")[1].click());
  await waitFor(send, 'document.querySelector(".dsx-stat .dsx-metric-value")?.innerText === "¥8,138.02"', "人民币汇总");
  assert.ok(await read(() => document.querySelector(".ads-tbl").innerText.includes("£412.6")), "活动仍按本币");
  await noOverflow();
  await chooseType("SD", "¥1,823.4");
  await read(() => document.querySelector(".ads-store-link").click());
  await waitFor(send, 'document.querySelector(".dsx-stat .dsx-metric-value")?.innerText === "£202.6"', "单店展示推广");
  assert.equal(await read(() => document.querySelector(".ads-types [aria-selected=true]").innerText), "SD");
  await chooseType("全部广告", "£902.1");
  await waitFor(send, 'document.querySelector(".dsx-stat .dsx-metric-value")?.innerText === "£902.1"', "单店本币");
  assert.equal(await read(() => !!document.querySelector(".ads-currency")), false);
  await open("/store&tab=ads&adswarm=1", ".ads-row");
  await checkAdsStats(2);
  await open("/store&tab=ads&adsync=ok&adswarm=1", ".ads-asof");
  const adsState = () => read(() => [
    document.querySelector(".ads-asof")?.textContent.split(" · ")[0],
    document.querySelector(".dsx-stat .dsx-metric-value")?.innerText,
    document.querySelector(".ads-toolbar .dsx-toolbar-end button:last-child")?.disabled,
    document.querySelector(".ads-actions button:last-child")?.disabled,
  ]);
  assert.deepEqual(await adsState(), ["本地同步", "$1,000", false, false]);
  await noOverflow();
  const refreshAds = () => read(() => document.querySelector(".ads-toolbar .dsx-toolbar-end button:last-child").click());
  await refreshAds();
  assert.deepEqual(await adsState(), ["缓存", "$1,000", true, true]);
  const synced = () => waitFor(send, 'document.querySelector(".ads-asof")?.textContent.startsWith("领星取数")', "领星已核对");
  await synced();
  assert.deepEqual(await adsState(), ["领星取数", "$1,162.57", false, false]);
  await open("/store&tab=ads&adsync=ok", ".ads-asof");
  await refreshAds();
  await chooseType("SB", "$2.73");
  await delay(1500);
  assert.equal((await adsState())[1], "$2.73", "切换广告类型后旧核对结果不得覆盖新范围");
  await open("/store&tab=ads&adsync=fail", ".ads-asof");
  await refreshAds();
  await waitFor(send, 'document.querySelector(".ads-board")?.innerText.includes("仍显示上次缓存")', "核对失败保留缓存");
  assert.deepEqual(await adsState(), ["缓存", "$1,000", false, true]);
  await noOverflow();
  await open("/store&tab=ads&adsync=stale", ".ads-asof");
  assert.deepEqual(await adsState(), ["缓存", "$1,000", false, true]);
  await read(() => {
    history.replaceState(null, "", location.href.replace("adsync=stale", "adsync=ready"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await waitFor(send, 'document.querySelector(".dsx-stat .dsx-metric-value")?.innerText === "$1,162.57"', "预热完成后重读本地");
  assert.deepEqual(await adsState(), ["本地同步", "$1,162.57", false, false]);
  await open("/store&tab=ads&adsync=empty", ".ads-board .dsx-notice");
  assert.ok(await read(() => document.querySelector(".ads-board").innerText.includes("还没有完整缓存")));
  assert.equal(await read(() => document.querySelectorAll(".ads-board .dsx-stat").length), 0);
  await open("/store&tab=ads&fxgap=1", ".ads-board .dsx-notice.warn");
  assert.deepEqual(await read(() => [...document.querySelectorAll(".dsx-stat .dsx-metric-value")].map(el => el.innerText)),
    ["—", "—", "173", "—", "—", "2,416"]);
  await noOverflow();

  await open("/store&tab=inventory", ".inv-board .inv-summary");
  const tileColors = await read(() => [...document.querySelectorAll(".dsx-ftile-value")].map(e => getComputedStyle(e).color));
  assert.notEqual(tileColors[0], tileColors[1], "断货筛选需要突出的数字颜色");
  const initial = await read(() => document.querySelectorAll(".inv-summary").length);
  const out = await read(() => Number(document.querySelector(".dsx-ftile.bad .dsx-ftile-value").textContent));
  assert.ok(out > 0 && out < initial, "样例中应同时有断货与正常的商品组");
  await read(() => document.querySelector(".dsx-ftile.bad").click());
  await waitFor(send, '!!document.querySelector(".dsx-ftile.bad[aria-selected=true]") && document.querySelectorAll(".inv-summary").length === ' + out, "筛选断货");
  await read(() => document.querySelector(".dsx-ftile.bad").click());
  await waitFor(send, '!!document.querySelector(".dsx-ftile:first-child[aria-selected=true]") && document.querySelectorAll(".inv-summary").length === ' + initial, "再次点击恢复全部库存");
  for (const w of [390, 360]) {
    await resize(w);
    const visible = await read(() => {
      const row = document.querySelector(".inv-summary");
      const wrap = row.closest(".inv-wrap");
      return getComputedStyle(row).display === "grid" && wrap.scrollWidth <= wrap.clientWidth + 1 &&
        [".inv-product", 'td[data-label="采购未交"]', 'td[data-label="FBA 在途"]', ".inv-state", ".inv-mark"].every(sel => {
          const box = row.querySelector(sel).getBoundingClientRect();
          return box.width > 0 && box.left >= 0 && box.right <= innerWidth;
        });
    });
    assert.ok(visible, w + "px 库存卡片应显示商品、采购未交、在途、状态和跟进");
    await noOverflow();
  }
  await waitFor(send, '!!document.querySelector(".inv-expanded .inv-hero")', "默认展开首行");
  assert.equal(await read(() => document.querySelectorAll(".inv-nodes button").length), 6);
  await read(() => document.querySelector(".inv-toggle").click());
  await waitFor(send, '!document.querySelector(".inv-expanded")', "收起商品");
  await read(() => document.querySelector(".inv-toggle").click());
  await waitFor(send, '!!document.querySelector(".inv-expanded")', "打开库存分组明细");
  await read(() => document.querySelector(".inv-nodes button").click());
  await waitFor(send, 'document.querySelector(".inv-evidence")?.innerText.includes("采购与交付")', "核对采购单");
  await read(() => document.querySelectorAll(".inv-links button")[3].click());
  await waitFor(send, '!!document.querySelector(".inv-advice")', "显示领星建议");
  assert.ok(await read(() => !document.querySelector(".inv-panels") && !document.querySelector(".inv-stations")));
  await read(() => document.querySelector(".inv-follow").click());
  await waitFor(send, '!!document.querySelector(".inv-mark[aria-pressed=true]")', "加入跟进");
  await read(() => document.querySelector(".inv-follow").click());
  await waitFor(send, '!!document.querySelector(".inv-todo textarea")', "查看清单");
  await read(() => document.querySelector(".inv-todo input").click());
  await waitFor(send, '!!document.querySelector(".inv-todo s")', "标为已完成");
  await read(() => document.querySelector(".inv-todo .dsx-btn").click());
  await waitFor(send, '!document.querySelector(".inv-list") && !!document.querySelector(".inv-summary.is-open .inv-mark[aria-pressed=true]")', "清单定位商品");
  await noOverflow();
  await read(() => document.querySelector(".inv-toggle").click());
  await read(() => { const input = document.querySelector(".inv-find"); input.focus(); input.select(); });
  await send("Input.insertText", { text: "no-such-sku" });
  await waitFor(send, 'document.querySelector(".content").innerText.includes("没有符合条件的记录")', "库存空结果");
  assert.ok(await read(() => !!document.querySelector('.dsx-empty-title[role="status"]')));
  await noOverflow();
  await resize(1024);
  await open("/store&tab=inventory", ".inv-board .inv-summary");
  const opaque = await read(() => {
    const ctx = document.createElement("canvas").getContext("2d");
    return [...document.querySelectorAll(".inv-board th, .inv-board td:first-child")].every(cell => {
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = getComputedStyle(cell).backgroundColor;
      ctx.fillRect(0, 0, 1, 1);
      return ctx.getImageData(0, 0, 1, 1).data[3] === 255;
    });
  });
  assert.ok(opaque, "表头与冻结列需要不透明底色");

  await resize(320);
  await open("/bi", "button.bi-overview-metric");
  for (const [width, cols] of [[320, 2], [390, 2], [670, 4]]) {
    await resize(width);
    const metrics = await read(() => {
      const rail = document.querySelector(".bi-overview-metrics");
      const rows = new Map();
      const split = [];
      for (const cell of rail.querySelectorAll("button.bi-overview-metric")) {
        const value = cell.querySelector("strong");
        const range = document.createRange();
        range.selectNodeContents(value);
        if (range.getClientRects().length !== 1 || value.scrollWidth > value.clientWidth + 1) split.push(value.innerText);
        const top = Math.round(cell.getBoundingClientRect().top);
        if (!rows.has(top)) rows.set(top, []);
        rows.get(top).push(value.getBoundingClientRect().top);
      }
      const lines = [...rows.values()];
      return [rail.scrollWidth <= rail.clientWidth + 1, split, lines.map(row => row.length),
        lines.every(row => Math.max(...row) - Math.min(...row) <= 1)];
    });
    assert.deepEqual(metrics, [true, [], Array(8 / cols).fill(cols), true], width + "px 指标无需横滑，同行数字对齐且金额不断行");
  }
  await read(() => document.querySelector("button.bi-overview-metric:last-child").click());
  await waitFor(send, 'document.querySelector(".bi-daily h2")?.innerText.includes("客单价")', "末项仍能切换趋势图");

  await resize(1440);
  await open("/bi&tab=detail&bi=many", ".bi-tbl tbody tr:nth-child(30)");
  await read(() => document.querySelector(".bi-tbl th[aria-sort=descending] button").focus());
  for (const [code, key, keyCode, order] of [["Enter", "Enter", 13, "ascending"], ["Space", " ", 32, "descending"]]) {
    // 旧表也会短暂显示新的 aria-sort。等模拟请求返回、表格重新挂载后再验证焦点。
    await read(() => { document.querySelector(".bi-tbl").dataset.beforeSort = ""; });
    for (const type of ["keyDown", "keyUp"]) {
      await send("Input.dispatchKeyEvent", {
        type, key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode,
        text: type === "keyDown" ? (code === "Enter" ? "\r" : " ") : undefined,
      });
    }
    // 新表首帧后还可能再次挂载。空格在 keyup 激活，按下和松开之间不能换按钮。
    await waitFor(send, `(async () => {
      const button = document.querySelector(".bi-tbl:not([data-before-sort]) th[aria-sort=${order}] button:focus");
      if (!button) return false;
      await new Promise(resolve => setTimeout(resolve, 120));
      return button === document.activeElement;
    })()`, code + " 排序后新表保留焦点");
  }
  await read(() => localStorage.setItem("seller-os.sidebar.width", "420"));
  for (const w of [1440, 901, 390]) {
    await resize(w);
    if (w === 901) {
      await open("/bi&tab=detail&bi=many", ".bi-tbl tbody tr:nth-child(30)");
      assert.equal(await read(() => document.querySelector(".sb").offsetWidth), 420);
    }
    await waitFor(send, '!!document.querySelector(".bi-tbl tbody tr:nth-child(30)")', w + "px 明细行就绪");
    await noOverflow();
    await read(() => {
      document.querySelector(".content").scrollTop = 480;
      document.querySelector(".bi-tbl").parentElement.scrollLeft = 200;
    });
    await delay(120);
    const pinned = await read(() => {
      const table = document.querySelector(".bi-tbl");
      const pageHead = document.querySelector(".dsx-head");
      const top = getComputedStyle(pageHead).position === "sticky" ? pageHead.getBoundingClientRect().bottom :
        document.querySelector(".content").getBoundingClientRect().top;
      const th = table.querySelector("th").getBoundingClientRect();
      return table.parentElement.scrollLeft > 0 && table.getBoundingClientRect().top < top &&
        Math.abs(th.top - top) < 2 && Math.abs(th.left - table.parentElement.getBoundingClientRect().left) < 1 &&
        document.elementFromPoint(th.left + 10, th.top + 10)?.closest("th") === table.querySelector("th");
    });
    assert.ok(pinned, w + "px 双向滚动后表头与首列应在可见区域交汇");
  }
  await read(() => localStorage.removeItem("seller-os.sidebar.width"));
  await resize(1024);
  await open("/listing&lst=full", ".lst-project-card");
  await read(() => document.querySelector(".lst-project-card").click());
  await waitFor(send, "!!document.querySelector('.lsx-step')", "Listing 步骤");
  const checkSteps = async cols => {
    const result = await read(() => {
      const steps = [...document.querySelectorAll(".lsx-step")];
      const fits = steps.every(step => {
        const box = step.getBoundingClientRect();
        return [...step.querySelectorAll(".lsx-step-label,.lsx-step-state,.lsx-step-dot")].every(e => {
          const r = e.getBoundingClientRect();
          const text = document.createRange();
          text.selectNodeContents(e);
          return r.width > 0 && r.left >= box.left && r.right <= box.right && e.scrollWidth <= e.clientWidth + 1 &&
            (e.matches(".lsx-step-dot") || text.getClientRects().length === 1);
        });
      });
      return [steps.length, steps.filter(e => e.offsetTop === steps[0].offsetTop).length, fits];
    });
    assert.deepEqual(result, [4, cols, true]);
  };
  await checkSteps(2);
  await read(() => document.querySelector(".sb-toggle").click());
  await delay(350);
  await checkSteps(4);
  await read(() => document.querySelector(".sb-toggle").click());
  await resize(901);
  await checkSteps(2);
  await open("/listing&lst=full", ".lst-project-card");
  await read(() => document.querySelector(".lst-project-card").click());
  await waitFor(send, "!!document.querySelector('.lsx-step')", "窄屏 Listing 步骤");
  await checkSteps(2);
  await resize(390);
  await checkSteps(2);

  const checkHeader = async () => {
    const issues = await read(() => {
      const row = document.querySelector(".dsx-head-row");
      const frame = row.getBoundingClientRect();
      const issues = [];
      const fields = row.querySelectorAll(".dsx-head-main,.dsx-head-meta,.dsx-meta-item,.dsx-head-end");
      // 手机上标题和筛选可能拆到不同的行，display:contents 本身没有矩形，直接测它的子项。
      for (const e of [...fields].flatMap(el => getComputedStyle(el).display === "contents" ? [...el.children] : [el])) {
        const r = e.getBoundingClientRect();
        if (!r.width || r.left < frame.left - 1 || r.right > frame.right + 1 ||
            e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1) issues.push(e.className);
      }
      const selected = row.querySelector('[aria-selected="true"]');
      if (selected) {
        const r = selected.getBoundingClientRect(), strip = selected.parentElement.getBoundingClientRect();
        if (r.left < strip.left - 1 || r.right > strip.right + 1 ||
            !selected.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))) issues.push(selected.innerText);
        if (selected.matches(".dsx-tab") && Math.abs(r.bottom - frame.bottom) > 1) issues.push("标签脱离底线");
      }
      return issues;
    });
    assert.deepEqual(issues, [], "页头状态完整，选中项可见且可点击");
  };
  await open("/keywords", ".dsx-head-meta");
  await checkHeader();
  for (const route of ["/bi", "/store&tab=ads", "/dashboard", "/brain&tab=pages", "/capabilities"]) {
    await resize(1440);
    await open(route, ".dsx-head.has-tabs .dsx-tab.on");
    await checkHeader();
    assert.ok(await read(() => {
      const box = s => document.querySelector(".dsx-head " + s).getBoundingClientRect();
      const tabs = box(".dsx-tabs"), title = box(".dsx-head-main");
      const end = document.querySelector(".dsx-head-end");
      const active = getComputedStyle(document.querySelector(".dsx-head .dsx-tab.on"));
      return box(".dsx-head-row").height === 56 && tabs.left >= title.right && tabs.left - title.right <= 24 &&
        (!end || tabs.right <= end.getBoundingClientRect().left) &&
        parseFloat(active.borderBottomWidth) > 0 && active.borderBottomColor !== "rgba(0, 0, 0, 0)";
    }), route + " 宽屏标题紧邻页签、选中项有底线、操作区无重叠");
    await resize(320);
    await checkHeader();
    assert.ok(await read(() => {
      const tabs = document.querySelector(".dsx-head .dsx-tabs").getBoundingClientRect();
      return tabs.top >= document.querySelector(".dsx-head .dsx-title").getBoundingClientRect().bottom;
    }), route + " 手机页签独占一行");
  }
  await resize(1440);
  await open("/brain&tab=governance", ".kgx-views");
  await checkHeader();
  assert.equal(await read(() => document.querySelector(".dsx-head-row").offsetHeight), 56, "宽屏保留单行页头");
  await resize(1024);
  await checkHeader();
  await open("/bi", "button.bi-overview-metric");
  await checkHeader();
  await resize(901);
  await open("/inbox&filter=quota", ".ib-page .dsx-seg .on");
  await checkHeader();
  await read(() => localStorage.setItem("seller-os.sidebar.width", "420"));
  await open("/bi&tab=detail&bi=many", ".bi-tbl tbody tr:nth-child(30)");
  await checkHeader();
  await resize(320);
  await checkHeader();
  // 短标签在 320px 已经能全部放下。模拟加大字号，强制出现横滑，再检查重排后的位置。
  await read(() => document.querySelector(".dsx-tabs").style.setProperty("--type-body", "20px"));
  await delay(250);
  const scrollBefore = await read(() => document.querySelector(".dsx-tabs").scrollLeft);
  assert.ok(scrollBefore > 0, "窄屏已横滑到选中标签");
  await read(() => document.querySelector(".dsx-range").click());
  await waitFor(send, '!!document.querySelector(".dsx-range-pop")', "日期面板打开");
  await read(() => document.querySelector(".dsx-range").click());
  await delay(200);
  assert.equal(await read(() => document.querySelector(".dsx-tabs").scrollLeft), scrollBefore, "收起筛选后保留标签条位置");
  assert.ok(await read(() => document.querySelector(".dsx-tab.on").innerText.includes("明细")));
  await checkHeader();
  await open("/bi&multi=1", "button.bi-overview-metric");
  await read(() => document.querySelector(".dsx-multi .dsx-picker").click());
  await waitFor(send, '!!document.querySelector(".dsx-menu .in-group input")', "多账号店铺列表");
  // 店名与分组名是否同前缀，都应显示原名和编号，分组仍能整组选取。
  assert.deepEqual(await read(() => [...document.querySelectorAll(".dsx-menu .in-group")]
    .map(el => el.textContent).sort()), [
    "Demo-CA · #102", "Demo-US · #101", "Northpeak-US · #100000201", "欧洲-DE · #104", "欧洲-UK · #103",
  ]);
  assert.ok(await read(() => [...document.querySelectorAll(".dsx-menu-group-pick")]
    .some(el => el.textContent.includes("主账号 · 欧洲") && el.textContent.includes("2 个站点"))));
  await read(() => {
    const item = [...document.querySelectorAll(".dsx-menu .in-group")].find(el => el.textContent.includes("#103"));
    item.querySelector("input").click();
  });
  await waitFor(send, 'document.querySelector(".dsx-multi .dsx-picker-label").textContent === "主账号 · 欧洲-UK · #103"', "选中店名不重复");
  await read(() => document.querySelector(".dsx-multi .dsx-picker").click());
  assert.ok(await read(() => {
    const label = document.querySelector(".dsx-multi .dsx-picker-label");
    return label.scrollWidth <= label.clientWidth + 1 && label.scrollHeight <= label.clientHeight + 1 &&
      label.getBoundingClientRect().bottom <= label.parentElement.getBoundingClientRect().bottom;
  }), "窄屏下示例账号、站点和编号不能丢失");

  await resize(901);
  await open("/dashboard&tab=market", ".cw-search");
  assert.ok(await read(() => {
    const head = document.querySelector(".cw-search").closest(".dsx-card-hd");
    const box = head.getBoundingClientRect();
    const title = head.querySelector(".dsx-card-titles").getBoundingClientRect();
    return title.width > box.width / 2 && head.scrollWidth <= head.clientWidth + 1 &&
      [...head.querySelectorAll("input,button")].every(e => e.getBoundingClientRect().right <= box.right + 1);
  }), "侧栏加宽后，类目快照的标题、输入框与分析按钮都在卡片内");
  await noOverflow();
  await open("/tools", ".tlx-grid");
  await noOverflow();

  await send("Emulation.setTouchEmulationEnabled", { enabled: true });
  await resize(320);
  await open("/tools", ".tlx-grid");
  await noOverflow();
  await open("/asin/B0DEMO0001&marketplace=US", ".adx-actions-row");
  await noOverflow();
  assert.ok(await read(() => {
    const copy = document.querySelector(".adx-meta .dsx-code-copy");
    return getComputedStyle(copy).opacity === "1" && copy.offsetWidth >= 24 && copy.offsetHeight >= 24;
  }), "触屏能直接看到复制按钮");
  await open("/store&tab=inventory", ".inv-board .inv-summary");
  await noOverflow();
  assert.ok(await read(() => {
    const foot = document.querySelector(".inv-foot");
    const copy = document.querySelector(".inv-board .dsx-code-copy");
    return foot.scrollWidth <= foot.clientWidth + 1 && foot.scrollHeight <= foot.clientHeight + 1 &&
      copy.getBoundingClientRect().right <= copy.closest("td").getBoundingClientRect().right + 1;
  }), "库存表尾可换行，复制按钮留在商品列内");
  console.log("board-layout: ok");
} finally {
  browser?.chrome.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 3 }).catch(() => undefined);
}
