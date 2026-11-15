// Real Chromium/WebGL acceptance against the existing :8200 service.
// All API traffic is intercepted with synthetic fixtures; no gateway writes/keys/memories.
// Set PLAYWRIGHT_MODULE to an existing playwright-core index.mjs and CHROMIUM_PATH if needed.
import assert from 'node:assert/strict';
import {readFile, mkdir, writeFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
const digest=text=>createHash('sha256').update(text).digest('hex');
const sourceHashes=Object.fromEntries(await Promise.all(['ops3d.js','uni3d.js','memory-gateway-dashboard.html'].map(async file=>[file,digest(await readFile(new URL('../web/'+file,import.meta.url)))])));
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE ? pathToFileURL(process.env.PLAYWRIGHT_MODULE).href : 'playwright-core');
const base = process.env.VISUAL_BASE || 'http://127.0.0.1:8200';
const output = new URL('../run/memory-ui-fixes/', import.meta.url);
await mkdir(output, {recursive:true});
const agents = ['claude-code','codex','dsh'].map((id,i)=>({id,name:['Claude Code','Codex','DSH'][i],installed:true,sessions:i===0?20:3,running:i===0?1:0,active:1,heat:Array.from({length:24},(_,h)=>(h+i)%5)}));
const sessions = agents.flatMap((a,i)=>Array.from({length:a.sessions},(_,j)=>({agent:a.id,agent_name:a.name,sid:`synthetic-${i}-${j}`,title:`验收会话 ${i+1}-${j+1}`,last_prompt:'隔离视觉测试：核对星云分层与侧栏，不写入真实数据。',state:['running','active','idle','done'][j%4],age_s:10+j*90,last_at:new Date().toISOString(),model:'fixture-model',tool_calls:j*2,last_tool:'read',prompts:2,ctx_tokens:6000,act24:Array(24).fill(0),files:Array.from({length:8},(_,k)=>({n:`fixture-${k}.ts`,d:'read'})),mem_ops:[{op:'search',text:'synthetic memory'}],spawns:['synthetic worker']})));
const local = {agents,sessions,hour_keys:Array.from({length:24},(_,h)=>String(h).padStart(2,'0')+':00'),events:[],relations:[],routes:[],summary:{sessions:sessions.length,active:8,running:7,tool_calls:120}};
const teams = Array.from({length:5},(_,i)=>({id:'team-'+i,name:'验收团队 '+(i+1),slug:'TEAM '+(i+1),memory_count:4}));
const identity_card_list = teams.map((t,i)=>({id:'card-'+i,name:'验收身份 '+(i+1),team_id:t.id,team_name:t.name}));
const cards = identity_card_list.flatMap((c,i)=>Array.from({length:4},(_,j)=>({id:`memory-${i}-${j}`,title:`隔离记忆 ${i}-${j}`,content:'Synthetic visual fixture only',kind:['fact','decision','skill','experience'][j],team_id:c.team_id,owner:c.id,modified:'2026-01-01T00:00:00Z',importance:2,keywords:[]})));
const universe = {teams,identity_card_list,identity_cards:Object.fromEntries(identity_card_list.map(c=>[c.id,c.name])),cards,links:cards.filter((_,i)=>i%4!==3).map((c,i)=>({a:c.id,b:cards[cards.indexOf(c)+1].id,kind:'manual'}))};
const browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH || undefined,args:['--enable-webgl','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
const context = await browser.newContext({viewport:{width:1782,height:940},deviceScaleFactor:1});
const page = await context.newPage();
const errors=[], blockedWrites=[], loaded=[], consoleProblems=[], interceptedAPIs=[], staticSourceHashes={};
page.on('response',async r=>{const name=new URL(r.url()).pathname.slice(1);if(['ops3d.js','uni3d.js'].includes(name))staticSourceHashes[name]={status:r.status(),sha256:digest(await r.body())};});
page.on('console',m=>{if(['error','warning'].includes(m.type())) {const msg=m.text();if(!consoleProblems.includes(msg)) {consoleProblems.push(msg);console.error('browser',m.type(),msg);}}});
page.on('pageerror',e=>{const stack=e.stack||e.message;if(!errors.includes(stack)) errors.push(stack);});
page.on('response',r=>{if(r.url().includes('ops-remotion.js')) loaded.push(r.status());});
await context.route('**/*', async route=>{
  const req=route.request(), u=new URL(req.url());
  if(req.method()!=='GET') {blockedWrites.push({path:u.pathname,method:req.method()});return route.abort();}
  if(u.origin!==new URL(base).origin) return route.abort();
  if(u.pathname==='/uni3d.js') {
    let js=await readFile(new URL('../web/uni3d.js',import.meta.url),'utf8');
    const seam='return { setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc';
    assert(js.includes(seam),'universe read-only inspection seam matches current module');
    js=js.replace(seam,'return { __inspect: () => ({scene, camera}), setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc');
    staticSourceHashes['uni3d.original']={sha256:digest(await readFile(new URL('../web/uni3d.js',import.meta.url))),inspectionOnly:true};
    return route.fulfill({status:200,contentType:'text/javascript',body:js});
  }
  if(u.pathname==='/memory-gateway-dashboard.html') {
    let html=await readFile(new URL('../web/memory-gateway-dashboard.html',import.meta.url),'utf8');
    // Private inspection seam exists only in this intercepted HTML, never in production source.
    const seam = /    load\(\) \{\r?\n      if \(!cv\)/;
    assert(seam.test(html),'fixture inspection seam matches source');
    html=html.replace(seam,"    __inspect: () => ({world:S.world,engine:G,cols:cols(),state:S}),\n    load() {\n      if (!cv)");
    html=html.replace('    activeCards: () => (U.data && U.data.identity_card_list) || [],','    __expand: expand, __inspect: () => G3?.__inspect(),\n    activeCards: () => (U.data && U.data.identity_card_list) || [],');
    return route.fulfill({status:200,contentType:'text/html',body:html});
  }
  if(u.pathname.startsWith('/api/') || /\/v1\//.test(u.pathname)) {
    interceptedAPIs.push({path:u.pathname,method:req.method()});
    let data={};
    if(u.pathname==='/api/teams') data={teams};
    else if(u.pathname==='/api/memory/graph') data={nodes:[],links:[],teams:[]};
    else if(u.pathname==='/api/memory/universe') data=universe;
    else if(u.pathname==='/api/memory/assets') data={teams};
    else if(u.pathname==='/api/agent/local-sessions') data=local;
    else if(u.pathname==='/api/agent/live') data={active:[],stale:[],recent:[],tool_calls:[],summary:{active_count:0,stale_count:0}};
    else if(u.pathname==='/api/agent/client-sessions') data={clients:[],sessions:[]};
    else if(u.pathname==='/api/memory/events') data={events:[],watermark:'fixture'};
    else if(u.pathname==='/api/system/health') data={overall:'good',limited:true,services:[],supervisor:{},vector:{}};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
  }
  return route.continue();
});

try {
 await page.goto(base+'/memory-gateway-dashboard.html#star');
 await page.evaluate(()=>{Views.go('star');StarMode.set('uni');});
 await page.waitForFunction(()=>Uni.U.cards.length===20 && document.querySelector('.uni-gl'),null,{timeout:60000});
 await page.waitForTimeout(1800);
 for(let i=0;i<3;i++) {assert.equal(await page.locator('.uv-card:visible').count(),0);await page.waitForTimeout(250);}
 assert((await page.locator('.uv-gal.team:visible').count())>0);
 await page.screenshot({path:new URL('overview.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});
 await page.evaluate(()=>Uni.__expand('card-0'));
 await page.locator('.uv-row').first().click();
 await page.locator('#cpTitle').waitFor({state:'visible'});
 assert.equal(await page.locator('#cpTitle').inputValue(),'隔离记忆 0-0');
 await page.evaluate(()=>CardPanel.close(true));
 await page.waitForTimeout(800);
 // Dispatch at the actual rendered node projection; no direct call to select().
 await page.evaluate(()=>{const c=Uni.U.cards.find(c=>c.id==='memory-0-0');const p=c._p;const canvas=document.querySelector('#uni');const init={bubbles:true,pointerId:1,clientX:canvas.getBoundingClientRect().left+p.x,clientY:canvas.getBoundingClientRect().top+p.y};canvas.setPointerCapture=()=>{};canvas.dispatchEvent(new PointerEvent('pointerdown',init));canvas.dispatchEvent(new PointerEvent('pointerup',init));});
 await page.locator('#cpTitle').waitFor({state:'visible'});
 await page.locator('#cpContent').fill('Unsaved fixture edit');
 assert.equal(await page.locator('#cpSave').isEnabled(),true);
 assert.equal(await page.locator('.uv-memory-selection').count(),0);
 await page.screenshot({path:new URL('editor.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});
 await page.evaluate(()=>{CardPanel.close(true);StarMode.set('as');AsTabs.show('as');});
 await page.locator('#asQ').waitFor({state:'visible'});
 const rect=await page.locator('#asQ').boundingBox();assert(rect.y<940,'search in first viewport');
 const count=await page.locator('#asList [data-card]').count();assert.equal(count,20);
 await page.locator('#asQ').fill('隔离记忆 0-0');assert.equal(await page.locator('#asList [data-card]').count(),1);
 await page.locator('#asQ').fill('SYNTHETIC');assert.equal(await page.locator('#asList [data-card]').count(),20);
 await page.locator('#asQ').fill('nonexistent fixture');assert.equal(await page.locator('#asList [data-card]').count(),0);
 await page.locator('#asClear').click();assert.equal(await page.locator('#asList [data-card]').count(),20);
 await page.screenshot({path:new URL('assets-search.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});
 assert.deepEqual(errors,[]);assert.deepEqual(blockedWrites,[]);
 await writeFile(new URL('report.json',output),JSON.stringify({passed:true,checks:['hidden identity labels across frames','team labels visible','expanded row opens editable panel','save enabled by unsaved edits','search first viewport','title and case-insensitive body search','empty and clear'],errors,blockedWrites},null,2));
 console.log('Memory UI fixes acceptance OK');
} catch(e) {await page.screenshot({path:new URL('failure.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});console.error(e);throw e;} finally {await browser.close();}
