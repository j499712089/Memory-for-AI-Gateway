import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../web/memory-gateway-dashboard.html', import.meta.url), 'utf8');
for (const match of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
  if (!match[2].trim() || /type="(?:importmap|application\/json)"/.test(match[1])) continue;
  new vm.Script(match[2]);
}
// Exercise production map clicks: zoom/explosion must not reopen session chat.
const mapClickStart = html.indexOf('        cv.onclick = e => {', html.indexOf('// Preserve camera/detail clicks;'));
const mapClickEnd = html.indexOf('        const viewButtons =', mapClickStart);
assert(mapClickStart > 0 && mapClickEnd > mapClickStart);
const mapCalls = [];
let mapHit = null;
const mapState = {};
const mapCanvas = {getBoundingClientRect: () => ({left:0, top:0})};
const mapContext = vm.createContext({
  cv:mapCanvas, S:mapState, drag:null, tip:() => {},
  $:() => ({classList:{contains:() => false}}), pick:() => mapHit,
  G:{focused:null, focus(kind, id) { this.focused = kind === 'core' ? 'core' : id; mapCalls.push('zoom:'+this.focused); }, toggleExplode() { mapCalls.push('explode:'+this.focused); },
    unfocus() { this.focused = null; }, setRingView:key => mapCalls.push('ring:'+key)},
  openDetail:o => mapCalls.push('explode:'+o.id), openCoreDetail:() => mapCalls.push('explode:core'), closeDetail:() => {}
});
vm.runInContext(html.slice(mapClickStart, mapClickEnd), mapContext);
const clickMap = () => mapCanvas.onclick({clientX:10,clientY:10});
mapHit = {kind:'hub',id:'agent-A'}; clickMap(); clickMap();
assert.deepEqual(mapCalls.splice(0), ['zoom:agent-A','explode:agent-A']);
mapContext.G.focused = null; mapHit = {kind:'core'}; clickMap(); clickMap();
assert.deepEqual(mapCalls.splice(0), ['zoom:core','explode:core']);
mapHit = {kind:'semantic-ring',key:'memory'}; clickMap();
assert.deepEqual(mapCalls.splice(0), ['ring:memory']);
mapHit = {kind:'session',id:'session-A'}; clickMap(); clickMap();
assert.equal(mapCalls.length, 0, 'session clicks do not launch chat or detail');
assert.equal(mapState.opened, undefined, 'session clicks never populate conversation windows');
const hoverCode = "const o = pick(mx, my);\n          S.hover = o && o.kind === 'session' ? o.id : null;\n          S.hoverHub = o && o.kind === 'hub' ? o.id : null;\n          cv.style.cursor = o ? 'pointer' : 'grab'; tip(null);";
assert(html.replace(/\s+/g, ' ').includes(hoverCode.replace(/\s+/g, ' ')), 'hover feeds glow state while keeping tooltip hidden');
mapCanvas.style = {};
mapContext.mx = 10; mapContext.my = 10;
for (const hit of [{kind:'session',id:'session-A'}, {kind:'hub',id:'agent-A'}, null]) {
  mapHit = hit;
  vm.runInContext('{' + hoverCode + '}', mapContext);
  assert.equal(mapState.hover, hit?.kind === 'session' ? hit.id : null);
  assert.equal(mapState.hoverHub, hit?.kind === 'hub' ? hit.id : null);
  assert.equal(mapCanvas.style.cursor, hit ? 'pointer' : 'grab');
}
// A browser double-click follows the two clicks and must not reset the camera.
const doubleClickLine = html.match(/        cv\.ondblclick = e => \{ e\.preventDefault\(\); \};/);
assert(doubleClickLine, 'rapid clicks must not trigger camera reset');
vm.runInContext(doubleClickLine[0], mapContext);
let doubleClickPrevented = false;
mapCanvas.ondblclick({preventDefault:() => { doubleClickPrevented = true; }});
assert(doubleClickPrevented);
assert.equal(mapCalls.length, 0, 'double-click does not undo zoom or explosion');
// Production picking uses projected nebula size rather than a fixed center dot.
const pickStart = html.indexOf('  function pick(mx, my, whole = false)');
const pickEnd = html.indexOf('  let hoverSessionAgent', pickStart);
assert(pickStart > 0 && pickEnd > pickStart);
const testHub = {kind:'hub',id:'large-agent',_q:{x:100,y:100},_R:120};
const testSession = {kind:'session',id:'inner',hub:testHub,_q:{x:170,y:100},leaves:[]};
const pickContext = vm.createContext({S:{world:{hubs:[testHub],core:{kind:'core',_q:{x:500,y:500},_R:90},sess:[testSession]}},G:null});
vm.runInContext(html.slice(pickStart, pickEnd), pickContext);
assert.equal(vm.runInContext('pick(180,100,true).id', pickContext), 'large-agent', 'visible outer body is clickable');
assert.equal(vm.runInContext('pick(170,100,true).id', pickContext), 'large-agent', 'internal session cannot swallow Agent click');
assert.equal(vm.runInContext('pick(170,100).id', pickContext), 'inner', 'hover retains individual node glow');
assert.equal(vm.runInContext('pick(300,100,true)', pickContext), null, 'empty space remains empty');
mapHit = testSession; clickMap();
assert.deepEqual(mapCalls.splice(0), ['zoom:large-agent'], 'session routes to owner without a chat window');
clickMap();
assert.deepEqual(mapCalls.splice(0), ['explode:large-agent']);
const calls = [], notices = [];
const start = html.indexOf('  quickBody(cid, keyId) {');
const end = html.indexOf('  quickOff(cid)', start);
assert(start > 0 && end > start);
const ctx = vm.createContext({api: async (path, args) => {calls.push({path, body:args.body}); return {changes: ['preview']};}, toast: (...args) => notices.push(args), esc: x => String(x), $: () => null});
const flow = vm.runInContext('({' + html.slice(start, end) + '})', ctx);
Object.assign(flow, {st:{card:'card:B'}, q:{codex:{ch:'channel-A',model:'chosen'}}, clients:[{id:'codex',name:'Codex',link:{card_id:'A',key_id:'key-A'}}], channels:[{id:'channel-A',team_id:'team-A'}], packs:[{scope:'card:A',team_id:'team-A'}], renderQuick(){}});
const out = {};
await flow.quickPreview('codex', out);
assert.equal(calls.length, 1);
assert.equal(calls[0].path, '/api/agent/clients/plan', 'preview stays read-only');
assert(!calls.some(c => c.path.endsWith('/prepare')));
calls.length = 0;
await assert.rejects(flow.prepareAndPlan('codex'), /准备/);
assert.equal(calls.length, 0, 'unprepared identity cannot create or connect implicitly');
flow.readyKeys = {'card:B':{card_id:'B',key_id:'key-B'}};
const prepared = await flow.prepareAndPlan('codex');
assert.equal(prepared.body.card_id, 'B');
assert.equal(prepared.body.key_id, 'key-B');
calls.length = 0;
await flow.quickSwitch('codex');
assert.equal(calls.length, 1);
assert.equal(calls[0].body.card_id, 'A', 'switch preserves bound identity despite global card B');
assert.equal(calls[0].body.key_id, 'key-A');
calls.length = 0;
flow.channels[0].team_id = 'team-B';
await flow.quickSwitch('codex');
assert.equal(calls.length, 0, 'cross-team switch is blocked before write');
assert(notices.some(n => String(n[0]).includes('绑定的身份卡')));
assert(html.includes('background:transparent;'));
assert(html.includes('.ae-detail.on { opacity:1; visibility:visible; transform:none; filter:none; pointer-events:none;'));
assert(html.includes('<div class="dbody"><aside class="dside">'));
assert.equal((html.match(/<div class="dstage" aria-label=/g) || []).length, 2, 'Agent and core each reserve a real central stage');
assert(html.includes('stage.top - b.top') && html.includes('b.bottom - stage.bottom'), 'four-sided stage bounds reach camera');
assert(html.includes('inset: viewport'), 'full stage bounds are passed without dropping top/bottom');
assert(html.includes('#view-ops.detail-open .ae-top'), 'actual overview header is hidden');
assert(html.includes('data-agent="${esc(a.id)}"'), 'Agent cards remain a direct detail entry');
assert(html.includes('(s.files || []).map('), 'detail leaf list is not sampled from GPU geometry');
const dispatchStart = html.indexOf('  function dispatchMemoryEvents()');
const dispatchEnd = html.indexOf("  let gwAt =", dispatchStart);
const eventCtx = vm.createContext({S:{memoryPending:[{event:{event_id:'e1'},expires:Date.now()+60000}]},G:null,Date});
vm.runInContext(html.slice(dispatchStart, dispatchEnd), eventCtx);
vm.runInContext('dispatchMemoryEvents()', eventCtx);
assert.equal(eventCtx.S.memoryPending.length, 1, 'engine not ready preserves events');
eventCtx.G = {memoryStage:()=>({accepted:false,reason:'unknown-team'})};
vm.runInContext('dispatchMemoryEvents()', eventCtx);
assert.equal(eventCtx.S.memoryPending.length, 1, 'unknown team retries after assets load');
eventCtx.G.memoryStage = ()=>({accepted:true});
vm.runInContext('dispatchMemoryEvents()', eventCtx);
assert.equal(eventCtx.S.memoryPending.length, 0, 'accepted event removed');
eventCtx.S.memoryPending = [{event:{},expires:Date.now()-1}];
vm.runInContext('dispatchMemoryEvents()', eventCtx);
assert.equal(eventCtx.S.memoryPending.length, 0, 'expired events do not replay indefinitely');
// Execute production demo helpers with a small DOM to verify timeline/cleanup behavior.
function demoNode() {
  const classes = new Set(), properties = new Map(), ops = [];
  return { textContent:'', className:'', classes, properties, ops,
    classList:{add:k=>classes.add(k),remove:k=>classes.delete(k),toggle(k,on){if(on)classes.add(k);else classes.delete(k);}},
    style:{setProperty:(k,v)=>properties.set(k,v),removeProperty:k=>properties.delete(k)},
    getContext:()=>new Proxy({}, {get:(_,key)=>(...args)=>{if(key==='clearRect')ops.length=0;ops.push([key,...args]);},set:()=>true}) };
}
const demoCalls = {pulse:[],memory:[],speed:[],stop:0}, buttons = Object.fromEntries(['aeSpeedOut','aeSpeedNormal','aeDemo'].map(id=>['#'+id,demoNode()]));
const columns = [0,1].map(()=>{
  const col = demoNode(); col.rows = Array.from({length:5},demoNode); col.status = null;
  col.querySelector = () => col.status;
  col.querySelectorAll = selector => selector === '.demo-row-active' ? col.rows.filter(r=>r.classes.has('demo-row-active')) : col.rows;
  col.prepend = status => {col.status=status;status.remove=()=>{col.status=null;};};
  return col;
});
const root = demoNode(); root.querySelectorAll = () => columns; buttons['#view-ops']=root;
const demoContext = vm.createContext({S:{world:{sess:[{id:'session',s:{state:'running'}}],hubs:[{a:{id:'alpha'}}],rels:[{a:'a',b:'b'}]},assetTeams:[{id:'team'}],channels:[{a:'a',b:'b'}]},
  G:null,active:true,reduced:false,RM:()=>demoContext.reduced,$:id=>buttons[id],toast(){},
  document:{createElement(){const status=demoNode(),span=demoNode(),canvas=demoNode();status.querySelector=s=>s==='canvas'?canvas:span;status.canvas=canvas;return status;}}});
