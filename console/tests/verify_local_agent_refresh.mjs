import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../web/memory-gateway-dashboard.html', import.meta.url), 'utf8');
const begin = html.indexOf("  let gwAt = -1e9, lastSig = '', manualPending = false;");
const end = html.indexOf('  function clock()', begin);
assert(begin > 0 && end > begin);
const calls = [], notices = [], button = {disabled:false}, note = {};
let release, hold = true, fail = false, rebuilds = 0;
const d = {agents:[{id:'dsh',sessions:150,total_sessions:320,running:1,active:2,last_seen:'2026-10-26T19:00:00Z'}],sessions:[],events:[]};
const ctx = vm.createContext({
  active:true, inflight:false, performance:{now:()=>100}, Date, JSON, Set, Map,
  S:{hours:72,seen:new Set(),memN:new Map(),gw:new Set(),memoryPrimed:true,memoryWatermark:null,memoryPending:[]}, G:null,
  $:id=>id === '#opsReload' ? button : note,
  api:async path=>{calls.push(path); if (path.includes('local-sessions')) {
    if (hold) { hold=false; await new Promise(resolve=>{release=resolve;}); }
    if (fail) throw new Error('fixture read failed'); return d;
  } return {};},
  panels:()=>{}, buildWorld:()=>{rebuilds++;}, dispatchMemoryEvents:()=>{},
  toast:message=>notices.push(message), setTimeout:()=>{}
});
vm.runInContext(html.slice(begin,end)+'\nglobalThis.runPoll=poll;',ctx);
const first = ctx.runPoll();
await ctx.runPoll(true);
assert.equal(calls.filter(p=>p.includes('local-sessions')).length,1,'manual reread waits for in-flight scan');
release(); await first;
await new Promise(resolve=>setImmediate(resolve));
assert.equal(calls.filter(p=>p.includes('local-sessions')).length,2,'queued manual reread runs exactly once');
assert(calls.some(p=>p.endsWith('&refresh=1')),'manual reread invalidates backend caches');
assert.equal(button.disabled,false);
assert.equal(button.textContent,'⟳ 读取本机 Agent');
assert(note.textContent.includes('全部 320 个'));
assert(notices.some(t=>t.includes('320') && t.includes('150')),'read receipt distinguishes total/window counts');
const previous = rebuilds;
d.agents[0].total_sessions++;
await ctx.runPoll();
assert.equal(rebuilds,previous+1,'new conversation totals rebuild nebula without a changed returned sample');
fail=true; await ctx.runPoll(true);
assert.equal(button.disabled,false,'read errors restore manual control');
assert(notices.some(t=>t.includes('fixture read failed')));
console.log('local Agent refresh OK: queue, force, counts, scene invalidation, errors');
