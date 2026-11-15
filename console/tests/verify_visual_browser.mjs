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
const output = new URL('../run/visual-acceptance/', import.meta.url);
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
    const seam='return { setData, render, resize, resetView, replay, dispose, focusGal, canvas: glc';
    assert(js.includes(seam),'universe read-only inspection seam matches current module');
    js=js.replace(seam,'return { __inspect: () => ({scene, camera}), setData, render, resize, resetView, replay, dispose, focusGal, canvas: glc');
    staticSourceHashes['uni3d.original']={sha256:digest(await readFile(new URL('../web/uni3d.js',import.meta.url))),inspectionOnly:true};
    return route.fulfill({status:200,contentType:'text/javascript',body:js});
  }
  if(u.pathname==='/memory-gateway-dashboard.html') {
    let html=await readFile(new URL('../web/memory-gateway-dashboard.html',import.meta.url),'utf8');
    // Private inspection seam exists only in this intercepted HTML, never in production source.
    const seam = /    load\(\) \{\r?\n      if \(!cv\)/;
    assert(seam.test(html),'fixture inspection seam matches source');
    html=html.replace(seam,"    __inspect: () => ({world:S.world,engine:G,cols:cols(),state:S}),\n    load() {\n      if (!cv)");
    html=html.replace('    activeCards: () => (U.data && U.data.identity_card_list) || [],','    __inspect: () => G3?.__inspect(),\n    activeCards: () => (U.data && U.data.identity_card_list) || [],');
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
const universeInspection=async()=>page.evaluate(()=>{const s=Uni.__inspect?.();if(!s)return null;const meshes=[],objectNames=[];s.scene.traverse(o=>{objectNames.push(o.name||'');const m=o.material;if((o.isMesh||o.isPoints||o.isLine)&&m&&!Array.isArray(m)){const u=m.uniforms||{};meshes.push({name:o.name,visible:o.visible,parent:o.parent?.name,isPoints:!!o.isPoints,isLine:!!o.isLine,attributes:Object.keys(o.geometry?.attributes||{}),vertices:o.geometry?.attributes.position?.count,indices:o.geometry?.index?.count,geometry:o.geometry?.type,transparent:m.transparent,depthWrite:m.depthWrite,blending:m.blending,opacity:u.uOpacity?.value??m.opacity,color:u.uColor?.value?.getHexString?.()??m.color?.getHexString?.(),time:u.uTime?.value,shader:(m.vertexShader||'')+'\n'+(m.fragmentShader||'')});}});return {at:performance.now(),objectNames,meshes};});
const snap=async name=>page.screenshot({path:new URL(name+'.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});
async function stageBounds(label) {
  const result=await page.evaluate(()=>{
    const inspect=OpsMap.__inspect(), stage=document.querySelector('#aeDetail .dstage').getBoundingClientRect(), view=document.querySelector('#view-ops').getBoundingClientRect();
    const css=getComputedStyle(document.querySelector('#view-ops .ae-top'));
    return {stage:{left:stage.left,right:stage.right,top:stage.top,bottom:stage.bottom,width:stage.width,height:stage.height},view:{left:view.left,top:view.top,width:view.width,height:view.height},inset:inspect.cols,clip:inspect.engine.canvas.style.clipPath,headerHidden:css.visibility==='hidden',detailHub:inspect.engine.detailHub,layerCount:inspect.engine.layers.length};
  });
  assert.equal(result.view.left,0,label+' fills browser width, with no old rail');
  assert.equal(result.view.top,0,label+' fills browser height');
  assert(result.stage.width>200 && result.stage.height>220,label+' has meaningful visible 3D stage');
  assert(result.headerHidden,label+' hides overview header');
  const expected=[result.stage.left,result.view.width-result.stage.right,result.stage.top,result.view.height-result.stage.bottom];
  expected.forEach((n,i)=>assert(Math.abs(n-result.inset[i])<2,label+' exact four-side inset '+i));
  assert(result.clip.startsWith('inset('),label+' real WebGL canvas is clipped to stage');
  assert(result.layerCount>0,label+' has projected exploded layers');
  return result;
}
try {
  await page.goto(base+'/memory-gateway-dashboard.html#ops',{waitUntil:'load'});
  await page.waitForFunction(()=>typeof OpsMap!=='undefined' && (OpsMap.__inspect?.().state.noGL || (OpsMap.__inspect?.().engine && OpsMap.__inspect().world?.hubs.length)),null,{timeout:20000});
  assert.equal(await page.evaluate(()=>!!OpsMap.__inspect().state.noGL),false,'real WebGL engine must initialize, not silently fall back to 2D: '+consoleProblems.join('; '));
  await page.waitForFunction(()=>document.querySelectorAll('.ops-remotion canvas').length===1,{},{timeout:30000});
  const webgl=await page.evaluate(()=>{const c=document.querySelector('.ops-remotion canvas'),gl=c.getContext('webgl2')||c.getContext('webgl');return gl?{version:gl.getParameter(gl.VERSION),renderer:gl.getParameter(gl.RENDERER),lost:gl.isContextLost()}:null;});
  assert(webgl && !webgl.lost,'an actual non-lost WebGL context renders the Remotion canvas');
  const before=await page.evaluate(()=>({time:OpsMap.__inspect().engine.motionTime,angle:OpsMap.__inspect().engine.frameSpinAngle}));
  await page.waitForFunction(t=>OpsMap.__inspect().engine.motionTime>t+500,before.time,{timeout:30000});
  const after=await page.evaluate(()=>({time:OpsMap.__inspect().engine.motionTime,angle:OpsMap.__inspect().engine.frameSpinAngle}));
  assert.notEqual(before.angle,after.angle,'whole assembly rotates on Remotion timeline');
  assert(loaded.includes(200),'actual Remotion bundle loads from existing service');
  assert.equal(await page.locator('.ae-agent').count(),3,'three readable Agent cards');
  assert.equal(await page.locator('#aeTurbo').count(),0,'obsolete turbo control is removed');
  await page.locator('#aeSpeedPlus').click();
  await page.locator('#aeSpeedPlus').click();
  assert.equal(await page.evaluate(()=>OpsMap.__inspect().engine.rotationSpeed),1.5625,'speed increases cumulatively');
  await page.locator('#aeSpeedMinus').click();
  assert.equal(await page.evaluate(()=>OpsMap.__inspect().engine.rotationSpeed),1.25,'speed decreases from current setting');
  await page.locator('#aeSpeedNormal').click();
  assert.equal(await page.evaluate(()=>OpsMap.__inspect().engine.rotationSpeed),1,'normal restores baseline');
  assert.equal(await page.locator('#aeSpeedOut').textContent(),'1×');
  await page.locator('#aeDemo').click();
  await page.waitForFunction(()=>document.querySelectorAll('.ae-demo-status canvas').length===2);
  const readDemo=()=>({time:OpsMap.__inspect().engine.motionTime,panels:[...document.querySelectorAll('.ae-col')].map(col=>({scan:col.style.getPropertyValue('--demo-scan'),canvas:col.querySelector('.ae-demo-status canvas')?.toDataURL(),status:col.querySelector('.ae-demo-status')?.textContent}))});
  const demoBefore=await page.evaluate(readDemo);
  await page.waitForFunction(t=>OpsMap.__inspect().engine.motionTime>t+600,demoBefore.time,{timeout:30000});
  const demoAfter=await page.evaluate(readDemo);
  assert.equal(demoAfter.panels.length,2);
  demoAfter.panels.forEach((panel,i)=>{
    assert.notEqual(panel.scan,demoBefore.panels[i].scan,'panel scan follows scene time '+i);
    assert.notEqual(panel.canvas,demoBefore.panels[i].canvas,'panel canvas animates '+i);
    assert(panel.status.includes('演示画面 · 不计入真实统计'),'panel clearly identifies demo '+i);
  });
  await snap('ops-collaboration-demo');
  await page.locator('#aeDemo').click();
  assert.equal(await page.locator('.ae-demo-status').count(),0,'stopping removes both demo panels');
  assert.equal(await page.locator('.demo-row-active').count(),0,'stopping removes row highlights');
  await snap('ops-overview');
  await page.locator('.ae-agent[data-agent="claude-code"]').click();
  await page.waitForFunction(()=>OpsMap.__inspect().engine.layers.length>0 && document.querySelector('#detailLayers')?.children.length>0,{},{timeout:30000});
  await page.waitForFunction(()=>OpsMap.__inspect().engine.motionTime>0);
  // Allow the Remotion-driven camera flight to finish, then inspect the actual geometry projections.
  const flightAt=await page.evaluate(()=>OpsMap.__inspect().engine.motionTime);
  await page.waitForFunction(t=>OpsMap.__inspect().engine.motionTime>t+2200,flightAt,{timeout:30000});
  const desktop=await stageBounds('desktop Agent');
  assert.equal(await page.locator('[data-session]').count(),20,'all loaded sessions, not 16 GPU samples');
  assert.equal(await page.locator('.dleaf').count(),200,'all 8 files plus memory/spawn per session, not GPU leaf samples');
  await page.locator('[data-session]').first().click();
  assert.equal(await page.locator('[data-session].on').count(),1,'session selection works');
  await snap('ops-agent-desktop');
  const screenshots={desktop};
  for(const [width,height,name] of [[900,800,'medium'],[390,844,'mobile']]) {
    await page.setViewportSize({width,height});
    const at=await page.evaluate(()=>OpsMap.__inspect().engine.motionTime);
    await page.waitForFunction(t=>OpsMap.__inspect().engine.motionTime>t+1300,at,{timeout:30000});
    screenshots[name]=await stageBounds(name+' Agent');
    await snap('ops-agent-'+name);
  }
  assert.equal(await page.locator('button.dclose').count(), 0, 'analysis exits only through Escape');
  await page.evaluate(()=>{
    const canvas=document.querySelector('#opsCanvas');
    canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:1,clientY:1}));
    canvas.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,clientX:1,clientY:1}));
  });
  assert.equal(await page.evaluate(()=>document.body.classList.contains('ops-detail')),true,'blank click and double click preserve analysis');
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(()=>document.body.classList.contains('ops-detail')),false,'closing restores layout');
  assert.equal(await page.evaluate(()=>OpsMap.__inspect().engine.canvas.style.clipPath),'','closing clears clip');
  await page.setViewportSize({width:1782,height:940});
  await page.evaluate(()=>OpsMap.__inspect().engine.resetView());
  await page.locator('#aeMini').click();
  await page.waitForFunction(()=>OpsMap.__inspect().engine.focused==='core',{},{timeout:15000});
  const coreAt=await page.evaluate(()=>OpsMap.__inspect().engine.motionTime);
  await page.waitForFunction(t=>OpsMap.__inspect().engine.motionTime>t+2400,coreAt,{timeout:30000});
  screenshots.core=await stageBounds('core');
  await snap('ops-core-desktop');
  await page.keyboard.press('Escape');
  await page.evaluate(()=>{Views.go('star');StarMode.set('uni');});
  await page.waitForFunction(()=>document.querySelector('#view-star .uni-gl'),{},{timeout:30000});
  // Let rendered orbit position and trunk endpoints advance, not just module loading.
  await page.waitForTimeout(3000);
  const universeBefore=await universeInspection();
  await snap('universe-star-links');
  await page.waitForTimeout(400);
  const universeAfter=await universeInspection();
  await snap('universe-star-links-flow-400ms');
  screenshots.universe={before:universeBefore,after:universeAfter,fixtureInspectionOnly:true};
  const assertCleanNetwork=inspection=>{
    assert(inspection,'actual universe scene is available through fixture-only inspection');
    assert.equal(inspection.objectNames.filter(name=>/memory-network-glass|envelope/i.test(name)).length,0,'clean network has no glass or envelope objects, including hidden objects');
    const stars=inspection.meshes.filter(o=>o.isPoints&&o.attributes.includes('aPhase')&&o.attributes.includes('aHi')&&o.vertices===4);
    assert.equal(stars.length,5,'five clusters each preserve all four actual synthetic memory stars');
    assert(stars.every(o=>o.transparent&&!o.depthWrite&&o.blending===2&&o.shader.includes('gl_PointCoord')&&o.shader.includes('exp(-r2')),'memory stars retain transparent additive Gaussian glow shaders');
  };
  assertCleanNetwork(universeAfter);
  assert(!universeAfter.meshes.some(o=>o.parent==='gateway-team-trunk'),'thin gateway→team trunk lines are gone; the stream band carries the link');
  // Identity labels are intentionally hidden; click the real projected planet instead.
  await page.evaluate(()=>{const planet=Uni.U.gals.flatMap(g=>g.planets||[]).find(p=>p.name==='验收身份 1');const p=planet?._p;if(!p)throw new Error('identity planet projection missing');const canvas=document.querySelector('#uni'),r=canvas.getBoundingClientRect();const init={bubbles:true,pointerId:1,clientX:r.left+p.x,clientY:r.top+p.y};canvas.setPointerCapture=()=>{};canvas.dispatchEvent(new PointerEvent('pointerdown',init));canvas.dispatchEvent(new PointerEvent('pointerup',init));});
  await page.waitForFunction(()=>document.querySelector('#view-star').classList.contains('uv-exp'),null,{timeout:15000});
  await page.waitForTimeout(3200);
  const expandedBefore=await universeInspection();
  assertCleanNetwork(expandedBefore);
  await snap('universe-expanded-planet');
  await page.waitForTimeout(400);
  const expandedAfter=await universeInspection();
  assertCleanNetwork(expandedAfter);
  assert(expandedAfter.meshes.some((o,i)=>o.shader?.includes('uniform float uTime, uBase')&&Number.isFinite(o.time)&&o.time>expandedBefore.meshes[i]?.time),'clean expanded star-link flow uniforms advance');
  screenshots.universeExpanded={before:expandedBefore,after:expandedAfter,fixtureInspectionOnly:true};
  await snap('universe-expanded-flow-400ms');
  assert.equal(await page.locator('#uvList .uv-row').count(),4,'expanded planet exposes all four synthetic memories');
  assert.equal(blockedWrites.length,0,'visual acceptance performs no writes');
  assert.deepEqual(errors,[],'no uncaught page errors');
  await writeFile(new URL('report.json',output),JSON.stringify({url:base,fixturesOnly:true,passed:true,sourceHashes,staticSourceHashes,webgl,remotion:{before,after},screenshots,consoleProblems,errors,interceptedAPIs,blockedWrites},null,2));
  console.log('Browser WebGL acceptance OK: Remotion, whole-ring rotation, Agent cards, complete detail lists, desktop/medium/mobile stage, core, restore, universe links. Screenshots in run/visual-acceptance.');
} catch(e) {
  await snap('failure').catch(()=>{});
  const diagnostics=await page.evaluate(()=>({ops:typeof OpsMap,inspect:typeof OpsMap!=='undefined'&&!!OpsMap.__inspect,body:document.body.className,detail:document.querySelector('#aeDetail')?.className,gl:document.querySelectorAll('.ops-remotion canvas').length})).catch(()=>null);
  await writeFile(new URL('report.json',output),JSON.stringify({url:base,fixturesOnly:true,passed:false,failure:e.stack,diagnostics,sourceHashes,staticSourceHashes,consoleProblems,errors,interceptedAPIs,blockedWrites},null,2));
  console.error('Browser acceptance failed:',e.message,'unique page errors:',JSON.stringify(errors.slice(0,10)));
  throw e;
} finally {await context.close();await browser.close();}
