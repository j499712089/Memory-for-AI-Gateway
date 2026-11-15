// OpenClaw 原生 Agent = 普通 Agent 节点：前端端到端回归（真实仪表板 + 真实后端扫描代码 + 临时数据）。
// 方式：无头 Chrome 打开真实仪表板，只把 /api/agent/local-sessions 换成用临时 OpenClaw 目录跑出来的真实扫描结果
// （tests/_openclaw_native_fixture.py），其余请求照常。点节点走的就是其它 Agent 同一条链路（点一下飞过去，再点一下看详情）。
// 运行：node tests/verify_openclaw_native_nodes.mjs [截图目录]
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';

const root = path.resolve(new URL('..', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const shots = process.argv[2] || path.join(root, '.scratch_oc', 'shots');
fs.mkdirSync(shots, { recursive: true });
const fx = path.join(os.tmpdir(), `oc_native_fx_${process.pid}.json`);
const r = spawnSync('python', ['-X', 'utf8', path.join(root, 'tests', '_openclaw_native_fixture.py'), fx], { encoding: 'utf8' });
if (r.status !== 0) { console.error(r.stdout, r.stderr); process.exit(2); }
console.log(r.stdout.trim());
const fixture = fs.readFileSync(fx);

const port = 9351, ud = path.join(root, '.scratch_oc', 'ud');
const ch = spawn('C:/Program Files/Google/Chrome/Application/chrome.exe', ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${ud}`,
  '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--window-size=1600,900', 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(res => setTimeout(res, ms));
let ws; for (let i = 0; i < 40; i++) { try { const l = await (await fetch(`http://127.0.0.1:${port}/json`)).json(); const p = l.find(x => x.type === 'page'); if (p) { ws = new WebSocket(p.webSocketDebuggerUrl); break; } } catch {} await sleep(250); }
await new Promise(res => ws.onopen = res);
let id = 0; const pend = new Map(); const errs = []; let intercepted = 0, overlayHits = 0;
const send = (method, params = {}) => new Promise(res => { const i = ++id; pend.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
ws.onmessage = async e => {
  const m = JSON.parse(e.data);
  if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); return; }
  if (m.method === 'Fetch.requestPaused') {
    const u = m.params.request.url;
    if (u.includes('/api/agent/openclaw-hierarchy')) overlayHits++;           // 不应再有人请求专用的层级接口
    if (u.includes('/api/agent/local-sessions')) {
      intercepted++;
      await send('Fetch.fulfillRequest', { requestId: m.params.requestId, responseCode: 200, responseHeaders: [{ name: 'Content-Type', value: 'application/json' }], body: fixture.toString('base64') });
    } else await send('Fetch.continueRequest', { requestId: m.params.requestId });
  }
  if (m.method === 'Runtime.exceptionThrown') errs.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
};
const ev = async x => (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true })).result?.result?.value;
const shot = async name => { const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(path.join(shots, name + '.png'), Buffer.from(s.result.data, 'base64')); console.log('shot', name); };
const click = async (x, y) => { for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1, buttons: type === 'mousePressed' ? 1 : 0 }); };

let fails = 0;
const check = (name, ok, detail = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '  -> ' + String(detail).slice(0, 300))); if (!ok) fails++; };

