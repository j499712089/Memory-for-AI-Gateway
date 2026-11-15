import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../web/memory-gateway-dashboard.html', import.meta.url), 'utf8');
const start = html.indexOf('  async function mapRead(');
const end = html.indexOf('  function clock()', start);
const nodes = new Map();
let builds = 0, aborted = false;
const data = {agents: [], sessions: [], events: []};
const context = vm.createContext({
  active:true, inflight:false, manualPending:false, gwAt:-1e9, lastSig:'',
  S:{hours:72,gw:new Set(),seen:new Set(),memN:new Map()}, G:null,
  api: (path, options) => {
    if (path.includes('local-sessions')) return Promise.resolve(data);
    options.signal.addEventListener('abort', () => {aborted = true;});
    return new Promise(() => {});
  },
  AbortController, Promise, Error, Date, JSON, Set, Map, performance,
  setTimeout:(fn, ms) => setTimeout(fn, Math.min(ms, 15)), clearTimeout,
  $:selector => { if (!nodes.has(selector)) nodes.set(selector, {}); return nodes.get(selector); },
  buildWorld:() => {builds++;}, panels:()=>{}, dispatchMemoryEvents:()=>{}, toast:()=>{}
});
vm.runInContext(html.slice(start, end), context);
const running = vm.runInContext('poll()', context);
await new Promise(resolve => setImmediate(resolve));
assert.equal(context.S.d, data, 'sessions publish before hung optional requests');
assert.equal(builds, 1, 'scene builds without gateway history');
await running;
assert.equal(context.inflight, false, 'timeouts release poll lock');
assert(aborted, 'timed out fetches are aborted');
await vm.runInContext('poll()', context);
assert.equal(builds, 1, 'unchanged sessions preserve animated scene');
context.api = () => new Promise(() => {});
await vm.runInContext('poll()', context);
assert.match(context.S.err, /超时/);
assert.equal(context.inflight, false, 'hung primary request also releases lock');
assert.equal(context.S.d, data, 'transient failure preserves previous map');
console.log('ops polling OK: early scene, bounded hung endpoints, abort, retry, scene preservation');