const helpersStart=html.indexOf('  function changeRotationSpeed(direction)'), helpersEnd=html.indexOf('  function frame(now)',helpersStart);
assert(helpersStart>0 && helpersEnd>helpersStart);
vm.runInContext(html.slice(helpersStart,helpersEnd),demoContext);
const run = expression => vm.runInContext(expression,demoContext);
run('changeRotationSpeed(1); changeRotationSpeed(1)');
assert.equal(demoContext.S.speed,1.5625,'speed accumulates before engine load');
demoContext.G={motionTime:1000,setRotationSpeed:v=>demoCalls.speed.push(v),demo(){},stopDemo(){demoCalls.stop++;},pulse:(...a)=>demoCalls.pulse.push(a),memoryStage:e=>demoCalls.memory.push(e)};
run('changeRotationSpeed(null)'); assert.equal(demoCalls.speed.at(-1),1.5625,'load preserves selected speed');
run('changeRotationSpeed(-1)'); assert.equal(demoContext.S.speed,1.25);
run('changeRotationSpeed(0)'); assert.equal(demoContext.S.speed,1); assert.equal(buttons['#aeSpeedOut'].textContent,'1×');
run('for(let i=0;i<100;i++)changeRotationSpeed(1)'); assert.equal(demoContext.S.speed,256);
assert.equal(buttons['#aeSpeedOut'].textContent,'256×');
run('for(let i=0;i<100;i++)changeRotationSpeed(-1)'); assert.equal(demoContext.S.speed,.01);
assert(run('startCollaborationDemo()'));
assert(columns.every(c=>c.status),'both columns animate');
run('advanceCollaborationDemo(2500)');
const pausedOps=columns.map(c=>JSON.stringify(c.status.canvas.ops.slice(-45))), pulseCount=demoCalls.pulse.length, memoryCount=demoCalls.memory.length;
columns.forEach(c=>c.status.canvas.ops.length=0);
run('advanceCollaborationDemo(2500)');
assert.equal(demoCalls.pulse.length,pulseCount,'same timeline time emits no duplicate pulse');
assert.equal(demoCalls.memory.length,memoryCount,'pause does not repeat stage events');
assert.deepEqual(columns.map(c=>JSON.stringify(c.status.canvas.ops.slice(-45))),pausedOps,'paused panel drawing is stable');
columns[0].status=null; run('advanceCollaborationDemo(2500)'); assert(columns[0].status,'poll replacement restores decoration while paused');
assert(demoCalls.memory.every(e=>e.demo===true && e.event_id.startsWith('demo:')),'events remain explicitly synthetic');
run('stopCollaborationDemo()');
assert(columns.every(c=>!c.status && !c.properties.has('--demo-scan') && c.rows.every(r=>!r.classes.has('demo-row-active'))));
assert(!root.classes.has('demo-playing'));
const firstIds=new Set(demoCalls.memory.map(e=>e.event_id));
demoContext.G.motionTime=3000;run('startCollaborationDemo(); advanceCollaborationDemo(3600)');
assert(!firstIds.has(demoCalls.memory.at(-1).event_id),'replay has a fresh event namespace');
run('advanceCollaborationDemo(12000)');assert(columns.every(c=>!c.status),'completion cleans both panels');
demoContext.reduced=true;demoContext.G.motionTime=13000;run('startCollaborationDemo()');
const reducedPulses=demoCalls.pulse.length;columns.forEach(c=>c.status.canvas.ops.length=0);
run('advanceCollaborationDemo(13700)');const reducedOps=columns.map(c=>JSON.stringify(c.status.canvas.ops));
columns.forEach(c=>c.status.canvas.ops.length=0);run('advanceCollaborationDemo(13800)');
assert.deepEqual(columns.map(c=>JSON.stringify(c.status.canvas.ops)),reducedOps,'reduced motion has static trails within a stage');
assert.equal(demoCalls.pulse.length,reducedPulses,'reduced motion suppresses rapid demo pulses');
demoContext.active=false;run('advanceCollaborationDemo(13900)');assert(columns.every(c=>!c.status),'leaving cleans both panels');
assert.equal(run('startCollaborationDemo()'),false,'inactive view cannot start demo');
assert(!html.includes("$('#aeTurbo').onclick"),'removed turbo cannot abort initialization');
assert(html.includes("api('/api/memory/ask', { method:'POST', body:{ q } })"),'admin chat uses the protected memory Q&A endpoint');
assert(html.includes("adminChat.hidden = !active || !isAdmin()"),'admin chat is hidden outside the active admin view');
assert(html.includes("addEventListener('mgw-admin-mode-change', syncAdminChat)"),'admin mode changes update chat visibility immediately');
assert(html.includes("dispatchEvent(new Event('mgw-admin-mode-change'))"),'settings broadcasts admin mode changes without exposing module state');
assert(html.includes("item.append(document.createTextNode(String(text || '')))"),'chat answers are inserted as safe text, not HTML');
assert(html.includes("refs.textContent = '依据：'"),'retrieval sources are shown as plain text');
assert(html.includes("adminChat.requestSubmit()"),'Enter submits the admin question');
assert(html.includes('if (!v) stopCollaborationDemo();'),'view deactivation calls cleanup');
assert(html.includes('G = g; changeRotationSpeed(null);'),'async load applies stored speed');
// Labels reserve stable slots; only the source endpoint follows the 3D hierarchy.
const labelCalls = [], labelDetail={classList:{contains:()=>false}};
const labelCtx = new Proxy({measureText:text=>({width:text.length*6})},{get:(target,key)=>key in target?target[key]:(...args)=>labelCalls.push([key,...args]),set:(target,key,value)=>{target[key]=value;return true;}});
const labelWorld={exploded:'hub:alpha',layers:Array.from({length:7},(_,i)=>({lay:i-2,name:'Layer '+i,sub:'Readable description',x:500+i*10,y:300+i*8,a:1,col:'#58d9d0',on:true}))};
const labelSandbox=vm.createContext({G:labelWorld,$:()=>labelDetail,cv:{getBoundingClientRect:()=>({left:0,top:0})},W:1440,H:900,cols:()=>[260,330,140,60],ctx:labelCtx,F_UI:'Inter',F_CN:'Inter'});
const labelStart=html.indexOf('  function layerLabels()'),labelEnd=html.indexOf('  /* ---------------- 标签',labelStart);
assert(labelStart>0 && labelEnd>labelStart);vm.runInContext(html.slice(labelStart,labelEnd),labelSandbox);
const drawLabels=()=>{labelCalls.length=0;vm.runInContext('layerLabels()',labelSandbox);return {cards:labelCalls.filter(c=>c[0]==='fillRect'),endpoints:labelCalls.filter(c=>c[0]==='moveTo')};};
const fixedLabels=drawLabels();assert.equal(fixedLabels.cards.length,7);assert.equal(fixedLabels.endpoints.length,7);
labelWorld.layers.forEach(L=>{L.x+=71;L.y-=38;});
const movedLabels=drawLabels();assert.deepEqual(movedLabels.cards,fixedLabels.cards,'projected movement cannot move label cards');
assert.notDeepEqual(movedLabels.endpoints,fixedLabels.endpoints,'leaders follow their animated source points');
labelWorld.layers[2].on=false;labelWorld.layers[4].x=NaN;
const clippedLabels=drawLabels();assert.deepEqual(clippedLabels.cards,fixedLabels.cards,'offscreen or invalid endpoints cannot collapse fixed label slots');assert.equal(clippedLabels.endpoints.length,5);
labelWorld.layers.reverse();assert.deepEqual(drawLabels().cards,fixedLabels.cards,'input order does not change layer slots');
for(const [,x,y,width,height] of fixedLabels.cards){assert(x>=272&&x+width<=1098&&y>=110&&y+height<=828,'callouts stay between UI sidebars');}
// Execute the production world builder: gateway evidence belongs to each session.
const gatewayStart = html.indexOf('  const ROUTE_OF =');
const gatewayEnd = html.indexOf('  const rgbOf =', gatewayStart);
const worldStart = html.indexOf('  function buildWorld()');
const worldEnd = html.indexOf('  const qp =', worldStart);
const gatewayCtx = vm.createContext({S:{d:null,gw:new Set(),channels:[]},G:null,COL:{},performance:{now:()=>100}});
vm.runInContext(html.slice(gatewayStart,gatewayEnd) + html.slice(worldStart,worldEnd),gatewayCtx);
const fixture = () => ({agents:[
  {id:'dsh',installed:true,sessions:2},
  {id:'codex',installed:true,sessions:1,gateway_connected:true,gateway_evidence:['mcp_config']},
  {id:'hermes',installed:true,sessions:1},
],sessions:[
  {agent:'dsh',sid:'used',state:'active',age_s:0,gateway_connected:true,gateway_evidence:['tool_call']},
  {agent:'dsh',sid:'plain',state:'idle',age_s:1,gateway_connected:false,gateway_evidence:[]},
  {agent:'codex',sid:'configured',state:'idle',age_s:2,gateway_connected:true,gateway_evidence:['mcp_config']},
  {agent:'hermes',sid:'plain',state:'idle',age_s:3},
]});
gatewayCtx.S.d=fixture();vm.runInContext('buildWorld()',gatewayCtx);
let gatewayWorld=gatewayCtx.S.world;
assert.deepEqual(Array.from(gatewayWorld.sess.filter(o=>o.gw),o=>o.id),['dsh:used','codex:configured']);
assert.deepEqual(Array.from(gatewayWorld.hubs.filter(o=>o.gw),o=>o.id),['hub:dsh','hub:codex']);
assert.match(vm.runInContext('gatewayDescription(S.d.sessions[0])',gatewayCtx),/工具调用/);
assert.match(vm.runInContext('gatewayDescription(S.d.sessions[2])',gatewayCtx),/已配置/);
// Recent route activity proves a client relationship, never a sibling session's tool use.
gatewayCtx.S.d=fixture();gatewayCtx.S.d.sessions[0].gateway_connected=false;gatewayCtx.S.d.sessions[0].gateway_evidence=[];
gatewayCtx.S.gw.add('dsh');vm.runInContext('buildWorld()',gatewayCtx);
assert.equal(gatewayCtx.S.world.hubs.find(o=>o.id==='hub:dsh').gw,true);
assert.equal(gatewayCtx.S.world.sess.filter(o=>o.hub.a.id==='dsh'&&o.gw).length,0);
gatewayCtx.S.gw.clear();vm.runInContext('buildWorld()',gatewayCtx);
assert.equal(gatewayCtx.S.world.hubs.find(o=>o.id==='hub:dsh').gw,false,'disconnect removes derived hub state');
// Use the exact polling signature, so evidence changes rebuild an otherwise unchanged scene.
const signatureExpression=html.match(/const sig = (JSON\.stringify\([^\n]+\));/)[1];
const signatureCtx=vm.createContext({d:fixture(),S:{gw:new Set()}});
const signature=()=>vm.runInContext(signatureExpression,signatureCtx);
const baseSignature=signature();signatureCtx.d.sessions[1].gateway_connected=true;
assert.notEqual(signature(),baseSignature,'per-session connection changes rebuild');
signatureCtx.d=fixture();signatureCtx.d.sessions[1].gateway_evidence=['tool_call'];
assert.notEqual(signature(),baseSignature,'per-session evidence changes rebuild');
signatureCtx.d=fixture();signatureCtx.d.agents[0].gateway_connected=true;
assert.notEqual(signature(),baseSignature,'Agent connection changes rebuild');
signatureCtx.d=fixture();signatureCtx.S.gw.add('dsh');
assert.notEqual(signature(),baseSignature,'recent gateway route changes rebuild');
console.log('dashboard flows OK: syntax, identity isolation, detail, memory retries; cumulative speed, dual-panel demo, pause, replay, cleanup, reduced motion, fixed labels with moving anchors; gateway evidence isolation, DSH routes, disconnect and rebuild signatures');
