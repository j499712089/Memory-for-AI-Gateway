// Execute the actual dashboard method with a simulated API; never delete real data.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync('web/memory-gateway-dashboard.html', 'utf8');
const start = html.indexOf('  async deleteCard(id) {');
const end = html.indexOf('  async mergeModal(', start);
assert(start > 0 && end > start);
const method = html.slice(start, end).replace(/,\s*$/, '');
async function scenario(impact, cancelEarly = false) {
  const dialogs = [], calls = [], notices = [];
  let current = null, resolve;
  const wait = new Promise(r => { resolve = r; });
  const context = { api: async (path, options) => { calls.push({path, options}); return options ? {memories: 2} : wait; },
    Modal: {open: config => { const ctl = {config, isCurrent: () => current === ctl}; current = ctl; dialogs.push(ctl); return ctl; }},
    toast: (...args) => notices.push(args), esc: String, clip: x => x,
    Sky: {load() {}}, Data: {teams: []} };
  const teams = vm.runInNewContext('({' + method + ', detail() {} })', context);
  const task = teams.deleteCard('fixture-card');
  assert.equal(dialogs.length, 1, 'loading dialog must be immediate');
  assert.equal(calls.length, 1, 'only impact read before confirmation');
  if (cancelEarly) current = null;
  resolve(impact);
  await task;
  return {dialogs, calls, notices, context, teams, cancel: () => {current = null;}};
}
(async () => {
  const impact = {card: {name: 'Fixture'}, memories: [], keys: [], conversations: 0};
  const ok = await scenario(impact);
  assert.match(ok.dialogs[1].config.title, /Fixture/);
  assert.equal(ok.calls.length, 1, 'no automatic deletion');
  await ok.dialogs[1].config.actions[1].onClick({$: () => ({value: 'trash'})});
  assert.equal(ok.calls[1].path, '/api/identity-admin/delete');
  assert.equal(ok.calls[1].options.body.card_id, 'fixture-card');
  assert.match(ok.notices[0][0], /已删除/);
  const cancelled = await scenario(impact, true);
  assert.equal(cancelled.dialogs.length, 1, 'late impact must not reopen cancelled dialog');
  assert.equal(cancelled.calls.length, 1, 'cancel must never delete');
  const bad = await scenario({});
  assert.equal(bad.dialogs[1].config.title, '无法读取删除影响');
  assert.equal(bad.calls.length, 1);
  ok.context.api = async () => { throw new Error('denied'); };
  assert.equal(await ok.dialogs[1].config.actions[1].onClick({$: () => ({value: 'trash'})}), false);
  assert.match(ok.notices.at(-1)[0], /删除失败/);
  console.log('PASS: immediate dialog, explicit confirmation, incomplete impact blocked, success and failure feedback');
})().catch(e => {console.error(e); process.exitCode = 1;});
