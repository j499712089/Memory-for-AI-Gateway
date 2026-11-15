// 上万张记忆的星系在概览里也要能显示、能点开卡片：用拦截的真实网关数据结构造 12000 张卡，
// 只验证读接口（写请求全部 abort），不改任何真实数据。
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
const APP = 'http://127.0.0.1:8200/';
const OUT = path.resolve(import.meta.dirname, '..', 'run', 'uni-scale');
fs.mkdirSync(OUT, { recursive: true });

// 用真实返回当模板，保证字段结构与线上一致
function bootstrapKey() {
  try {
    const t = fs.readFileSync('F:/memory_plus/gateway/BOOTSTRAP_CONFIG.txt', 'utf8');
    const m = t.match(/gw_[A-Za-z0-9_]+/);
    return m ? m[0] : '';
  } catch { return ''; }
}
const key = bootstrapKey();
let base = null;
if (key) {
  try {
    const res = await fetch(APP + 'api/memory/universe', { headers: { authorization: 'Bearer ' + key } });
    if (res.ok) base = await res.json();
  } catch { /* 网关没起也能跑：用内置最小结构 */ }
}
const TEAM = 12000;
const template = base && base.cards && base.cards[0] ? base.cards[0] : { id: 'seed', kind: 'fact', kind_name: '事实', title: '模板记忆', content: '模板内容', keywords: [], importance: 0, pinned: false, owner: null, team_id: null, modified: '2026-11-01T00:00:00Z' };
const teamId = 'team-scale-0001', cardId = 'idc_scale_0001';
const kinds = ['fact', 'decision', 'lesson', 'procedure', 'constraint', 'preference'];
const cards = Array.from({ length: TEAM }, (_, i) => Object.assign({}, template, {
  id: 'scale-' + String(i).padStart(5, '0'), kind: kinds[i % kinds.length], kind_name: kinds[i % kinds.length], title: `压力测试记忆 ${i}`, content: `第 ${i} 条用于验证上万卡星系能否在概览里正常渲染。`,
  owner: i === 0 ? cardId : null, team_id: teamId, modified: '2026-11-02T10:00:00Z', degree: 1,
}));
const links = Array.from({ length: 2400 }, (_, i) => ({ a: cards[i].id, b: cards[(i * 7919 + 13) % TEAM].id, kind: 'semantic', w: .5 }));
const payload = {
  kinds: (base && base.kinds) || { fact: '事实' },
  cards, links,
  identity_card_list: [{ id: cardId, name: '压力测试身份卡', team_id: teamId, team_name: '压力测试团队' }],
  identity_cards: { [cardId]: '压力测试身份卡' },
  teams: [{ id: teamId, name: '压力测试团队', slug: 'scale' }],
  model_state: (base && base.model_state) || {},
  built_at: new Date().toISOString(), ver: 'scale-test',
};

