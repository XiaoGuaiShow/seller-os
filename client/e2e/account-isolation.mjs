// Run in client/ against the real application with the harness API only.
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-accounts-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  async function tab() {
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params = {}) => cdp.send(method, params, sessionId);
    await send("Page.enable");
    return send;
  }
  const send = await tab();
  const read = (expr) => evaluate(send, expr);
  const go = async (route, as = "workspace", tab = "") => {
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route + "&as=" + as + "&source=ready&tab=" + tab });
    await waitFor(send, `location.pathname === "${route}" && new URLSearchParams(location.search).get("as") === "${as}" && !!document.querySelector(".sb-acct")`, "账号页面加载", 25000);
  };
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.legacyReads = [];
    const get = Storage.prototype.getItem;
    Storage.prototype.getItem = function(key) {
      if (["seller-os-assistant-sessions", "ops-market-history", "seller-os-pulse-keywords-v1"].includes(key))
        window.legacyReads.push(key);
      return get.call(this, key);
    };
    if (!sessionStorage.seeded) {
      sessionStorage.seeded = "1";
      localStorage.setItem("seller-os-assistant-sessions", JSON.stringify([{id:"old",turns:[{role:"user",content:"owner-only"}]}]));
      localStorage.setItem("ops-market-history", JSON.stringify([{id:"old",query:"owner-only",report:"private"}]));
      localStorage.setItem("seller-os-pulse-keywords-v1", JSON.stringify(["private-keyword"]));
      localStorage.setItem("seller-os-home-category-q", "owner-unknown");
      localStorage.setItem("seller-os.account.1:seller-os-home-category-q", "admin-query");
      localStorage.setItem("seller-os.account.7:seller-os-home-category-q", "user-query");
      localStorage.setItem("seller-os.account.3:seller-os-home-category-q", "other-query");
      localStorage.setItem("ivyea-ops.console.queue:mine", "admin-queue");
      localStorage.setItem("draft_input_project", "admin-draft");
    }
  ` });
  await go("/console");
  await waitFor(send, '!!document.querySelector("textarea")', "任务台加载");
  assert.deepEqual(await read("window.legacyReads"), []);
  await go("/market");
  await waitFor(send, '!!document.querySelector("input")', "调研页面加载");
  assert.deepEqual(await read("window.legacyReads"), []);
  await go("/dashboard", "workspace", "keyword");
  await waitFor(send, '!!document.querySelector(\'input[aria-label="添加关键词"]\')', "监控列表加载");
  assert.deepEqual(await read("window.legacyReads"), []);
  const category = 'document.querySelector(\'input[placeholder="ASIN 或类目"]\')?.value';
  await go("/dashboard", "workspace", "market");
  await waitFor(send, category + ' === "user-query"', "个人查询");
  assert.equal(await read(`["seller-os-assistant-sessions","ops-market-history","seller-os-pulse-keywords-v1"]
    .every(k => localStorage.getItem(k) !== null)`), true);
  const storage = await read(`(async () => {
    const mod = performance.getEntriesByType("resource").find(r => r.name.includes("/lib/accountStorage.ts"));
    const {accountLocal, accountSession} = await import(mod.name);
    const keys = ["ivyea-ops.console.queue:mine", "draft_input_project"];
    const before = keys.map(k => accountLocal.getItem(k));
    keys.forEach(k => accountLocal.setItem(k, "private"));
    accountSession.setItem("seller-os-agent-handoff", "personal");
    return [before, keys.map(k => localStorage.getItem(k)), keys.map(k => accountLocal.getItem(k))];
  })()`);
  assert.deepEqual(storage, [[null, null], ["admin-queue", "admin-draft"], ["private", "private"]]);
  await go("/dashboard", "admin", "market");
  await waitFor(send, category + ' === "admin-query"', "管理员查询仍可用");
  await go("/dashboard", "workspace", "market");
  await waitFor(send, category + ' === "user-query"', "再次切回普通账号");
  const other = await tab();
  await other("Page.navigate", { url: ORIGIN + "/login?as=workspace#tradeos=once&state=check" });
  await waitFor(other, 'location.pathname === "/console" && !!document.querySelector(".sb-acct")', "第二个标签完成统一登录");
  await waitFor(send, 'location.pathname === "/console" && !location.search.includes("as=workspace") && !!document.querySelector(".sb-acct")', "其他标签更新登录后重置页面");
  await evaluate(other, 'document.querySelector(".sb-acct").click()');
  const exit = '[...document.querySelectorAll("[role=menuitem]")].find(b => b.innerText.includes("退出登录"))';
  await waitFor(other, '!!' + exit, "退出菜单");
  await evaluate(other, exit + ".click()");
  for (const page of [other, send]) {
    await waitFor(page, 'location.pathname === "/api/auth/tradeos/home"', "退出后两个标签都回官网");
    assert.ok(await evaluate(page, 'localStorage.getItem("seller-os.auth.changed")?.startsWith("logout:")'));
  }
  console.log("旧数据保护、账号分开存储、切换账号和多标签登录退出同步通过");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
