/** Read-only event terminal. The caller owns polling and the animation clock. */
let terminalSerial = 0;
const HISTORY_LIMIT = 20;
const SCAN_LIMIT = 512;
const QUEUE_LIMIT = 48;
const ROW_LIMIT = 60;
const SEEN_LIMIT = 4096;
const TEXT_LIMIT = 8000;

function text(value) { return typeof value === 'string' ? value : value == null ? '' : String(value); }
const signatureCache = new WeakMap();
function signature(event) {
  if (!event || typeof event !== 'object') return '';
  const source = text(event.text);
  const cached = signatureCache.get(event);
  if (cached && cached.source === source && cached.at === event.at && cached.kind === event.kind && cached.agent === event.agent && cached.sid === event.sid) return cached.key;
  let hash = 2166136261;
  for (let i = 0; i < source.length; i++) hash = Math.imul(hash ^ source.charCodeAt(i), 16777619);
  const key = JSON.stringify([event.at, event.kind, event.agent, event.sid, source.length, hash >>> 0]);
  signatureCache.set(event, { source, at: event.at, kind: event.kind, agent: event.agent, sid: event.sid, key });
  return key;
}
function timestamp(at) {
  if (at == null || at === '') return null;
  const value = typeof at === 'number' ? (at < 1e11 ? at * 1000 : at) : at;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}
function displayTime(at) {
  const date = timestamp(at);
  return date ? date.toLocaleTimeString('zh-CN', { hour12: false }) : '时间未知';
}
function extract(event) {
  if (!event || typeof event !== 'object') return null;
  const source = text(event.text);
  let content = '';
  let type = '';
  if (event.kind === 'tool') {
    // Backend briefs have the form "tool_name · real argument". Exclude
    // conversation/search/agent bookkeeping rather than inventing commands.
    const name = source.split(/[·\n]/, 1)[0].trim();
    const operation = name.split(/[.:/]/).pop().toLowerCase();
    if (!/^(?:bash|shell|pwsh|powershell|terminal|exec|exec_command|run_command|execute_command|command|cmd|read|read_file|readfile|write|write_file|writefile|edit|edit_file|editfile|multiedit|multi_edit|apply_patch|patch|patch_file|replace|replace_in_file|str_replace|str_replace_editor|notebookedit|notebook_edit|glob|grep|list_directory|list_dir|ls|cat|sed|rg|run_officejs)$/.test(operation)) return null;
    // A bare tool name proves invocation, but does not disclose a command or file.
    if (source.trim() === name || !source.trim()) return null;
    content = source;
    type = 'TOOL';
  } else if (event.kind === 'reply') {
    const blocks = [];
    const fence = /(?:^|\n)[ \t]*(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)(?:\n[ \t]*\1[ \t]*(?=\n|$))/g;
    let match;
    while ((match = fence.exec(source)) && blocks.length < 8) {
      if (match[3].trim()) blocks.push((match[2].trim() ? '[' + match[2].trim() + ']\n' : '') + match[3]);
    }
    if (!blocks.length) return null;
    content = blocks.join('\n\n');
    type = 'CODE';
  } else return null;
  const truncated = content.length > TEXT_LIMIT;
  return { at: event.at, agent: text(event.agent || event.sid || '未标识代理').slice(0, 100), type,
    content: content.slice(0, TEXT_LIMIT) + (truncated ? '\n… [内容已截断]' : '') };
}