const probe = `<script>
window.__probe = () => { window.__drawInfo = window.__drawInfo || null;
  try {
    const U = Uni.U, panel = document.querySelector('#cardPanel');
    const arr = U.cards.filter(c => c._p && isFinite(c._p.x) && isFinite(c._p.y) && c._p.x >= 0 && c._p.x <= innerWidth && c._p.y >= 0 && c._p.y <= innerHeight);
    return {
      cards: U.cards.length, links: U.links.length, withP: arr.length, drawInfo: window.__engine ? window.__engine.inspect() : null,
      teamPlanet: window.__testTeamPlanet ? window.__testTeamPlanet() : null, userTeamBody: (() => { const b = U.gals.find(x => x.id === 'team-scale-0001'); return b && b._p ? { x: b._p.x, y: b._p.y, rr: b._p.rr, id: b.id, kind: b.kind } : null; })(),
      expanded: document.querySelector('.uv')?.classList.contains('exp') || false, expandedCluster: document.querySelector('#uvCrumbName')?.textContent || null, archiveListCount: document.querySelectorAll('#uvList .uv-row').length,
      loadingOverlay: getComputedStyle(document.querySelector('#skyMsg')).display !== 'none',
      engineReady: document.querySelector('#view-star')?.classList.contains('uni3d') || false,
      engineCanvas: !!document.querySelector('#view-star canvas.uni-gl'),
      noGL: U.noGL,
      glErrors: document.querySelector('#view-star')?.dataset || {},
      panelOpen: !!(panel && (document.body.classList.contains('dw-open') || getComputedStyle(panel).visibility === 'visible')),
      panelText: panel ? panel.innerText.replace(/\\s+/g, ' ').slice(0, 60) : '',
      sel: U.sel ? U.sel.id : null, frameMs: Math.round(U.ms || 0),
      samples: arr.filter(c => c._p.x > 90 && c._p.x < 1250 && c._p.y > 90 && c._p.y < 810).slice(0, 32).map(c => ({ id: c.id, x: Math.round(c._p.x), y: Math.round(c._p.y) })),
      posOf: id => { const c = U.byId.get(id); return c && c._p ? { x: Math.round(c._p.x), y: Math.round(c._p.y) } : null; },
      byIdSize: U.byId.size, hasFirst: arr.length ? U.byId.has(arr[0].id) : false,
      // _p 是「画布内」坐标，鼠标点击要用页面坐标：这里把 _p 换算成 client 坐标
      clientOf: id => {
        const c = U.byId.get(id); if (!c || !c._p) return null;
        const el = [...document.querySelectorAll('#view-star canvas')].find(x => x.getBoundingClientRect().width > 100);
        if (!el) return null; const r = el.getBoundingClientRect();
        return { x: Math.round(r.left + c._p.x), y: Math.round(r.top + c._p.y), l: Math.round(r.left), t: Math.round(r.top) };
      },
      // 打开的那颗离鼠标位置的真实像素距离：上万卡时星星会重叠，允许点到紧邻的那颗
      distOf: (id, cx, cy) => {
        const c = U.byId.get(id); if (!c || !c._p) return null;
        const el = [...document.querySelectorAll('#view-star canvas')].find(x => x.getBoundingClientRect().width > 100);
        if (!el) return null; const r = el.getBoundingClientRect();
        return Math.round(Math.hypot(r.left + c._p.x - cx, r.top + c._p.y - cy));
      },
    };
  } catch (e) { return { error: String(e) }; }
};
</script>`;

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH, args: ['--enable-unsafe-swiftshader'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const pageErrors = [], consoleErrors = [], blockedWrites = [];
page.on('pageerror', e => pageErrors.push(String(e)));
page.on('response', r => { if (r.status() === 404) console.log('404 ->', r.url().slice(0, 120)); });
page.on('console', m => { if (m.type() === 'error' || m.type() === 'warning') consoleErrors.push(`${m.type()}: ${m.text().slice(0, 240)}`); });
page.on('requestfailed', r => { if (!r.url().includes('/api/memory/vector/status')) consoleErrors.push(`requestfailed: ${r.url()} ${r.failure()?.errorText || ''}`); });

await page.route('**/*', async route => {
  const req = route.request();
  const url = req.url(), method = req.method();
  if (url.includes('/api/memory/universe')) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) });
  if (url.includes('/uni3d.js')) {
    const res = await route.fetch();
    const src = await res.text();
    const needle = 'return { setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc, controls, get focused() { return focusGid; } };';
    const replacement = 'return { setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc, controls, inspect: () => groups.map(G => ({ id: G.cl.id, nodes: G.cl.cards.length, active: G._visibleCount, stars: G.stars.geometry.drawRange.count, colorSamples: (() => { const a = G.stars.geometry.attributes.aColor.array, by = {}; for (let i = 0; i < Math.min(G.cl.cards.length, 6000); i++) { const k = G.cl.cards[i].kind; if (!by[k]) by[k] = { n: 0, rgb: [0,0,0] }; by[k].n++; by[k].rgb[0] += a[i*3]; by[k].rgb[1] += a[i*3+1]; by[k].rgb[2] += a[i*3+2]; } for (const v of Object.values(by)) v.rgb = v.rgb.map(x => +(x/v.n).toFixed(3)); return by; })(), edges: G.edges.length, drawnEdges: G.lines ? G.lines.geometry.drawRange.count / 2 : 0, body: G.cl.galObj.id })), get focused() { return focusGid; } };';
    assert.ok(src.includes(needle), 'engine API seam not found in served module');
    const headers = { ...res.headers() }; delete headers['content-length']; delete headers['content-encoding'];
    return route.fulfill({ status: res.status(), headers, body: src.replace(needle, replacement) });
  }
  // 记忆卡详情的溯源链：fixture 里没有，返回空对象即可（否则控制台会留一条 404）
  if (method === 'GET' && /\/api\/memory\/cards\/[^/]+$/.test(url)) return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  if (method !== 'GET' && method !== 'HEAD' && url.includes('/api/')) { blockedWrites.push(method + ' ' + url); return route.abort(); }
  if (req.resourceType() === 'document') {
    const res = await route.fetch();
    let html = (await res.text()).replace('</body>', probe + '</body>');
    const importNeedle = ".then(g => { G3 = g; $('#view-star').classList.add('uni3d'); resize(); if (loaded) push3(); })";
    assert.ok(html.includes(importNeedle), 'dashboard engine attachment seam not found');
    html = html.replace(importNeedle, ".then(g => { window.__engine = g; G3 = g; $('#view-star').classList.add('uni3d'); resize(); if (loaded) push3(); })");
    const renderNeedle = '  function render3(now) {';
    assert.ok(html.includes(renderNeedle), 'render3 test seam not found');
    html = html.replace('const tp = by.get(g) || [];', 'const tp = by.get(g) || [];');
    html = html.replace(renderNeedle, `  window.__testTeamPlanet = () => { const cl = CL.find(x => x.id === 'idc_scale_0001'); const b = cl && cl.body; return b && b._p ? { x: b._p.x, y: b._p.y, rr: b._p.rr, id: b.id, kind: b.kind, cluster: cl.id } : null; };\n  window.__testHit = (x, y) => { const h = hitTest(x, y), b = pickBody(x, y), d = b && b._p ? Math.hypot(b._p.x - x, b._p.y - y) : null; return { card: h.card && h.card.id, body: h.body && h.body.id, bodyDistance: d, bodyRadius: b && b._p && b._p.rr, gal: h.gal && h.gal.id, exp: EXP }; }; window.__testExpand = () => ({ exp: EXP, count: CL.find(x => x.id === 'idc_scale_0001')?.cards.length }); window.__testFreeze = () => { if (G3) G3.controls.autoRotate = false; }; window.__testCluster = () => CL.map(c => ({id:c.id,gal:c.gal,count:c.cards.length}));\n${renderNeedle}`);
    const headers = { ...res.headers() }; delete headers['content-length']; delete headers['content-encoding'];
    return route.fulfill({ status: res.status(), headers, body: html });
  }
  return route.continue();
});

