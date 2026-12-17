/**
 * AI 用量与账号 → AI 额度：在真实 <App/> 里看一遍（数据是验证台的 /monitor/quota 假接口，状态照本机真跑的结果摆）。
 *
 * 验证额度显示、提醒跳转和移动布局。
 *   1. 四家都列出来：读到的写每个窗口的「已用」（2026-12-10 用户：各家官方都显示已用，剩余显示看不惯），
 *      剩余写在小字里；读不到的照实写原因 + 下一步，原文能展开；每家有自己的标志
 *   2. 小标和仪表优先看当前账号，没有当前账号才看余量最少的一家。点其他卡片只影响仪表。
 *   3. 页面上不出现完整邮箱（只给打码后的账号）
 *   4. 额度提醒使用警示色，常态进度条保持绿色。
 *   5. 收件箱有额度提醒时多一个「AI 额度」筛选，点提醒跳回 /servmon#quota
 *   6. 手机宽度不横向溢出
 *
 * 跑：HARNESS_PORT=5297 node e2e/quota-panel.mjs
 */
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { WsCDP, chromeArgs, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const cards = `[...document.querySelectorAll("#quota .qp-card")]`;
const card = (name) => `${cards}.find((c) => c.querySelector(".qp-name b").innerText === ${JSON.stringify(name)})`;
const barColors = (name) => `[...${card(name)}.querySelectorAll(".qp-bar i")].map((i) => getComputedStyle(i).backgroundColor)`;

async function checkBadge(send, label, text) {
  await waitFor(send, '!!document.querySelector(".qfab .qp-mark img")', "额度小标读取完成");
  const badge = await evaluate(send, `(() => {
    const el = document.querySelector(".qfab");
    return { title: el.title, text: el.innerText.replace(/\\s/g, ""), visible: el.checkVisibility({ visibilityProperty: true }) };
  })()`);
  assert.ok(badge.visible, "额度小标应可见");
  assert.ok(badge.title.includes(label), badge.title);
  assert.equal(badge.text, text);
}

// 手动触发分钟轮询，补读仍用真实计时器。故障只注入验证台的 axios 适配器。
async function checkPolling(send) {
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    performance.setResourceTimingBufferSize(3000);
    const polls = new Map(), start = window.setInterval, stop = window.clearInterval;
    window.setInterval = (fn, ms, ...args) => {
      const id = start(fn, ms, ...args);
      if (ms === 60000) polls.set(id, fn);
      return id;
    };
    window.clearInterval = id => { polls.delete(id); stop(id); };
    window.tick = () => polls.forEach(fn => fn());
  ` });
  await send("Page.navigate", { url: `${ORIGIN}/?r=/servmon&synced=manual` });
  await waitFor(send, 'document.querySelectorAll("#quota .acx-sec").length === 2 && !!document.querySelector(".qfab")', "账号区和额度小标");
  await evaluate(send, `
    (async () => {
      const url = performance.getEntriesByType("resource").find(e => new URL(e.name).pathname.endsWith("/src/api/client.ts")).name;
      const { api } = await import(url);
      const normal = api.defaults.adapter;
      window.fault = { accounts: "network", quota: "gateway", switches: 0 };
      api.defaults.adapter = async config => {
        const fail = (status, data) => { throw Object.assign(new Error("Network Error"), {
          isAxiosError: true, config, code: status ? "ERR_BAD_RESPONSE" : "ERR_NETWORK",
          response: status ? { status, data } : undefined,
        }); };
        if (config.url.endsWith("/switch")) {
          fault.switches++;
          fail(409, { detail: "切换失败，请核对账号" });
        }
        if (config.url === "/monitor/accounts" || config.url === "/monitor/quota") {
          const mode = fault[config.url.split("/").pop()];
          if (mode === "network") fail();
          if (mode === "gateway") fail(502, { cloudflare_error: true, status: 502, error_code: 502 });
          if (mode === "business") fail(422, { detail: "账号配置有误" });
          if (mode === "hidden") fail(403, { detail: "无权限" });
        }
        return normal(config);
      };
      document.querySelector(".qfab").click();
      tick();
    })()
  `);
  const alerts = (root) => `[...document.querySelectorAll("${root} .qp-alert")].map(el => el.innerText)`;
  const combined = (root) => `${alerts(root)}.length === 1 && ${alerts(root)}[0].includes("额度和账号数据暂时")`;
  await waitFor(send, `${combined("#quota")} && ${combined(".qpop")}`, "页面和小卡各有一条中断提示");
  assert.match((await evaluate(send, alerts("#quota")))[0], /上次的数据/);
  assert.match((await evaluate(send, alerts(".qpop")))[0], /上次的额度数据/, "小卡首次读取账号失败，只有额度有缓存");
  assert.equal(await evaluate(send, 'getComputedStyle(document.querySelector("#quota [role=status].qp-alert")).display'), "block");
  assert.equal(await evaluate(send, 'document.querySelectorAll("#quota .acx-sec").length'), 2);
  assert.equal(await evaluate(send, 'document.querySelector("#quota .qp-focus-hd b").innerText'), "Codex · 当前");
  await evaluate(send, 'fault.quota = null; document.querySelector(".acx-sec .acx-card button[title^=切到]").click()');
  await waitFor(send, `${alerts("#quota")}.includes("切换失败，请核对账号")`, "手动切换错误");
  await waitFor(send, `${alerts("#quota")}.some(t => t.startsWith("账号数据暂时"))`, "额度补读成功，账号仍在重试");
  await evaluate(send, 'fault.accounts = null; window.dispatchEvent(new Event("online"))');
  await waitFor(send, `${alerts("#quota")}.length === 1 && !${alerts(".qpop")}.length`, "网络恢复");
  assert.deepEqual(await evaluate(send, alerts("#quota")), ["切换失败，请核对账号"]);
  assert.equal(await evaluate(send, "fault.switches"), 1, "切换请求只发一次");
  await evaluate(send, 'fault.accounts = "business"; tick()');
  await waitFor(send, `${alerts("#quota")}.filter(t => t.includes("账号配置有误")).length === 1`, "显示业务错误");
  await evaluate(send, 'fault.accounts = "hidden"; tick()');
  await waitFor(send, '!document.querySelector("#quota .acx")', "失去权限后隐藏旧账号");
}

async function run() {
  const harness = await startHarness();
  const profile = await mkdtemp(path.join(os.tmpdir(), "ivyea-quota-profile-"));
  const { cdp, chrome } = await WsCDP.launch(chromeArgs(profile));
  const shots = process.env.SHOT_DIR || os.tmpdir();
  try {
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params = {}) => cdp.send(method, params, sessionId);
    const errors = [];
    cdp.on("Runtime.exceptionThrown", (params, s) => {
      if (s === sessionId) errors.push(params.exceptionDetails?.exception?.description || params.exceptionDetails?.text);
    });
    await Promise.all([send("Page.enable"), send("Runtime.enable")]);
    await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

    const open = async () => {
      await send("Page.navigate", { url: `${ORIGIN}/?r=/servmon` });
      await waitFor(send, `${cards}.length === 4`, "四张额度卡", 120_000);   // 冷启动的验证台第一次编译要一会儿
    };
    await open();

    await waitFor(send, `document.body.innerText.includes("Token 使用量") && document.body.innerText.includes("示例模型")`, "AI 用量和最近调用");
    const pageText = await evaluate(send, "document.body.innerText");
    assert.ok(pageText.includes("AI 用量与账号") && pageText.includes("最近 AI 调用"));
    assert.doesNotMatch(pageText, /进程管理|资源使用率|nginx 访问日志/);
    assert.equal(await evaluate(send, 'document.querySelectorAll(\'a[href="/terminal"]\').length'), 0);

    // 1
    const claude = await evaluate(send, `${card("Claude Code")}.innerText`);
    assert.ok(claude.includes("已用 83%") && claude.includes("剩 17%") && claude.includes("当前会话（5 小时）")
      && claude.includes("本周（全部模型）"), claude);
    // 每家有标志（不是首字母方块）
    const marks = await evaluate(send, `${cards}.map((c) => !!c.querySelector(".qp-mark img"))`);
    assert.deepEqual(marks, [true, true, true, true], "额度卡缺标志：" + marks);
    // 进度条宽度 = 已用
    const w = await evaluate(send, `${card("Claude Code")}.querySelector(".qp-bar i").style.width`);
    assert.equal(w, "83%", "进度条应按已用画：" + w);
    assert.match(claude, /小时 \d+ 分后重置/);
    const codex = await evaluate(send, `${card("Codex")}.innerText`);
    assert.ok(codex.includes("读不到") && codex.includes("登录失效") && codex.includes("codex login"), codex);
    assert.equal(await evaluate(send, `!!${card("Codex")}.querySelector(".qp-raw")`), false);
    await evaluate(send, `${card("Codex")}.querySelector(".qp-raw-btn").click()`);
    await waitFor(send, `${card("Codex")}.querySelector(".qp-raw")?.innerText.includes("401")`, "展开原文");
    assert.ok((await evaluate(send, `${card("Grok")}.innerText`)).includes("grok login"));

    // 2
    const focus = () => evaluate(send, `[document.querySelector("#quota .qp-focus-hd b").innerText, document.querySelector("#quota .qg-num").innerText.replace(/\\s/g, "")]`);
    assert.deepEqual(await focus(), ["Claude Code", "83%"]);
    await checkBadge(send, "Claude Code", "5h83%周56%");
    await evaluate(send, `${card("Antigravity")}.click()`);
    await waitFor(send, `document.querySelector("#quota .qp-focus-hd b").innerText === "Antigravity"`, "切到 Antigravity");
    assert.deepEqual(await focus(), ["Antigravity", "55%"]);

    // 3
    const leak = await evaluate(send, `(document.querySelector("#quota").innerText.match(/[\\w.+-]{3,}@[\\w-]+\\.[\\w.]+/g) || [])`);
    assert.deepEqual(leak, [], "出现了没打码的邮箱");

    // 4
    await evaluate(send, `document.getElementById("quota").scrollIntoView({ block: "start" })`);
    await delay(300);
    await writeFile(path.join(shots, "quota-panel.png"),
      Buffer.from((await send("Page.captureScreenshot", { format: "png" })).data, "base64"));
    // 当前会话余量偏低，本周余量正常。
    const bars = await evaluate(send, barColors("Claude Code"));
    assert.notEqual(bars[0], bars[1]);
    assert.equal(bars[1], "rgb(8, 113, 78)", "正常余量应使用成功色");

    // 5
    await send("Page.navigate", { url: `${ORIGIN}/?r=/inbox` });
    await waitFor(send, `[...document.querySelectorAll(".dsx-seg button")].some((b) => b.innerText.includes("AI 额度"))`, "收件箱的 AI 额度筛选", 30_000);
    await evaluate(send, `[...document.querySelectorAll(".dsx-seg button")].find((b) => b.innerText.includes("AI 额度")).click()`);
    await waitFor(send, `document.querySelectorAll(".ibx-item").length === 1 && document.querySelector(".ibx-kind").innerText === "AI 额度"`, "只剩额度提醒");
    await evaluate(send, `document.querySelector(".ibx-item").click()`);
    await waitFor(send, `location.pathname === "/servmon" || new URLSearchParams(location.search).get("r") === "/servmon" || location.href.includes("servmon")`, "跳到AI 用量与账号", 15_000);
    await waitFor(send, `${cards}.length === 4`, "额度卡出现", 30_000);

    // 6
    await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await open();
    await delay(300);
    const overflow = await evaluate(send, `document.documentElement.scrollWidth - document.documentElement.clientWidth`);
    assert.ok(overflow <= 1, `手机宽度横向溢出 ${overflow}px`);
    const clipped = await evaluate(send, `(() => {
      const box = document.querySelector("#quota").getBoundingClientRect();
      return [...document.querySelectorAll("#quota .qp-card, #quota .qp-focus, #quota .qp-actions button")]
        .filter((el) => el.getBoundingClientRect().right > box.right + 0.5).map((el) => el.className);
    })()`);
    assert.deepEqual(clipped, [], "手机宽度有东西伸出面板：" + clipped.join(" | "));
    await evaluate(send, `document.getElementById("quota").scrollIntoView({ block: "start" })`);
    await delay(300);
    await writeFile(path.join(shots, "quota-panel-mobile.png"),
      Buffer.from((await send("Page.captureScreenshot", { format: "png" })).data, "base64"));

    // 本机账号显示只读快照，服务端账号仍按原有流程切换。默认看当前，即使其他账号余量更少。
    const synced = '#quota [aria-label="同步账号"]';
    for (const state of ["ok", "stale"]) {
      await send("Page.navigate", { url: `${ORIGIN}/?r=/servmon&synced=${state}` });
      await waitFor(send, `document.querySelectorAll('${synced} [role=listitem]').length === 3`, "本机账号");
      assert.deepEqual(await focus(), ["Codex · 当前", state === "ok" ? "47%" : "—%"]);
      const badgeText = state === "ok" ? "周47%" : "当前—";
      await checkBadge(send, "Codex · 当前", badgeText);
      assert.equal(await evaluate(send, `document.querySelectorAll('${synced} button').length`), 0);
      const text = await evaluate(send, `document.querySelector('#quota').innerText`);
      assert.doesNotMatch(text, /Orca|本机|Codex 现在没有登录/i);
      assert.match(text, /Pro Max · 本周剩 26%/);
      assert.match(text, /API Key · 按量计费/);
      assert.ok(await evaluate(send, `!!document.querySelector('.acx-sec .acx-card button[title^="切到"]')`));
      assert.ok(await evaluate(send, `document.documentElement.scrollWidth <= window.innerWidth + 1`));
      await evaluate(send, `${card("Codex · 系统默认")}.click()`);
      await waitFor(send, `document.querySelector(".qp-focus-hd b").innerText === "Codex · 系统默认"`, "查看系统默认额度");
      assert.deepEqual(await focus(), ["Codex · 系统默认", "74%"]);
      await checkBadge(send, "Codex · 当前", badgeText);
      assert.equal(await evaluate(send, `document.querySelector('${synced} .is-active b').innerText`), "Codex · 当前");
    }
    // 启用本机手动选择后仅非当前账号有按钮。取消不会改变当前账号。
    await send("Page.navigate", { url: `${ORIGIN}/?r=/servmon&synced=manual` });
    await waitFor(send, `document.querySelectorAll('${synced} button').length === 1`, "仅本机备选账号可切换");
    await evaluate(send, `document.querySelector('${synced} button').click()`);
    await waitFor(send, `document.querySelector('.confirm-msg')?.innerText.includes('Pro Max')`, "确认目标套餐");
    assert.equal(await evaluate(send, "document.querySelector('.confirm-title').innerText"), "切换 Codex 账号？");
    assert.match(await evaluate(send, "document.querySelector('.confirm-msg').innerText"), /这台 Mac 上新启动的 Codex/);
    await evaluate(send, "document.querySelector('.confirm-foot button').click()");
    await waitFor(send, "!document.querySelector('.confirm-title')", "取消本机切换");
    assert.deepEqual(await focus(), ["Codex · 当前", "47%"]);
    await checkPolling(send);
    assert.deepEqual(errors, []);
    console.log("quota-panel: ok");
  } finally {
    chrome.kill("SIGKILL");
    harness.kill("SIGTERM");
    await rm(profile, { recursive: true, force: true }).catch(() => undefined);
  }
}

run().catch((e) => { console.error(e); process.exit(1); });
