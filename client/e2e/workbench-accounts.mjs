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
  for (const role of ["workspace", "admin"]) {
    await open(role, "/console", "&thread=new&modelRejected=1");
    await wait(has("个人记忆") + " && !!document.querySelector('.cc-input')", "进入个人任务");
    await write(".cc-input", "保留本次提问");
    await click(send, ".cc-send");
    await wait(has("请检查 API 密钥") + " && " + has("保留本次提问"), "个人模型错误");
    await byText("检查文本模型");
    await wait("!!document.querySelector('.app-dialog[aria-label=个人配置] .ps-panel[aria-label=\"AI 文本模型\"] select')", "直达个人文本模型");
    assert.equal(await read("!!document.querySelector('.hs-in-dialog')"), false);
    assert.equal(await read("window.requests.filter(p => p.endsWith('/messages')).length"), 1);
    if (role === "workspace") await forbidden(hostApi);
  }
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
  // Personal and host settings share the same workbench, never the same grants.
  const settingsMenu = async () => {
    await click(send, ".sb-acct");
    await wait("!!document.querySelector('.sb-menu')", "账户菜单");
  };
  const personalSettings = async () => {
    await settingsMenu();
    assert.equal(await read(has("主机管理")), false);
    await byText("个人配置", ".sb-menu");
    await wait("!!document.querySelector('.app-dialog[aria-label=个人配置]')", "个人配置");
  };
  const choose = async value => read(`(() => {
    const select = document.querySelector(".ps-panel select");
    select.value = ${JSON.stringify(value)};
    select.dispatchEvent(new Event("change", { bubbles: true }));
  })()`);
  const fits = () => read(`[...document.querySelectorAll(".ps-nav, .ps-panel")].every(el =>
    el.clientWidth > 0 && el.clientHeight > 0 && el.scrollWidth <= el.clientWidth + 1)`);
  await open("workspace", "/inbox");
  await personalSettings();
  await wait("!!document.querySelector('.ps-panel .bi-connection')", "个人领星表单");
  assert.equal(await read("document.querySelectorAll('.ps-nav button').length"), 5);
  assert.ok(await fits());
  await write(".ps-panel input:not([type=password])", "test-app");
  await write(".ps-panel input[type=password]", "test-example");
  await byText("保存并核验", ".ps-panel");
  await wait(has("已核验 2 家店铺"), "核验领星目录");
  await byText("市场数据", ".ps-nav");
  await wait("!!document.querySelector('.ps-panel select')", "市场数据源");
  for (const value of ["sorftime", "sellersprite", "sif"]) {
    await choose(value);
    await wait("!!document.querySelector('.ps-panel input[type=password]:enabled')", "市场密钥");
    await write(".ps-panel input[type=password]", "test-market-" + value);
    await byText("保存密钥", ".ps-panel");
    await wait(has("密钥已保存"), value + " 保存");
    assert.equal(await read("document.querySelector('.ps-panel input[type=password]').value"), "");
  }
  await forbidden(/\/sif\/connect/);
  await byText("AI 文本模型", ".ps-nav");
  await wait(has("使用内置文本服务"), "默认文本服务");
  await choose("deepseek");
  await write(".ps-panel input:not([type=password])", "example-model");
  await write(".ps-panel input[type=password]", "test-text");
  await byText("保存文本模型", ".ps-panel");
  await wait(has("已配置 · DeepSeek · example-model"), "文本模型保存");
  await byText("AI 生图", ".ps-nav");
  await write(".ps-panel input:not([type=password])", "image-demo");
  await write(".ps-panel input[type=password]", "test-image");
  await byText("保存接口", ".ps-panel");
  await wait(has("已配置 · image-demo"), "生图配置保存");
  await byText("我的邮箱", ".ps-nav");
  await write(".ps-panel input[type=email]", "test@163.com");
  await write(".ps-panel input[type=password]", "test-mail");
  await byText("保存邮箱", ".ps-panel");
  await wait(has("收取邮件"), "邮箱配置保存");
  await forbidden(/^\/(settings|mail\/sync|auth\/permissions|connections|global-agent)(?:\/|$)/);
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await wait("window.innerWidth <= 390", "窄屏");
  assert.ok(await fits(), "个人配置在窄屏溢出");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 980, deviceScaleFactor: 1, mobile: false });
  await open("listing-only", "/inbox");
  await personalSettings();
  await wait("!!document.querySelector('.ps-nav')", "Listing 单项授权");
  assert.deepEqual(await read("[...document.querySelectorAll('.ps-nav button')].map(b => b.innerText.trim())"), ["AI 文本模型", "AI 生图"]);
  await forbidden(/^\/(bi|mail|settings|amazon|auth\/permissions|connections)(?:\/|$)/);
  await open("user", "/inbox");
  await personalSettings();
  await wait(has("当前账号没有可配置的个人功能"), "无业务授权");
  await forbidden(/^\/(bi|mail|settings|personal-model|image-translate|amazon|auth\/permissions|connections)(?:\/|$)/);
  await open("admin", "/inbox");
  await settingsMenu();
  await byText("主机管理", ".sb-menu");
  await wait("document.querySelectorAll('.host-settings-links a').length === 3", "主机管理快捷入口");
  await click(send, ".host-settings-links a[href='/permissions']");
  await wait("location.pathname === '/permissions' && !document.querySelector('.hs-in-dialog')", "账号权限跳转");

  await open("user", "/inbox", "&inbox=empty");
  await wait(has("刷新权限"), "无授权时说明开通方法");
  assert.equal(await read(has("打开任务台")), false);
  await open("bi-only", "/inbox", "&inbox=empty");
  await byText("打开经营分析");
  await wait("location.pathname === '/bi'", "只推荐已有权限的入口");
  await open("workspace", "/inbox", "&inbox=partial");
  await wait(has("重新读取"), "消息读取不完整");
  assert.equal(await read(has("收件箱是空的")), false);

  await open("workspace", "/console", "&wn=fresh");
  await wait(has("从一个具体问题开始"), "首次个人任务引导");
  assert.equal(await read(has("工作区和审批方式")), false);
  await byText("跳过", ".tour-card");
  await open("admin", "/console", "&wn=fresh");
  await wait(has("从主机任务开始"), "主机任务引导");
  await byText("跳过", ".tour-card");
  await open("workspace", "/console", "&wn=keep");
  await new Promise(resolve => setTimeout(resolve, 1000));
  assert.equal(await read("!!document.querySelector('.tour-card')"), false);
  await settingsMenu();
  await byText("本页引导", ".sb-menu");
  await wait(has("从一个具体问题开始"), "手动重看个人引导");

  assert.deepEqual(errors, []);
  console.log("完整任务台、账号隔离、刷新归档、计划范围、越权拦截、主机独立授权、个人配置与主机管理通过");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