const t0 = Date.now();
await page.goto(APP, { waitUntil: 'domcontentloaded', timeout: 90000 });
await page.waitForFunction(() => typeof Uni !== 'undefined' && Uni.U, null, { timeout: 90000 });
await page.evaluate(() => {
  document.querySelector('[data-view="star"]')?.click();
  document.querySelector('#modeSeg button[data-mode="uni"]')?.click();
});
const tStar = Date.now();
await page.waitForFunction(() => window.__probe && window.__probe().engineCanvas && window.__probe().drawInfo?.length, null, { timeout: 90000 });
try { await page.waitForFunction(() => { const p = window.__probe(); return p.drawInfo?.some(g => g.nodes >= 3000 && g.active === 3000) && p.withP >= 3000 && p.withP <= 6000; }, null, { timeout: 90000 }); } catch (error) { console.log('overview cap readiness diagnostic', JSON.stringify(await page.evaluate(() => window.__probe()))); throw error; }
const firstFrameMs = Date.now() - tStar;
const st = await page.evaluate(() => window.__probe());
console.log('12000 卡：切到宇宙后', firstFrameMs, 'ms 出第一帧；', JSON.stringify({ cards: st.cards, links: st.links, withP: st.withP, expanded: st.expanded, engineReady: st.engineReady, engineCanvas: st.engineCanvas, noGL: st.noGL, drawInfo: st.drawInfo, frameMs: st.frameMs, byIdSize: st.byIdSize, hasFirst: st.hasFirst }), 'console=', JSON.stringify(consoleErrors));
assert.equal(st.cards, TEAM, '没有加载到 12000 张卡');
assert.equal(st.links, 2400, '链接fixture意外丢失');
const overviewGroups = st.drawInfo || [];
assert.ok(st.withP >= 3000 && st.withP <= 6000, '多星云概览投影数量异常：' + st.withP);
assert.ok(overviewGroups.filter(g => g.nodes > 0).every(g => g.active === Math.min(g.nodes, 3000) && g.stars === g.active), '概览必须对每个星云独立限制3000节点：' + JSON.stringify(overviewGroups));
assert.ok(firstFrameMs < 25000, '上万卡时首帧太慢：' + firstFrameMs + 'ms');
await page.screenshot({ path: path.join(OUT, 'overview-12000.png') });
console.log('Mixed-kind overview screenshot captured for palette review.');

