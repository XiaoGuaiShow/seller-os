// 真实工作台 + 仅模拟 HTTP。HARNESS_PORT=52632 node e2e/workbench-accounts.mjs
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, click, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-workbench-test-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expression => evaluate(send, expression);
  const wait = async (expression, label) => {
    try { await waitFor(send, expression, label, 15000); }
    catch (error) {
      console.error(await read("[location.href, document.body.innerText.slice(-500), window.requests?.slice(-15)]"));
      throw error;
    }
  };
  const errors = [];
  cdp.on("Runtime.exceptionThrown", (params, id) => {
    if (id === sessionId) errors.push(params.exceptionDetails?.exception?.description || params.exceptionDetails?.text);
  });
  await Promise.all([send("Page.enable"), send("Runtime.enable")]);
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 980, deviceScaleFactor: 1, mobile: false });
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.requests = [];
    window.addEventListener("harness:request", event => window.requests.push(event.detail));
  ` });
  const open = async (as, route, extra = "", expected = route) => {
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route + "&as=" + as + extra });
    await wait(`location.pathname === "${expected}" && !!document.querySelector(".sb-acct")`, "进入 " + expected);
  };
  const has = text => `document.body.innerText.includes(${JSON.stringify(text)})`;
  const byText = async (text, root = "body") => {
    const button = `[...document.querySelectorAll('${root} button')].find(b => b.innerText.trim() === ${JSON.stringify(text)})`;
    await wait("!!" + button, text);
    await read(button + ".click()");
  };
  const write = async (selector, text) => {
    await wait(`!!document.querySelector('${selector}')`, selector);
    await click(send, selector);
    await send("Input.insertText", { text });
  };
  const forbidden = async pattern => {
    const paths = await read("window.requests");
    assert.deepEqual(paths.filter(value => pattern.test(value)), []);
  };
  const hostApi = /^\/(?:host|agents|ivyea-agent|global-agent|automation|skill-tools|setup|auth\/permissions)(?:\/|$)/;
  const accountApi = /^\/(?:brain|schedules|mail|bi|home|insight)(?:\/|$)/;
  await open("workspace", "/console", "&session=host-history");
  await wait("!!document.querySelector('.cc-hero .cc-input') && !!document.querySelector('.sb-workspace')", "完整任务台");
  assert.equal(await read(has("主机会话")), false);
  await write(".cc-input", "仅限普通账号的历史记录");
  await click(send, ".cc-send");
  await wait(has("这是当前账号的模拟答复") + " && location.search.includes('thread=')", "个人会话");
  await forbidden(hostApi);
  await send("Page.reload");
  await wait(has("这是当前账号的模拟答复") + " && !!document.querySelector('.sb-sess.active')", "刷新恢复会话");
  await byText("归档");
  await wait(has("恢复"), "已归档");
  await byText("恢复");
  await wait("!!document.querySelector('.cc-input')", "恢复会话");
  await forbidden(hostApi);

  await open("workspace", "/automation", "&new=1");
  await byText("新建任务", ".schx");
  await write(".schx-form input.dsx-input", "个人验证任务");
  await write(".schx-form textarea", "生成本周任务清单");
  await byText("保存", ".schx-form");
  await wait(has("个人验证任务") + " && !!document.querySelector('.schx-item')", "个人计划创建");
  await byText("历史", ".schx-item");
  await wait("window.requests.includes('/schedules/text-0/runs')", "个人计划历史");
  await forbidden(hostApi);

  await open("workspace", "/brain", "&scope=host&tab=governance", "/console");
  await wait("!!document.querySelector('.cc-input')", "无主机知识库权限");
  await forbidden(hostApi);
  await open("workspace", "/permissions", "", "/console");
  await wait("!!document.querySelector('.cc-input')", "越权页面保护");
  await forbidden(hostApi);
  await open("user", "/agents", "", "/inbox");
  await wait(has("收件箱"), "无模块授权");
  await forbidden(hostApi);
  await forbidden(accountApi);

  for (const [route, selector] of [
    ["/dashboard", ".home-tab-body input"], ["/market", ".market-page input"],
    ["/playbook", ".market-page input"], ["/keywords", ".kws-page input"],
    ["/tools", ".tlx input"], ["/asin/B012345678", ".adx-title"],
  ]) {
    await open("analysis-only", route, "&source=ready");
    await wait(`!!document.querySelector('${selector}')`, "个人分析 " + route);
    await forbidden(hostApi);
    await forbidden(/^\/(?:brain|schedules|mail|bi|listing|store)(?:\/|$)/);
  }
  await open("brain-only", "/brain", "&tab=pages");
  await wait("!!document.querySelector('.brx-preview-md')", "独立知识库权限");
  await forbidden(hostApi);
  await forbidden(/^\/brain\/(?:chat|memory)/);
  await open("chat-only", "/console");
  await wait("!!document.querySelector('.cc-input')", "仅普通对话权限");
  assert.equal(await read(has("引用店铺报表")), false);
  await forbidden(hostApi);
  await open("admin", "/console");
  await wait(has("主机会话") + " && " + has("个人会话") + " && !!document.querySelector('.cc-input')", "主机与个人会话");
  assert.equal(await read(has("仅限普通账号的历史记录")), false);
  await read(`document.querySelector('button[title="新建个人会话"]').click()`);
  await wait(has("个人记忆") + " && location.search.includes('thread=new')", "管理员的个人任务");
  await write(".cc-input", "仅限管理员的历史记录");
  await click(send, ".cc-send");
  await wait(has("这是当前账号的模拟答复"), "管理员个人会话");
  await open("admin", "/automation", "&new=1");
  await wait("window.requests.includes('/host/schedules')", "主机计划路径");
  assert.equal(await read("window.requests.includes('/schedules')"), false);
  await byText("个人计划", ".auto-list");
  await wait("window.requests.includes('/schedules')", "管理员个人计划路径");
  assert.equal(await read(has("个人验证任务")), false);
  await open("admin", "/permissions");
  await wait(has("demo@example.test"), "账号权限页");
  await open("host-only", "/console", "&thread=new");
  await wait(has("主机会话") + " && !!document.querySelector('.cc-input')", "仅主机授权");
  assert.equal(await read(has("个人会话")), false);
  await forbidden(accountApi);
  await open("host-only", "/automation", "&step=account");
  await wait("window.requests.includes('/automation/overview')", "仅主机计划");
  assert.equal(await read(has("个人计划")), false);
  await forbidden(accountApi);
  assert.deepEqual(errors, []);
  console.log("完整任务台、账号隔离、刷新归档、计划范围、越权拦截、主机独立授权通过");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
