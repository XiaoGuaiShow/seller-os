// HARNESS_PORT=5289 node e2e/report-history.mjs。打开历史只读，主动生成才落库。
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-history-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = (expression) => evaluate(send, expression);
  await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  for (const part of ["market", "playbook"]) {
    await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
    await waitFor(send, 'location.pathname === "/console" && !!document.querySelector(".sb-acct")', "工作台加载", 20000);
    await read(`(() => {
      const orig = window.fetch;
      const entry = { id: "saved", mode: "keyword", query: "台灯", marketplace: "US", data_source: "sellersprite",
        provider: "历史 AI", price: "19.95", cost: "3.14", report: ${JSON.stringify("原报告\n\n```csv\nProduct,Bid\nA,1.23\n```")}, elapsed_s: 1, ts: 1700000000000 };
      window.posts = [];
      window.generations = 0;
      window.failDelete = true;
      window.fetch = async (url, init) => {
        if (url === "/api/market/research" || url === "/api/playbook/generate") window.generations++;
        if (!String(url).startsWith("/api/${part}/history")) return orig(url, init);
        if (init?.method === "DELETE") return Response.json({ ok: !window.failDelete });
        if (init?.method === "POST") {
          const body = JSON.parse(init.body);
          window.posts.push(body);
          if (window.posts.length === 1) return new Response("保存失败", { status: 503 });
          return Response.json({ id: body.id });
        }
        return Response.json([entry]);
      };
      localStorage.setItem("seller-os-data-source", "sellersprite");
      history.pushState(null, "", "/${part}");
      dispatchEvent(new PopStateEvent("popstate"));
    })()`);
    const old = 'document.querySelector(\'.market-history-item-query[title="台灯"]\')';
    await waitFor(send, "!!" + old, "旧记录");
    const meta = await read(old + '.closest(".market-history-item").querySelector(".market-history-item-meta").innerText');
    assert.equal(meta.includes("19.95 USD"), part === "playbook");
    assert.equal(meta.includes("1s"), part === "market");
    await read(old + ".click()");
    await waitFor(send, 'document.querySelector(".market-report-body")?.innerText.includes("原报告")', "历史正文");
    await read('document.querySelector(".market-btn-dl").click()');
    await waitFor(send, '!!document.querySelector(".market-dl-menu")', "下载菜单");
    const labels = await read('[...document.querySelectorAll(".market-dl-label")].map(e => e.innerText)');
    assert.deepEqual(labels, part === "market"
      ? ["Markdown 原文", "表格数据", "网页报告"]
      : ["手册原文", "广告批量表", "网页手册"]);
    await read('document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }))');
    await waitFor(send, '!document.querySelector(".market-dl-menu")', "点外侧关闭菜单");
    const generate = part === "market" ? "生成报告" : "生成打法";
    await read(`[...document.querySelectorAll(".mkx-row button")].find(b => b.innerText.trim() === "${generate}").click()`);
    await waitFor(send, '!!document.querySelector(".market-progress-wrap")', "重新生成");
    assert.deepEqual(await read("window.posts"), [], part + " 打开历史不应发起保存请求");
    await waitFor(send, '!document.querySelector(".market-progress-wrap") && window.posts.length > 0', "新报告写入");
    const saved = await read("window.posts");
    assert.equal(saved.length, 1);
    assert.equal(saved[0].query, "台灯");
    assert.notEqual(saved[0].id, "saved");
    assert.match(saved[0].report, /市场概况/);
    if (part === "playbook") assert.deepEqual([saved[0].price, saved[0].cost], ["19.95", "3.14"]);
    const cards = `document.querySelectorAll('.market-history-item-query[title="台灯"]')`;
    const retry = '[...document.querySelectorAll("button")].find(b => b.innerText === "重试保存")';
    await waitFor(send, "!!" + retry, "保存失败可重试");
    assert.equal(await read(cards + ".length"), 1);
    assert.match(await read('document.querySelector(".market-report-body").innerText'), /市场概况/);
    await read(`(() => { const button = ${retry}; button.click(); button.click(); })()`);
    await waitFor(send, cards + ".length === 2", "重试成功才新增记录");
    assert.deepEqual(await read("window.posts"), [saved[0], saved[0]]);
    assert.equal(await read("window.generations"), 1);

    await read('[...document.querySelectorAll("button")].find(b => b.innerText.startsWith("历史")).click()');
    const drawer = 'document.querySelector(".market-history-drawer.open")';
    await waitFor(send, "!!" + drawer, "打开历史抽屉");
    const del = cards + '[1].closest(".market-history-item").querySelector(".market-history-item-del")';
    await read(del + ".click()");
    await waitFor(send, drawer + '.innerText.includes("未确认删除")', "删除失败保留记录");
    assert.equal(await read(cards + ".length"), 2);
    await read(drawer + '.querySelector(".market-history-hd-clear").click()');
    await waitFor(send, drawer + '.innerText.includes("未全部清空")', "部分清空提示");
    assert.equal(await read(drawer + '.querySelectorAll(".market-history-item").length'), 2);
    await read("window.failDelete = false");
    await read(del + ".click()");
    await waitFor(send, cards + ".length === 1", "重试单删");
    await read(drawer + '.querySelector(".market-history-hd-clear").click()');
    await waitFor(send, cards + ".length === 0", "重试清空");
    console.log(part, "回看无写入，保存重试复用编号且只生成一次，单删和部分清空失败可重试");
  }

  // 列表没读全时不能清空。列表完整但旧条目未能写入时，保留本地副本和已加载记录的操作。
  for (const unavailable of [true, false]) {
    await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
    await waitFor(send, 'location.pathname === "/console" && !!document.querySelector(".sb-acct")', "工作台加载", 20000);
    await read(`(() => {
      const orig = window.fetch;
      const old = { id: "old", query: "旧灯", mode: "keyword", marketplace: "US", ts: 123, report: "原文" };
      localStorage.setItem("ops-market-history", JSON.stringify([old]));
      window.fetch = (url, init) => {
        if (url !== "/api/market/history") return orig(url, init);
        if (${unavailable} || init?.method === "POST") return Promise.resolve(new Response("", { status: 503 }));
        return Promise.resolve(Response.json([{ ...old, id: "remote", query: "已存", elapsed_s: 2 }]));
      };
      history.pushState(null, "", "/market?q=lamp");
      dispatchEvent(new PopStateEvent("popstate"));
    })()`);
    const message = unavailable ? "历史记录未完整加载" : "部分旧报告未确认导入";
    await waitFor(send, `document.body.innerText.includes("${message}")`, "导入提醒");
    assert.equal(await read('JSON.parse(localStorage.getItem("ops-market-history"))[0].id'), "old");
    assert.equal(await read('!!document.querySelector(".rh-clear")'), !unavailable);
    await read('localStorage.removeItem("ops-market-history")');
  }

  // 携带搜索词时不自动切到正在运行的任务。清空只能移除已结束的任务。
  await send("Page.navigate", { url: ORIGIN + "/?r=/market&insrun=1&q=lamp" });
  const rows = 'document.querySelectorAll(".rh-inline .market-history-item")';
  await waitFor(send, rows + ".length > 1", "同时展示生成中和已结束的任务");
  await read('document.querySelector(".rh-clear").click()');
  await waitFor(send, rows + ".length === 1", "保留生成中的任务");
  assert.match(await read(rows + "[0].innerText"), /生成中/);
  assert.equal(await read(rows + '[0].querySelector(".market-history-item-del") === null'), true);
  console.log("历史卡片、下载菜单和运行中任务保护通过");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