// 点击团队星球中心进入单独视图；星球中心优先于覆盖其上的记忆点
const canvasRect = await page.evaluate(() => { const c = [...document.querySelectorAll('#view-star canvas')].find(x => x.getBoundingClientRect().width > 100); const r = c.getBoundingClientRect(); return { left: r.left, top: r.top }; });
const teamHit = await page.evaluate(() => { const b = Uni.U.gals.find(x => x.id === 'team-scale-0001'); const h = window.__testHit(b._p.x, b._p.y); return { point: { x: b._p.x, y: b._p.y, id: b.id }, hit: h }; });
assert.ok(teamHit.point, '未找到团队天体投影');
assert.equal(teamHit.hit.card, null, '团队星球中心不能误选记忆卡');
assert.equal(teamHit.hit.body, 'team-scale-0001', '中心必须命中团队天体：' + JSON.stringify(teamHit));
console.log('团队星球点击诊断', JSON.stringify(teamHit));
await page.evaluate(() => window.__testFreeze());
await page.waitForTimeout(250);
await page.evaluate(() => { const b = Uni.U.gals.find(x => x.id === 'team-scale-0001'); const r = document.querySelector('#view-star canvas').getBoundingClientRect(); window.__testStableTarget = { x: r.left + b._p.x, y: r.top + b._p.y }; });
await page.mouse.click((await page.evaluate(() => window.__testStableTarget.x)), (await page.evaluate(() => window.__testStableTarget.y)));
await page.waitForFunction(() => window.__probe && window.__probe().expanded, null, { timeout: 30000 });
assert.equal(await page.evaluate(() => window.__probe().expandedCluster), '压力测试团队 · 团队公共', 'body click must expand the matching team-public archive');
await page.waitForTimeout(250);
await page.waitForFunction(n => window.__probe().withP === n, TEAM, { timeout: 30000 });
const detailState = await page.evaluate(() => window.__probe());
assert.equal(detailState.expanded, true, '团队档案没有进入展开视图');
assert.equal(detailState.withP, TEAM, '展开同一团队后没有恢复全部记忆点投影');
assert.ok(detailState.drawInfo.some(g => g.id === 'team-scale-0001:pub' && g.nodes === TEAM - 1 && g.active === TEAM - 1 && g.stars === TEAM - 1), '团队公共档案展开后GPU仍被截断：' + JSON.stringify(detailState.drawInfo));
await page.screenshot({ path: path.join(OUT, 'expanded-12000.png') });
const mixSample = await page.evaluate(() => ({ kindCounts: Object.fromEntries(['fact','decision','lesson','procedure','constraint','preference'].map(k => [k, window.__probe ? Uni.U.cards.filter(c => c.kind === k).length : 0])), screen: document.querySelector('#view-star canvas.uni-gl')?.getBoundingClientRect().toJSON() }));
console.log('Six-kind fixture composition', JSON.stringify(mixSample));
assert.deepEqual(Object.values(mixSample.kindCounts), Array(6).fill(2000), 'fixture needs six equal memory kinds');

