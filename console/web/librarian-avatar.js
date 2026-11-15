// Procedural librarian apparition. No RAF, image assets, or extraction commands.
// update(time, dt) takes seconds. style: 'ops' | 'universe'.
const POLL_MS = 5000, STALE_MS = 12000;
const subscribers = new Set();
let pollTimer = null, flight = null, cached = null;
const visible = () => typeof document !== 'undefined' && document.visibilityState === 'visible';
function broadcast(state) { cached = state; for (const fn of subscribers) fn(state); }
function stopFlight() { if (flight) { flight.abort(); flight = null; } }
function statusHeaders() {
  let key = '';
  // The existing dashboard owns authentication (including bootstrap/admin mode).
  try { if (typeof authKey === 'function') key = authKey(); else key = localStorage.getItem('mgw.apiKey') || ''; } catch (_) { /* private browsing */ }
  return key ? { Authorization: 'Bearer ' + key } : {};
}
async function poll() {
  if (!visible() || !subscribers.size || flight) return;
  const controller = new AbortController(); flight = controller;
  const timeout = setTimeout(() => controller.abort(), 4500);
  try {
    const response = await fetch('/api/memory/vector/status', { method: 'GET', headers: statusHeaders(), signal: controller.signal, cache: 'no-store' });
    if (!response.ok) throw new Error('status ' + response.status);
    const data = await response.json();
    if (!data || !data.librarian || typeof data.librarian.running !== 'boolean') throw new Error('invalid librarian status');
    if (flight === controller && visible() && subscribers.size) broadcast({ ...data.librarian, receivedAt: Date.now(), valid: true });
  } catch (_) {
    if (flight === controller && subscribers.size) broadcast({ running: false, valid: false, receivedAt: Date.now() });
  } finally { clearTimeout(timeout); if (flight === controller) flight = null; }
}
function onVisibility() {
  if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; }
  stopFlight();
  broadcast({ running: false, valid: false, receivedAt: Date.now() });
  if (visible() && subscribers.size) { void poll(); pollTimer = setInterval(poll, POLL_MS); }
}
function subscribe(fn) {
  subscribers.add(fn);
  if (cached && Date.now() - cached.receivedAt < STALE_MS && visible()) fn(cached);
  if (subscribers.size === 1) { document.addEventListener('visibilitychange', onVisibility); onVisibility(); }
  return () => {
    subscribers.delete(fn);
    if (!subscribers.size) {
      if (pollTimer !== null) clearInterval(pollTimer);
      pollTimer = null; stopFlight(); cached = null;
      document.removeEventListener('visibilitychange', onVisibility);
    }
  };
}

/**
 * 记忆管理员：不再在场景里画人形。只保留状态订阅（同一条 running 信号），
 * update(time, dt) 把运行状态平滑成 group.userData.librarianLevel（0..1），
 * 由 uni3d.js 读取后驱动中央星系的呼吸（散开 / 加速自转）。
 * setState 接受 {running, phase, done, total, valid?, receivedAt?} 或完整 {librarian:{...}} 载荷。
 * 对外接口（createLibrarianAvatar 的参数与返回的 group / setState / update / dispose）保持不变。
 */
export function createLibrarianAvatar({ THREE, scene, style = 'universe' }) {
  const group = new THREE.Group(); group.name = 'librarian-avatar'; group.visible = false;
  let dead = false, level = 0, state = { running: false, valid: false, receivedAt: 0 };
  function setState(next) {
    if (dead) return;
    const data = next?.librarian || next || {};
    state = { running: data.running === true, phase: String(data.phase || ''), done: Math.max(0, Number(data.done) || 0), total: Math.max(0, Number(data.total) || 0), valid: data.valid !== false, receivedAt: Number.isFinite(data.receivedAt) ? data.receivedAt : Date.now() };
    group.userData.librarian = { ...state };
  }
  const unsubscribe = subscribe(setState);
  function update(time, dt) {
    if (dead) return;
    const fresh = visible() && state.valid && Date.now() - state.receivedAt < STALE_MS;
    const active = fresh && state.running, target = active ? 1 : 0;
    const step = Number.isFinite(dt) ? Math.max(0, Math.min(.25, dt)) : 1 / 60;
    level += (target - level) * (1 - Math.exp(-step * (active ? 1.6 : .72)));
    if (level < .005 && !active) level = 0;
    group.userData.librarianLevel = level;
    group.userData.librarianOpacity = level;
  }
  function dispose() {
    if (dead) return; dead = true; unsubscribe();
    scene?.remove?.(group);
  }
  return { group, setState, update, dispose };
}