await send('Runtime.enable'); await send('Page.enable');
await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/agent/*' }] });
await send('Page.navigate', { url: 'http://127.0.0.1:8200/memory-gateway-dashboard.html' });
for (let i = 0; i < 60; i++) { await sleep(500); if (await ev(`document.readyState === 'complete' && !!document.querySelector('[data-view=ops]')`)) break; }
await ev(`document.querySelector('[data-view=ops]').click()`);
let hubs = [];
for (let i = 0; i < 60; i++) { await sleep(500); hubs = (await ev(`window.__opsProbe ? JSON.stringify(window.__opsProbe.hubs()) : '[]'`).then(JSON.parse)) || []; if (hubs.length >= 4 && hubs.every(h => h.x != null)) break; }
await sleep(2500);
hubs = JSON.parse(await ev(`JSON.stringify(window.__opsProbe.hubs())`));
const hid = hubs.map(h => h.id);
console.log('hubs:', hid.join(', '));
await shot('1-ops-overview');

check('1. 本机扫描结果被页面取走了（接口被替换过）', intercepted > 0, intercepted);
check('2. 原生 Agent 是普通 hub 节点：alpha / beta / 坏库 / 没动静（登记过）各一个', ['openclaw:alpha', 'openclaw:beta', 'openclaw:broken', 'openclaw:idle'].every(x => hid.includes(x)), hid);
check('3. 不再有合并的单个 openclaw 节点；Claude 节点照常在', !hid.includes('openclaw') && hid.includes('claude-code'), hid);
check('4. 没有专用覆盖层：页面里没有 oc3d / ocPanel，也没人请求 openclaw-hierarchy', await ev(`!document.querySelector('#oc3dWrap, #oc3dCanvas, #ocPanel, #oc3dBtn')`) && overlayHits === 0, overlayHits);
check('5. 没有 setCoreScale / coreScale 这种定向放大（太阳尺寸不被 OpenClaw 改）', await ev(`!(window.__opsProbe && 'coreScale' in window.__opsProbe)`));

const cvBox = JSON.parse(await ev(`(() => { const r = document.querySelector('#view-ops canvas').getBoundingClientRect(); return JSON.stringify({ l: r.left, t: r.top }); })()`));
const hubNow = async hubId => JSON.parse(await ev(`JSON.stringify(window.__opsProbe.hubs())`)).find(h => h.id === hubId);
const esc = async () => { await ev(`document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))`); await sleep(1800); };
// 其它 Agent 同一条链路 A：左栏 AGENT 集群里点这个 Agent → 单 agent 详情（列出它自己的会话）
async function openDetailOf(hubId) {
  await ev(`document.querySelector('[data-agent="${hubId}"]')?.click()`);
  for (let i = 0; i < 10; i++) { await sleep(400); if (await ev(`document.querySelector('#aeDetail')?.classList.contains('on')`)) return true; }
  return false;
}
const detailText = () => ev(`document.querySelector('#aeDetail')?.innerText || ''`);

let ok = await openDetailOf('openclaw:alpha');
let t = await detailText();
if (ok) await shot('2-alpha-detail');
check('6. 点 alpha：走现有单 Agent 详情，列出 alpha 自己的两段会话', ok && t.includes('阿尔法') && t.includes('阿尔法的另一段') && t.includes('同名会话'), t.slice(0, 200));
check('6b. alpha 详情里没有 beta 的内容', !/BETA|贝塔的/.test(t), t.slice(0, 200));
await esc();
ok = await openDetailOf('openclaw:beta');
t = await detailText();
if (ok) await shot('3-beta-detail');
check('7. 点 beta：列出 beta 自己的三段会话（同名会话也在），没有 alpha 的', ok && t.includes('贝塔的另一段') && t.includes('贝塔的第三段') && t.includes('同名会话') && !/阿尔法的另一段|ALPHA/.test(t), t.slice(0, 260));
await esc();
ok = await openDetailOf('openclaw:broken');
t = await detailText();
if (ok) await shot('4-broken-detail');
check('8. 坏库节点在、并如实写出读取失败（不是「没有这个 Agent」）', ok && /读取失败/.test(t) && /会话库读不开/.test(t), t.slice(0, 260));
await esc();
// 链路 B：画布上直接点节点——和其它 Agent 一样，第一下镜头飞过去，第二下进入拆解界面
for (let k = 0; k < 2; k++) { const h = await hubNow('openclaw:beta'); await click(cvBox.l + h.x, cvBox.t + h.y); await sleep(2600); }
const exploded = await ev(`document.querySelector('#view-ops')?.classList.contains('exploded')`);
await shot('5-beta-exploded');
check('9. 画布上点 beta 节点两下：和其它 Agent 一样进入拆解界面（没有跳到什么专用界面）', exploded === true, exploded);
await esc();

// 核心（记忆网关）的拆解视图：这里原来挂着 OpenClaw 的放大倍率，拿掉以后要还能正常展开
for (let k = 0; k < 2; k++) { const c = JSON.parse(await ev(`JSON.stringify(window.__opsProbe.core())`)); await click(cvBox.l + c.x, cvBox.t + c.y); await sleep(2600); }
check('10. 记忆网关核心照常能点开拆解（没有因为拿掉定向放大而坏）', await ev(`document.querySelector('#view-ops')?.classList.contains('exploded')`) === true);
await shot('6-core-exploded');
check('11. 页面没有脚本异常', errs.length === 0, errs.slice(0, 3).join(' | '));
console.log(fails ? `\nFAILED ${fails}` : '\nALL PASSED');
ch.kill(); fs.rmSync(fx, { force: true });
process.exit(fails ? 1 : 0);