// 等镜头停稳后点一颗记忆星，应打开记忆卡
await page.waitForTimeout(3800);
await page.evaluate(() => window.__testFreeze());
const candidates = await page.evaluate(() => window.__probe().samples.map(q => q.id));
console.log('Expanded clickable samples', JSON.stringify(await page.evaluate(() => window.__probe().samples.slice(0, 12))));
assert.ok(candidates.length, '屏幕内没有可点的记忆星');
let opened = null, hovered = null;
for (const id of candidates.slice(0, 6)) {
  const p0 = await page.evaluate(i => window.__probe().clientOf(i), id);
  if (!p0) continue;
  await page.mouse.move(p0.x, p0.y);
  await page.waitForTimeout(150);
  const p1 = await page.evaluate(i => window.__probe().clientOf(i), id);
  if (!p1 || false) continue;
  const top = await page.evaluate(([x, y]) => { const el = document.elementFromPoint(x, y); return el ? (el.tagName + '.' + el.className).slice(0, 60) : 'none'; }, [p1.x, p1.y]);
   const hit = await page.evaluate(([x, y, l, t]) => window.__testHit(x - l, y - t), [p1.x, p1.y, p1.l, p1.t]);
  const hov = await page.evaluate(() => { const t = document.querySelector('#tip'); return { vis: !!t && t.style.display === 'block', text: t ? t.innerText.replace(/\s+/g, ' ').slice(0, 46) : '' }; });
  hovered = hovered || hov;
  await page.mouse.down(); await page.waitForTimeout(60); await page.mouse.up();
  await page.waitForTimeout(800);
  const post = await page.evaluate(() => window.__probe());
  const off = post.panelOpen ? await page.evaluate(([i, x, y]) => window.__probe().distOf(i, x, y), [post.sel, p1.x, p1.y]) : null;
  console.log('点击', id, '@', p1.x + ',' + p1.y, '顶层元素=', top, 'hit=', JSON.stringify(hit), '悬停提示=', hov.vis ? hov.text : '无', '→ sel=', post.sel, 'panelOpen=', post.panelOpen, '打开卡片离鼠标=', off, 'px');
  if (post.panelOpen) { opened = { id, post, off }; break; }
}
assert.ok(opened, '概览里点击记忆星没有打开记忆卡面板');
assert.ok(opened.post.sel && opened.post.sel.startsWith('scale-'), '打开的不是一条记忆卡：' + opened.post.sel);
assert.ok(opened.off != null && opened.off <= 32, '打开的记忆卡离点击位置太远（点错星）：' + opened.off + 'px');
assert.ok(hovered && hovered.vis, '鼠标悬停在记忆星上没有出现提示框（说明没点中星星）');
console.log('悬停提示：', hovered.text);
console.log('打开的记忆卡：', opened.post.panelText);
await page.screenshot({ path: path.join(OUT, 'overview-12000-card-open.png') });

assert.deepEqual(blockedWrites, [], '有写请求被拦下：' + JSON.stringify(blockedWrites.slice(0, 3)));
assert.deepEqual(pageErrors, [], '页面报错：' + JSON.stringify(pageErrors.slice(0, 3)));
const realConsole = consoleErrors.filter(t => !/Remotion|acknowledgeRemotionLicense|WebGL|swiftshader/i.test(t));
assert.deepEqual(realConsole, [], '控制台报错：' + JSON.stringify(realConsole.slice(0, 3)));

await browser.close();
console.log('Universe scale OK: 12000 张记忆在概览里渲染并可点开卡片；截图在 run/uni-scale');










