/** npm run build && node e2e/first-load.mjs。验证台没有生产 index.html，预加载须测真实构建。 */
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";

const profile = await mkdtemp(join(tmpdir(), "seller-first-load-"));
const html = await readFile("dist/index.html", "utf8");
const entry = html.match(/<script[^>]*src="([^"]+)"/)[1];
const auth = "/api/auth/me", setup = "/api/setup/status", status = "/api/lingxing/status";
const ads = "/api/cockpit/ads", datasets = "/api/lingxing/datasets", sellers = "/api/lingxing/read/sellers";

async function check(browser, role, ready) {
  const requests = [];
  let entrySent = false, authBeforeEntry = false, directoryAttempts = 0, authAttempts = 0;
  let releaseEntry;
  const authStarted = new Promise(resolve => { releaseEntry = resolve; });
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://localhost");
    const path = url.pathname;
    requests.push(path);
    res.setHeader("Cache-Control", "no-store");
    if (path.startsWith("/assets/")) {
      if (path === entry) {
        // 入口脚本等到校验请求发出才返回。不能靠固定毫秒数判断请求是否并行。
        await authStarted;
        entrySent = true;
      }
      res.setHeader("Content-Type", path.endsWith(".css") ? "text/css" : "text/javascript");
      const file = await readFile(join("dist", path)).catch(() => null);
      if (!file) res.statusCode = 404;
      return res.end(file);
    }
    if (!path.startsWith("/api/")) {
      res.setHeader("Content-Type", "text/html");
      res.setHeader("Set-Cookie", "fixture=1; Path=/; HttpOnly; SameSite=Lax");
      return res.end(html);
    }
    res.setHeader("Content-Type", "application/json");
    let body = { providers: [], items: [], sessions: [] };
    if (path === auth) {
      if (!entrySent) authBeforeEntry = req.headers.cookie?.includes("fixture=1");
      releaseEntry();
      authAttempts++;
      if (role === "anon" || (role === "expired" && authAttempts > 1)) res.statusCode = 401;
      if (role === "retry" && authAttempts === 1) res.statusCode = 502;
      body = { username: "tester", role: role === "user" ? "user" : "admin", permissions: [] };
    } else if (path === setup) {
      body = { needs_setup: role === "setup", checks: { password_set: false, agents: {} } };
    } else if (path === "/api/settings" && role === "setup") {
      body = { settings: {} };
    } else if (path === status) {
      if (role === "expired") res.statusCode = 401;
      body = { master_enabled: true, openapi_configured: true };
    } else if (path === datasets) {
      if (++directoryAttempts === 1) res.statusCode = 400;
      body = { datasets: [{ key: "sellers", label: "店铺", group: "基础", params: [], columns: [] }] };
    } else if (path === sellers) {
      body = { rows: [{ sid: 123, name: "测试店" }] };
    } else if (path === ads) {
      const now = new Date().toISOString();
      body = {
        data_from: now, data_to: now, currency: "USD", by_store: [], delta: {},
        scope: { days: 7, ad_type: "all", sids: [123], store_count: 1, skipped: [] },
        totals: { spend: 123.45, sales: 500, orders: 1, clicks: 20, impressions: 300, acos: 0.2469, cpc: 6.17 },
      };
      if (url.searchParams.get("preview") !== "true" || url.searchParams.has("force")) res.statusCode = 400;
    }
    res.end(JSON.stringify(body));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const origin = "http://127.0.0.1:" + server.address().port;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  try {
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const send = (method, params) => cdp.send(method, params, sessionId);
    if (role === "setup") {
      await send("Page.enable");
      await send("Page.addScriptToEvaluateOnNewDocument", {
        source: 'localStorage.setItem("seller-os.density", "compact")',
      });
    }
    await send("Page.navigate", { url: origin + "/store?tab=ads" });
    await waitFor(send, ready, role);
    assert.equal(authBeforeEntry, true, "下载入口脚本时已带凭证校验登录");
    assert.equal(requests.filter(p => p === setup).length, ["anon", "user"].includes(role) ? 0 : 1);
    assert.ok(!requests.includes(datasets) && !requests.includes(sellers));
    if (role === "expired") {
      assert.ok(requests.includes("/login") && !requests.includes(ads), "业务请求遇到 401 仍须退出");
      return;
    }
    if (role === "retry") {
      assert.equal(authAttempts, 2, "网络错误须重新验证，不能误判登出");
      assert.ok(!requests.includes("/login"));
      return;
    }
    if (role === "setup") {
      assert.ok(!requests.some(p => /^\/api\/(lingxing|cockpit)\//.test(p)));
      assert.equal(await evaluate(send, 'document.querySelectorAll(".setup-wizard__steps li").length'), 6);
      const action = 'document.querySelector(".setup-wizard__actions")';
      const labels = ["开始配置", "下一步", "下一步", "跳过", "跳过", "进入工作台"];
      for (const [i, label] of labels.entries()) {
        const button = `[...${action}.querySelectorAll("button")].find(b => b.textContent.includes("${label}"))`;
        await waitFor(send, `document.querySelector('.setup-wizard__steps li:nth-child(${i + 1})[aria-current="step"]') && !!(${button})`, label);
        assert.equal(await evaluate(send, `${button}.offsetHeight`), 28, "向导沿用紧凑密度");
        if (i > 0) assert.ok(await evaluate(send, 'document.activeElement.matches(".setup-wizard__panel")'));
        if (i < labels.length - 1) await evaluate(send, `${button}.click()`);
      }
      assert.ok(!requests.includes("/api/setup/complete"), "预览完成页不提交配置");
      return;
    }
    if (role !== "admin") {
      assert.ok(!requests.some(p => /^\/api\/(lingxing|cockpit)\//.test(p)));
      if (role === "anon") {
        assert.equal(await evaluate(send, "location.pathname"), "/login");
        assert.ok(!requests.includes("/login"), "未登录由路由切换到登录页，无需再下载一次网页");
      }
      return;
    }
    assert.equal(authAttempts, 1);
    assert.equal(requests.filter(p => p === ads).length, 1);
    assert.ok(requests.indexOf(setup) < requests.indexOf(status) && requests.indexOf(status) < requests.indexOf(ads));
    await evaluate(send, `document.querySelector('[title="数据浏览 / 审计 / 配置"]').click()`);
    await waitFor(send, '!!document.querySelector(".app-dialog-nav-item")', "领星工具");
    await evaluate(send, 'document.querySelector(".app-dialog-nav-item").click()');
    await waitFor(send, 'document.body.innerText.includes("读不到数据集")', "目录失败提示");
    await evaluate(send, `[...document.querySelectorAll(".lx-tools-body button")].find(b => b.innerText.includes("重试")).click()`);
    await waitFor(send, '!!document.querySelector(".lx-tools-body .lxu-table")', "目录重试");
    assert.equal(directoryAttempts, 2);
    assert.equal(requests.filter(p => p === ads).length, 1, "重试目录不重读广告");
  } finally {
    releaseEntry();
    await cdp.send("Target.closeTarget", { targetId });
    server.closeAllConnections();
    server.close();
  }
}

let browser;
try {
  browser = await WsCDP.launch(chromeArgs(profile).filter(arg => arg !== "--disable-web-security"));
  const board = 'document.querySelectorAll(".dsx-stat").length === 6 && document.body.innerText.includes("123.45")';
  const login = '!!document.querySelector("input[type=password]")';
  await check(browser, "admin", board);
  await check(browser, "anon", login);
  await check(browser, "expired", login);
  await check(browser, "retry", board);
  await check(browser, "user", 'location.pathname === "/dashboard"');
  await check(browser, "setup", 'document.body.innerText.includes("欢迎使用 SellerOS")');
  console.log("first-load: ok");
} finally {
  browser?.cdp.ws.close();
  browser?.chrome.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 3 }).catch(() => undefined);
}
