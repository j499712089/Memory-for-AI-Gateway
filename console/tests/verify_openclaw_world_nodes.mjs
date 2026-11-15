// 离线（不开浏览器）：真实的 buildWorld 在沙盒里跑——OpenClaw 原生 Agent（id = openclaw:<原生 id>）是各自独立的普通 hub，同名会话不串。
import fs from 'node:fs'; import vm from 'node:vm'; import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../web/memory-gateway-dashboard.html', import.meta.url), 'utf8');
const gs = html.indexOf('  const ROUTE_OF ='), ge = html.indexOf('  const rgbOf =', gs), ws = html.indexOf('  function buildWorld()'), we = html.indexOf('  const qp =', ws);
const ctx = vm.createContext({ S: { d: null, gw: new Set(), channels: [] }, G: null, COL: { openclaw: '#E397B8', dsh: '#8391E2' }, performance: { now: () => 100 } });
vm.runInContext(html.slice(gs, ge) + html.slice(ws, we), ctx);
ctx.S.d = { agents: [
  { id: 'dsh', installed: true, sessions: 2 },
  { id: 'openclaw:alpha', installed: true, sessions: 1 },
  { id: 'openclaw:beta', installed: true, sessions: 1 },
  { id: 'openclaw:idle', installed: true, sessions: 0, configured: true },
  { id: 'openclaw:idle2', installed: true, sessions: 0 },
  { id: 'openclaw:bad', installed: true, sessions: 0, read_status: 'error', read_errors: ['sqlite_read_error'] },
], sessions: [
  { agent: 'dsh', sid: 'x', state: 'idle', age_s: 1 }, { agent: 'dsh', sid: 'y', state: 'idle', age_s: 2 },
  { agent: 'openclaw:alpha', sid: 'shared', state: 'idle', age_s: 1 }, { agent: 'openclaw:beta', sid: 'shared', state: 'idle', age_s: 2 }] };
vm.runInContext('buildWorld()', ctx);
const w = ctx.S.world;
assert.deepEqual(Array.from(w.hubs, h => h.id), ['hub:dsh', 'hub:openclaw:alpha', 'hub:openclaw:beta', 'hub:openclaw:idle', 'hub:openclaw:bad']);
assert.deepEqual(Array.from(w.sess, o => o.id).sort(), ['dsh:x', 'dsh:y', 'openclaw:alpha:shared', 'openclaw:beta:shared']);
assert.equal(w.hubs.find(h => h.id === 'hub:openclaw:alpha').col, '#E397B8');
assert.equal(w.sess.find(o => o.id === 'openclaw:alpha:shared').hub.a.id, 'openclaw:alpha');
assert.equal(w.sess.find(o => o.id === 'openclaw:beta:shared').hub.a.id, 'openclaw:beta');
console.log('buildWorld sandbox OK: native agents are separate hubs, same-named sessions stay on their own hub, idle unconfigured native not drawn, errored/configured drawn');
