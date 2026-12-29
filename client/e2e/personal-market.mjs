// 真实工作台 + 仅模拟 HTTP。HARNESS_PORT=52632 node e2e/personal-market.mjs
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
  await open("analysis-only", "/tools");
  await byText("个人数据源");
  const pick = async name => read(`(() => {
    const s = document.querySelector("select:has(option[value='sellersprite'])");
    s.value = "${name}"; s.dispatchEvent(new Event("change", { bubbles: true }));
  })()`);
  const form = 'input[type=password]';
  await wait("!!document.querySelector('select:has(option[value=sellersprite])')", "市场数据源选项");
  await pick("sellersprite");
  await wait(has("卖家精灵 MCP V2"), "个人卖家精灵");
  await write(form, "example-sprite-key");
  await byText("保存密钥");
  await wait(has("密钥已保存"), "已保存卖家精灵");
  assert.equal(await read(`document.querySelector('${form}').value`), "");
  await pick("sif");
  await write(form, "example-sif-key");
  await byText("保存密钥");
  await wait(has("密钥已保存"), "已保存 SIF");
  await forbidden(/^\/amazon\/source\/sif\/connect$/);
  await byText("接入 SIF");
  await wait(has("开始采样"), "需明确确认");
  await byText("取消", ".confirm-card");
  await forbidden(/^\/amazon\/source\/sif\/connect$/);
  await byText("接入 SIF");
  await byText("开始采样", ".confirm-card");
  await wait(has("已接入 SIF"), "采样成功");
  await forbidden(hostApi);
  assert.equal(await read(`window.requests.filter(x => x === "/amazon/source/sif/connect").length`), 1);
  assert.equal(await read("JSON.stringify([localStorage,sessionStorage]).includes('example-sif-key')"), false);
  await read("history.pushState({}, '', '/market'); window.dispatchEvent(new PopStateEvent('popstate'));");
  await wait("!!document.querySelector('button[title=选择数据源]')", "市场调研");
  await click(send, 'button[title=选择数据源]');
  await wait("!!document.querySelector('button[role=option]:not(:disabled)')", "选择已配置的源");
  const enabled = await read("[...document.querySelectorAll('button[role=option]:not(:disabled)')].map(b => b.innerText.trim())");
  assert.deepEqual(enabled, ["卖家精灵", "SIF"]);
  await byText("SIF", ".dsx-menu");
  await wait("document.querySelector('button[title=选择数据源]').innerText.includes('SIF')", "使用 SIF");
  await open("admin", "/market");
  await wait("!!document.querySelector('button[title=选择数据源]')", "切换账号");
  await click(send, 'button[title=选择数据源]');
  await wait("!!document.querySelector('button[role=option]:disabled')", "独立配置");
  assert.equal(await read("document.querySelectorAll('button[role=option]:not(:disabled)').length"), 0);
  assert.deepEqual(errors, []);
  console.log("个人市场数据源、显式采样、账号切换通过");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
