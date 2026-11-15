import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

// Minimal DOM deliberately rejects HTML rendering. Tests run without a browser,
// backend, real conversations, configuration changes or extra dependencies.
class Element {
  constructor(tag, doc) {
    this.tagName = tag; this.ownerDocument = doc; this.children = []; this.dataset = {};
    this.style = {}; this.attributes = {}; this.parentNode = null; this._text = '';
    this.scrollHeight = 0; this.scrollTop = 0; this.clientHeight = 0;
  }
  set innerHTML(_) { throw new Error('HTML rendering is forbidden'); }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  appendChild(node) { node.parentNode = this; this.children.push(node); return node; }
  append(...nodes) { nodes.forEach(n => this.appendChild(n)); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(n => n !== this); this.parentNode = null; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener() {}
  removeEventListener() {}
}
function setup(reduced = false) {
  const doc = { defaultView: { matchMedia: () => ({ matches: reduced, addEventListener() {}, removeEventListener() {} }) } };
  doc.createElement = tag => new Element(tag, doc);
  doc.head = new Element('head', doc);
  const host = new Element('host', doc);
  const terminal = createOpsTerminal({ host });
  const nodes = node => [node, ...node.children.flatMap(nodes)];
  return { terminal, host, nodes, rows: () => nodes(host).filter(n => n.className === 'ops-term-row') };
}
const source = await readFile(new URL('../web/ops-terminal.js', import.meta.url), 'utf8');
const { createOpsTerminal } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const event = (id, status = 'pending', extra = {}) => ({ event_id: id, status, actor: 'memory-librarian', namespace: 'knowledge',
  stage: 'classify', label: '记忆卡片', summary: '真实管理员处理', at: '2026-10-26T08:00:00Z', team_id: 'team-1', ...extra });
let checks = 0;
function check(name, run) { run(); checks++; console.log('ok - ' + name); }

check('late memory source establishes independent history baseline without typing', () => {
  const s = setup();
  s.terminal.update({ events: [], now: 0 });
  s.terminal.update({ memoryEvents: [event('one')], now: 1 });
  assert.equal(s.rows().length, 1);
  assert.equal(s.rows()[0].dataset.history, 'true');
  assert.match(s.rows()[0].textContent, /真实管理员处理/);
  assert.match(s.rows()[0].textContent, /HISTORY/);
  assert.match(s.rows()[0].textContent, /memory-librarian.*MEMORY/);
  assert.match(s.rows()[0].textContent, /knowledge \/ classify/);
  assert.match(s.rows()[0].textContent, /团队：team-1/);
});
check('stable event_id and status deduplicate clones but preserve pending to success', () => {
  const s = setup(true);
  s.terminal.update({ memoryEvents: [event('one')], now: 0 });
  s.terminal.update({ memoryEvents: [event('one', 'pending', { summary: 'changed text' })], now: 1 });
  assert.equal(s.rows().length, 1);
  s.terminal.update({ memoryEvents: [event('one', 'success')], now: 2 });
  assert.equal(s.rows().length, 2);
  assert.equal(s.rows()[1].dataset.history, 'false');
  assert.match(s.rows()[1].textContent, /success/);
  s.terminal.update({ memoryEvents: [event('one', 'success')], now: 3 });
  assert.equal(s.rows().length, 2);
});
check('snapshot envelope accepted and empty successful snapshot establishes baseline', () => {
  const s = setup(true);
  s.terminal.update({ memoryEvents: { events: [], history: true }, now: 0 });
  s.terminal.update({ memoryEvents: { events: [event('two')], history: false }, now: 1 });
  assert.equal(s.rows()[0].dataset.history, 'false');
});
check('only safe supplied memory fields render as literal text', () => {
  const s = setup();
  const markup = '<img src=x onerror=alert(1)>';
  s.terminal.update({ memoryEvents: [event('one', 'unknown', { summary: markup, source: 'DO_NOT_COPY_SOURCE',
    payload_json: 'DO_NOT_COPY_PAYLOAD', body: 'DO_NOT_COPY_BODY', actor: null })], now: 0 });
  const output = s.rows()[0].textContent;
  assert.ok(output.includes(markup));
  assert.match(output, /未标识执行者/);
  assert.doesNotMatch(output, /DO_NOT_COPY|TOOL|\$ /);
  assert.equal(s.nodes(s.host).filter(n => n.tagName === 'img').length, 0);
});
check('malformed identities ignored and fields bounded', () => {
  const s = setup();
  s.terminal.update({ memoryEvents: [null, {}, event('', 'success'), event('one', 'success', { summary: 'x'.repeat(3000) })], now: 0 });
  assert.equal(s.rows().length, 1);
  assert.ok(s.rows()[0].textContent.length < 1600);
});
check('same memory array mutated in place still reports middle state change', () => {
  const s = setup(true);
  const events = [event('one'), event('two'), event('three')];
  s.terminal.update({ memoryEvents: events, now: 0 });
  events[1].status = 'success';
  s.terminal.update({ memoryEvents: events, now: 1 });
  assert.equal(s.rows().length, 4);
});
check('tool commands and fenced reply code still render', () => {
  const s = setup();
  s.terminal.update({ events: [{ kind: 'tool', text: 'read · file.py', at: 1, agent: 'coder' },
    { kind: 'reply', text: '```js\nconst answer = 42;\n```', at: 2, agent: 'coder' }],
    memoryEvents: [event('one')], now: 0 });
  assert.equal(s.rows().length, 3);
  assert.match(s.rows()[0].textContent, /TOOL.*HISTORY/);
  assert.match(s.rows()[0].textContent, /read · file.py/);
  assert.match(s.rows()[1].textContent, /CODE.*HISTORY/);
  assert.match(s.rows()[1].textContent, /const answer = 42/);
});
check('first history is bounded and later events use existing typing clock', () => {
  const s = setup();
  s.terminal.update({ memoryEvents: Array.from({ length: 30 }, (_, i) => event('id-' + i)), now: 0 });
  assert.equal(s.rows().length, 20);
  s.terminal.update({ memoryEvents: [event('new')], now: 1 });
  assert.equal(s.rows().length, 21);
  assert.equal(s.rows().at(-1).dataset.history, 'false');
  const pre = s.rows().at(-1).children.find(n => n.tagName === 'pre');
  assert.ok(pre.textContent.length < 10);
  for (let i = 1; i < 20; i++) s.terminal.update({ now: 1 + i * 250 });
  assert.match(pre.textContent, /真实管理员处理/);
  s.terminal.dispose();
  assert.equal(s.host.children.length, 0);
});
console.log(`${checks} memory terminal checks passed`);