function memoryField(value, limit = 240) {
  return typeof value === 'string' ? value.replace(/[\u0000-\u001f\u007f]/g, ' ').slice(0, limit) : '';
}
function memoryEntry(event) {
  if (!event || typeof event !== 'object' || Array.isArray(event)) return null;
  const id = memoryField(event.event_id, 160);
  if (!id) return null; // Stable backend identity is required; never infer one from prose.
  const status = memoryField(event.status, 40) || 'unknown';
  const namespace = memoryField(event.namespace, 40) || 'unknown';
  const stage = memoryField(event.stage, 80) || 'unknown';
  const actor = memoryField(event.actor, 100) || '未标识执行者';
  const label = memoryField(event.label, 120) || '记忆事件';
  const summary = memoryField(event.summary, 1200);
  const team = memoryField(event.team_id, 160) || '归属未知';
  return { key: 'memory:' + JSON.stringify([id, status]), at: event.at, agent: actor, type: 'MEMORY',
    content: '[' + namespace + ' / ' + stage + '] ' + label + ' · ' + status + '\n团队：' + team + (summary ? '\n' + summary : '') };
}

export function createOpsTerminal({ host } = {}) {
  if (!host || typeof host.appendChild !== 'function' || !host.ownerDocument) {
    throw new TypeError('createOpsTerminal requires a DOM host');
  }
  const doc = host.ownerDocument;
  const win = doc.defaultView;
  const id = 'ops-terminal-' + (++terminalSerial);
  const style = doc.createElement('style');
  style.id = id + '-style';
  style.textContent = `
#${id}{position:absolute;top:58px;right:374px;width:min(320px,calc(100% - 406px));height:142px;z-index:4;display:flex;flex-direction:column;box-sizing:border-box;overflow:hidden;border:1px solid rgba(111,190,207,.27);border-radius:10px;background:linear-gradient(110deg,rgba(9,20,29,.93),rgba(13,23,34,.84));backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);box-shadow:0 12px 32px rgba(0,8,15,.24),inset 0 1px rgba(193,223,231,.06);color:#c6d7dd;font:11px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;pointer-events:auto;contain:layout style paint}
#${id} *{box-sizing:border-box}#${id} header{display:flex;align-items:center;gap:9px;min-height:30px;padding:0 12px;border-bottom:1px solid rgba(137,178,194,.12);user-select:none}#${id} .ops-term-dots{display:flex;gap:5px}#${id} .ops-term-dots i{display:block;width:5px;height:5px;border-radius:50%;background:#73b8c7}#${id} .ops-term-dots i:nth-child(2){background:#789bb8}#${id} .ops-term-dots i:nth-child(3){background:#c6ab72}#${id} .ops-term-title{font-size:10px;letter-spacing:.15em;color:#abc6cf}#${id} .ops-term-badge{margin-left:auto;font-size:9px;letter-spacing:.12em;color:#83c6d1}#${id}[data-mode=history] .ops-term-badge{color:#c6ab72}#${id}[data-error=true] .ops-term-badge{color:#dfa294}#${id} button{border:0;background:transparent;color:#a8c0ca;font:inherit;cursor:pointer;padding:3px 7px;border-radius:3px}#${id} button:hover{background:rgba(112,180,201,.12);color:#e0edf0}#${id} button:active{transform:scale(.98)}#${id} button:focus-visible{outline:2px solid #83c6d1;outline-offset:1px}#${id} .ops-term-log{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;scrollbar-width:thin;scrollbar-color:#35505e transparent;padding:5px 12px 7px}#${id} .ops-term-row{margin:0 0 7px}#${id} .ops-term-meta{color:#758f9e;font-size:9px;white-space:pre-wrap;overflow-wrap:anywhere}#${id} .ops-term-row[data-history=true] .ops-term-meta{color:#b39d72}#${id} pre{margin:1px 0 0;white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;color:#c6dde3}#${id} .ops-term-empty{color:#6f8796;padding:8px 0}#${id} footer{display:flex;align-items:center;gap:7px;min-height:24px;padding:0 12px;border-top:1px solid rgba(137,178,194,.1);font-size:9px;color:#879da9;white-space:nowrap;overflow:hidden}#${id} .ops-term-status{overflow:hidden;text-overflow:ellipsis}#${id} .ops-term-cursor{color:#c6ab72;flex-shrink:0}#${id}[data-collapsed=true]{height:31px}#${id}[data-collapsed=true] .ops-term-log,#${id}[data-collapsed=true] footer{display:none}#view-ops.detail-open #${id},body.ops-imm #${id}{display:none!important}
/* Keep the terminal inside the central viewport, never over either sidebar. */
#${id}{top:var(--ops-header-bottom,58px);right:374px;left:auto;bottom:auto;width:min(360px,calc(100% - 406px));height:188px;margin:0;border:0;border-radius:0;background:transparent;backdrop-filter:none;-webkit-backdrop-filter:none;box-shadow:none;z-index:1;pointer-events:none;color:#a6d8de}
@media(max-width:1500px){#${id}{display:none!important}}
#view-ops.hide-r #${id}{right:18px}
 #view-ops.detail-open #${id},body.ops-imm #${id}{display:none}

@media(max-width:900px){#${id}{display:none}}
#${id} header{min-height:20px;border:0;padding:0 10px;opacity:.48;gap:0}
#${id} .ops-term-title,#${id} .ops-term-dots{display:none}
#${id} .ops-term-badge{font-size:8px;letter-spacing:0}
#${id} .ops-term-log{padding:4px 10px;scrollbar-width:none;pointer-events:auto;background:transparent;mask-image:linear-gradient(to bottom,transparent,#000 12%,#000 94%,transparent)}
#${id} .ops-term-log::-webkit-scrollbar{display:none}
#${id} pre{color:#acdce3;text-shadow:0 0 6px rgba(100,221,240,.35),0 1px 3px #000;font-size:11px;line-height:1.65}
#${id} .ops-term-meta{opacity:.5;font-size:8px;letter-spacing:0}
#${id} footer{border:0;min-height:18px;padding:0 10px;opacity:.45;font-size:8px;background:transparent}
@media(max-width:600px){#${id}{display:none}}
@media(prefers-reduced-motion:reduce){#${id} *,#${id}{scroll-behavior:auto;transition:none;animation:none}}
`;
  (doc.head || host).appendChild(style);
  const make = (tag, className, value) => {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (value != null) node.textContent = value;
    return node;
  };
  const panel = make('section');
  panel.id = id;
  panel.setAttribute('aria-label', '真实操作终端');
  panel.dataset.mode = 'live';
  const header = make('header');
  const dots = make('span', 'ops-term-dots');
  dots.setAttribute('aria-hidden', 'true');
  for (let i = 0; i < 3; i++) dots.appendChild(make('i'));
  const title = make('span', 'ops-term-title', 'OPS / TERMINAL');
  const badge = make('span', 'ops-term-badge', 'LIVE');
  badge.title = 'LIVE 表示新事件展示模式，不代表已验证后端连接';
  const button = make('button', '', '−');
  button.type = 'button';
  button.setAttribute('aria-expanded', 'true');
  button.setAttribute('aria-label', '折叠真实操作终端');
  const log = make('div', 'ops-term-log');
  log.id = id + '-log';
  log.tabIndex = 0;
  log.setAttribute('role', 'log');
  log.setAttribute('aria-label', '真实工具操作、回复代码与记忆流水');
  // Announce completed entries, not every typewriter character.
  log.setAttribute('aria-live', 'off');
  button.setAttribute('aria-controls', log.id);
  const empty = make('div', 'ops-term-empty', '等候真实工具命令、文件操作或回复代码…');
  log.appendChild(empty);
  const footer = make('footer');
  const cursor = make('span', 'ops-term-cursor', '▌');
  cursor.setAttribute('aria-hidden', 'true');
  const status = make('span', 'ops-term-status', '等候真实事件 · 连接状态未提供');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  header.append(badge);
  footer.append(cursor, status);
  panel.append(header, log, footer);
  host.appendChild(panel);

  const media = win && typeof win.matchMedia === 'function' ? win.matchMedia('(prefers-reduced-motion: reduce)') : null;
  let reduced = Boolean(media && media.matches);
  const onMotion = event => { reduced = event.matches; };
  if (media && media.addEventListener) media.addEventListener('change', onMotion);
  else if (media && media.addListener) media.addListener(onMotion);
  // Only the terminal consumes pointer gestures; no overlay is installed.
  const stop = event => event.stopPropagation();
  const gestures = ['pointerdown', 'pointerup', 'click', 'dblclick', 'wheel', 'touchstart', 'touchmove'];
  for (const name of gestures) panel.addEventListener(name, stop);
  let disposed = false, collapsed = false, initialized = false, memoryInitialized = false;
  let previousEvents = null, previousLength = -1, previousTail = '', previousHead = '';
  let lastNow = null, credit = 0, current = null, dropped = 0, hadLive = false;
  const queue = [], rows = [], seen = new Set();
  function remember(key) {
    seen.add(key);
    if (seen.size > SEEN_LIMIT) seen.delete(seen.values().next().value);
  }
  function setText(node, value) { if (node.textContent !== value) node.textContent = value; }
  function mode(history) {
    panel.dataset.mode = history ? 'history' : 'live';
    setText(badge, history ? 'HISTORY' : 'LIVE');
  }
  function append(entry, history, complete) {
    if (empty.parentNode) empty.remove();
    const nearEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 36;
    const row = make('div', 'ops-term-row');
    row.dataset.history = String(history);
    const meta = make('div', 'ops-term-meta', displayTime(entry.at) + ' · ' + entry.agent + ' · ' + entry.type + (history ? ' · HISTORY / 历史' : ' · LIVE / 新事件'));
    if (entry.at != null) meta.title = text(entry.at);
    const code = make('pre', '', complete ? entry.content : '');
    row.append(meta, code);
    log.appendChild(row);
    rows.push(row);
    while (rows.length > ROW_LIMIT) rows.shift().remove();
    if (nearEnd) log.scrollTop = log.scrollHeight;
    return { entry, code, chars: complete ? null : Array.from(entry.content), position: 0 };
  }
  function ingest(events) {
    if (!Array.isArray(events)) return;
    const list = events;
    const head = list.length ? signature(list[0] || {}) : '';
    const tail = list.length ? signature(list[list.length - 1] || {}) : '';
    if (initialized && list === previousEvents && list.length === previousLength && tail === previousTail && head === previousHead) return;
    previousEvents = list; previousLength = list.length; previousTail = tail; previousHead = head;
    const fresh = [];
    for (let i = Math.max(0, list.length - SCAN_LIMIT); i < list.length; i++) {
      const event = list[i];
      if (!event || typeof event !== 'object') continue;
      const key = signature(event);
      if (seen.has(key)) continue;
      remember(key);
      const entry = extract(event);
      if (entry) fresh.push(entry);
    }
    fresh.sort((a, b) => (timestamp(a.at)?.getTime() || 0) - (timestamp(b.at)?.getTime() || 0));
    if (!initialized) {
      initialized = true;
      for (const entry of fresh.slice(-HISTORY_LIMIT)) append(entry, true, true);
      if (fresh.length) mode(true);
      return;
    }
    if (fresh.length) {
      hadLive = true;
      mode(false);
      queue.push(...fresh);
      if (queue.length > QUEUE_LIMIT) dropped += queue.splice(0, queue.length - QUEUE_LIMIT).length;
    }
  }
  function ingestMemory(input) {
    // Accept the event array or the endpoint snapshot envelope.
    const list = Array.isArray(input) ? input : input && Array.isArray(input.events) ? input.events : null;
    if (!list) return; // Missing/failed source does not consume the initial history baseline.
    const fresh = [];
    for (let i = Math.max(0, list.length - SCAN_LIMIT); i < list.length; i++) {
      const entry = memoryEntry(list[i]);
      if (!entry || seen.has(entry.key)) continue;
      remember(entry.key);
      fresh.push(entry);
    }
    fresh.sort((a, b) => (timestamp(a.at)?.getTime() || 0) - (timestamp(b.at)?.getTime() || 0));
    if (!memoryInitialized) {
      memoryInitialized = true;
      for (const entry of fresh.slice(-HISTORY_LIMIT)) append(entry, true, true);
      if (fresh.length && !hadLive) mode(true);
    } else if (fresh.length) {
      hadLive = true;
      mode(false);
      queue.push(...fresh);
      if (queue.length > QUEUE_LIMIT) dropped += queue.splice(0, queue.length - QUEUE_LIMIT).length;
    }
  }
  function toggle() {
    if (disposed) return;
    collapsed = !collapsed;
    panel.dataset.collapsed = String(collapsed);
    button.setAttribute('aria-expanded', String(!collapsed));
    button.setAttribute('aria-label', collapsed ? '展开真实操作终端' : '折叠真实操作终端');
    setText(button, collapsed ? '+' : '−');
    if (!collapsed) log.scrollTop = log.scrollHeight;
    return !collapsed;
  }
  const onClick = event => { event.stopPropagation(); toggle(); };
  button.addEventListener('click', onClick);

  function update({ events, memoryEvents, agents, error, now } = {}) {
    if (disposed) return;
    const clock = Number.isFinite(now) ? now : lastNow == null ? 0 : lastNow;
    const delta = lastNow == null || clock < lastNow ? 0 : Math.min(250, clock - lastNow);
    lastNow = clock;
    ingest(events);
    ingestMemory(memoryEvents);
    const wasFollowing = log.scrollHeight - log.scrollTop - log.clientHeight < 36;
    if (current || queue.length) {
      credit = Math.min(800, credit + delta * .11);
      if (!current) { current = append(queue.shift(), false, false); credit = Math.max(1, credit); }
      let remaining = reduced ? QUEUE_LIMIT + 1 : 12;
      while (current && remaining-- > 0) {
        const count = reduced ? current.chars.length : Math.floor(credit);
        if (!count) break;
        const next = Math.min(current.chars.length, current.position + count);
        if (!reduced) credit -= next - current.position;
        current.position = next;
        setText(current.code, current.chars.slice(0, next).join(''));
        if (next < current.chars.length) break;
        current = queue.length ? append(queue.shift(), false, false) : null;
      }
      if (wasFollowing) log.scrollTop = log.scrollHeight;
    } else credit = 0;
    const errorText = error ? text(error.message || error).slice(0, 250) : '';
    panel.dataset.error = String(Boolean(errorText));
    let connection = '连接状态未提供';
    if (agents && !Array.isArray(agents) && typeof agents.connected === 'boolean') connection = agents.connected ? '事件源报告已连接' : '事件源报告已断开';
    const count = Array.isArray(agents) ? agents.length : null;
    const phase = current || queue.length ? '逐字展示真实事件 · 待展示 ' + (queue.length + (current ? 1 : 0)) : rows.length && !hadLive ? '历史快照 · 等候真实新事件' : '等候真实新事件';
    const label = errorText ? '事件源错误：' + errorText : phase + ' · ' + connection + (count == null ? '' : ' · ' + count + ' 个代理');
    setText(status, label + (dropped ? ' · 队列已略过 ' + dropped + ' 条旧事件' : ''));
    status.title = status.textContent;
    cursor.style.opacity = reduced || Math.floor(clock / 600) % 2 === 0 ? '1' : '.2';
  }
  function dispose() {
    if (disposed) return;
    disposed = true;
    button.removeEventListener('click', onClick);
    for (const name of gestures) panel.removeEventListener(name, stop);
    if (media && media.removeEventListener) media.removeEventListener('change', onMotion);
    else if (media && media.removeListener) media.removeListener(onMotion);
    panel.remove(); style.remove();
    queue.length = 0; rows.length = 0; seen.clear();
    current = null; previousEvents = null;
  }
  return { update, toggle, dispose };
}
