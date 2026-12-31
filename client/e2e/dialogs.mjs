/** HARNESS_PORT=5272 node e2e/dialogs.mjs — 真实 App + 模拟账号，不执行任何删除或授权。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-dialogs-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expression => evaluate(send, expression);
  const resize = (width, height) => send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  const open = route => send("Page.navigate", { url: ORIGIN + "/?r=" + route });
  const wait = selector => waitFor(send, `!!document.querySelector('${selector}')`, selector, 20000);
  const click = async selector => {
    await wait(selector);
    await read(`document.querySelector('${selector}').click()`);
  };
  async function escape() {
    for (const type of ["keyDown", "keyUp"]) {
      await send("Input.dispatchKeyEvent", { type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    }
  }
  async function checkCard(selector) {
    await wait(selector);
    await read(`Promise.all(document.querySelector('${selector}').getAnimations().map(a => a.finished))`);
    const bounds = await read(`(() => {
      const el = document.querySelector('${selector}'), r = el.getBoundingClientRect();
      return [r.left >= 0, r.top >= 0, r.right <= innerWidth + 1, r.bottom <= innerHeight + 1,
        el.scrollWidth <= el.clientWidth + 1, getComputedStyle(el).borderRadius];
    })()`);
    assert.deepEqual(bounds, [true, true, true, true, true, "10px"], selector);
  }

  await resize(1024, 480);
  await open("/console&wn=fresh");
  await wait(".tour-count");
  const hostTour = ["从主机任务开始", "提交前检查工作区和审批方式", "新建独立任务"];
  await read("document.fonts.ready.then(() => true)");
  for (const [width, height] of [[1024, 480], [1440, 900], [1280, 720], [1024, 480]]) {
    await resize(width, height);
    await waitFor(send, `Math.abs(document.querySelector('.tour-card').getBoundingClientRect().x * 2 +
      document.querySelector('.tour-card').offsetWidth - innerWidth) < 2 &&
      Math.abs(document.querySelector('.tour-card').getBoundingClientRect().y * 2 +
      document.querySelector('.tour-card').offsetHeight - innerHeight) < 2`, "引导居中");
    await checkCard(".tour-card");
    assert.equal(await read("document.querySelector('.tour-count').innerText"), `1 / ${hostTour.length}`);
    for (const selector of width >= 371 ? [".tour-title", ".tour-count"] : [".tour-count"]) {
      assert.equal(await read(`(() => {
        const range = document.createRange();
        range.selectNodeContents(document.querySelector('${selector}'));
        return new Set([...range.getClientRects()].map(r => r.top)).size;
      })()`), 1, selector);
    }
  }
  assert.deepEqual(await read(`(() => {
    const s = getComputedStyle(document.querySelector(".tour-foot .primary"));
    return [s.color, s.backgroundColor];
  })()`), ["rgb(255, 255, 255)", "rgb(0, 102, 204)"]);
  for (const [index, title] of hostTour.entries()) {
    await waitFor(send, `document.querySelector('.tour-count')?.innerText === '${index + 1} / ${hostTour.length}'`, title);
    assert.equal(await read("document.querySelector('.tour-title').innerText"), title);
    await checkCard(".tour-card");
    assert.ok(await read(`document.querySelector(".tour-foot").getBoundingClientRect().bottom <= innerHeight`));
    await click(".tour-foot .primary");
  }
  await waitFor(send, "!document.querySelector('.tour-card')", "完成引导");

  await resize(1280, 780);
  await click(".sb-acct");
  await click(".sb-menu-item[data-settings=host]");
  await checkCard(".app-dialog");
  await click("#vision > .hsf-hd");
  await click("#vision .hs-pp");
  await checkCard(".app-dialog-plain");
  await wait(".provider-options button");
  await escape();
  await waitFor(send, "!document.querySelector('.provider-options')", "关闭服务商列表");
  await click('.hs-in-dialog a[href="/permissions"]');
  await wait(".usx-card tbody button");
  assert.ok(await read("!document.querySelector('.hs-in-dialog')"));
  assert.equal(await read("document.querySelectorAll('.usx-card tbody button').length"), 1, "主机管理员不可编辑");
  assert.doesNotMatch(await read("document.querySelector('.usx-card').innerText"), /密码|注册|删除用户/);
  await click(".usx-card tbody button");
  await checkCard(".app-dialog");
  await resize(1024, 568);
  await checkCard(".app-dialog");
  await escape();
  await waitFor(send, "!document.querySelector('.permission-grid')", "关闭授权");
  await click(".usx-card tbody button");
  await wait(".permission-grid input");
  const option = name => `[...document.querySelectorAll(".permission-grid label")].find(e => e.innerText.trim() === "${name}").querySelector("input")`;
  await read(option("经营分析") + ".click()");
  await read(option("店铺看板") + ".click()");
  assert.ok(await read(option("经营分析") + ".checked"), "店铺权限需要经营分析");
  await read(option("经营分析") + ".click()");
  assert.ok(await read("!" + option("店铺看板") + ".checked"), "撤销经营分析同步撤销店铺");
  await click(".dialog-actions button.primary");
  await waitFor(send, "!document.querySelector('.permission-grid') && document.querySelector('.usx-card tbody tr:last-child .usx-perm')?.innerText === '任务台对话'", "保存并重读业务权限");

  await open("/image-translate");
  await click(".itx-newfolder");
  await wait(".confirm-input[type=text]:focus");
  await checkCard(".confirm-card");
  await escape();
  await waitFor(send, "!document.querySelector('.confirm-shell')", "取消输入");
  await open("/console&open=tools");
  await checkCard(".pop-dir.is-center");
  console.log("dialogs: ok");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
