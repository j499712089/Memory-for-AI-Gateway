// Browser acceptance for dynamic universe ingestion. API requests are synthetic GETs only.
import assert from 'node:assert/strict';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
const digest=text=>createHash('sha256').update(text).digest('hex');
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE?pathToFileURL(process.env.PLAYWRIGHT_MODULE).href:'playwright-core');
const base=process.env.VISUAL_BASE||'http://127.0.0.1:8200';
const output=new URL('../run/uni-ingestion/',import.meta.url);
await mkdir(output,{recursive:true});
const teams=[{id:'team-ingest',name:'Ingestion Fixture Team',slug:'INGEST',memory_count:2}];
const identity_card_list=[{id:'identity-ingest',name:'Ingestion Fixture Identity',team_id:'team-ingest',team_name:'Ingestion Fixture Team'}];
const historical={id:'memory-history',title:'Historical fixture memory',content:'Loaded before ingestion; must not animate as new.',kind:'fact',team_id:'team-ingest',owner:'identity-ingest',modified:'2026-01-01T00:00:00Z',importance:2,keywords:[]};
const incoming={id:'memory-incoming',title:'Incoming fixture memory',content:'Injected after the initial universe snapshot.',kind:'decision',team_id:'team-ingest',owner:'identity-ingest',modified:'2026-11-02T00:00:00Z',importance:3,keywords:[]};
const links=[];
const identity_cards=Object.fromEntries(identity_card_list.map(c=>[c.id,c.name]));
let injected=false;
let universeReads=0;
const currentUniverse=()=>({teams,identity_card_list,identity_cards,cards:injected?[historical,incoming]:[historical],links});
const assets={total:2,teams:[{id:'team-ingest',name:'Ingestion Fixture Team',memory_count:2,public_count:0,cards:[{id:'identity-ingest',name:'Ingestion Fixture Identity',memory_count:2,role:'fixture'}]}],public:{memory_count:0},unassigned:{memory_count:0,note:''}};
const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||undefined,args:['--enable-webgl','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
const context=await browser.newContext({viewport:{width:1782,height:940},deviceScaleFactor:1});
const page=await context.newPage();
const pageErrors=[],blockedWrites=[],apiLog=[],consoleErrors=[];
page.on('pageerror',e=>pageErrors.push(e.stack||e.message));
page.on('console',m=>{if(m.type()==='error')consoleErrors.push(m.text());});
await context.route('**/*',async route=>{
  const req=route.request(),url=new URL(req.url());
  if(req.method()!=='GET'){blockedWrites.push({path:url.pathname,method:req.method()});return route.abort();}
  if(url.origin!==new URL(base).origin)return route.abort();
  if(url.pathname==='/uni3d.js'){
    let js=await readFile(new URL('../web/uni3d.js',import.meta.url),'utf8');
    const seam='return { setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc';
    assert(js.includes(seam),'engine inspection seam matches production source');
    js=js.replace(seam,'return { __inspect: () => ({scene, camera}), setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc');
    return route.fulfill({status:200,contentType:'text/javascript',body:js});
  }
  if(url.pathname==='/memory-gateway-dashboard.html'){
    let html=await readFile(new URL('../web/memory-gateway-dashboard.html',import.meta.url),'utf8');
    const seam='    activeCards: () => (U.data && U.data.identity_card_list) || [],';
    assert(html.includes(seam),'universe inspection seam matches dashboard source');
    html=html.replace(seam,'    __inspect: () => G3?.__inspect(),\n'+seam);
    return route.fulfill({status:200,contentType:'text/html',body:html});
  }
  if(url.pathname.startsWith('/api/')||/\/v1\//.test(url.pathname)){
    apiLog.push({path:url.pathname,method:req.method()});
    let data={};
    if(url.pathname==='/api/teams')data={teams};
    else if(url.pathname==='/api/memory/graph')data={nodes:[],links:[],teams};
    else if(url.pathname==='/api/memory/universe'){universeReads++;data=currentUniverse();}
    else if(url.pathname==='/api/memory/assets')data=assets;
    else if(url.pathname==='/api/agent/local-sessions')data={agents:[],sessions:[],hour_keys:[],events:[],relations:[],routes:[],summary:{}};
    else if(url.pathname==='/api/agent/live')data={active:[],stale:[],recent:[],tool_calls:[],summary:{active_count:0,stale_count:0}};
    else if(url.pathname==='/api/agent/client-sessions')data={clients:[],sessions:[]};
    else if(url.pathname==='/api/memory/events')data={events:[],watermark:'ingestion-fixture'};
    else if(url.pathname==='/api/system/health')data={overall:'good',limited:true,services:[],supervisor:{},vector:{}};
    else if(/^\/api\/memory\/cards\//.test(url.pathname))data={};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
  }
  return route.continue();
});
const snap=async name=>page.screenshot({path:new URL(name+'.png',output).pathname.replace(/^\/([A-Z]:)/,'$1')});
try{
  await page.goto(base+'/memory-gateway-dashboard.html#star');
  await page.evaluate(()=>{Views.go('star');StarMode.set('uni');});
  await page.waitForFunction(()=>Uni.U.cards.some(c=>c.id==='memory-history')&&document.querySelector('.uni-gl'),null,{timeout:60000});
  await page.waitForTimeout(1800);
  const baselineReads=universeReads;
  await page.waitForTimeout(2100);
  const baselineState=await page.evaluate(()=>{let flight=0,arrival=0;Uni.__inspect?.().scene?.traverse(o=>{if(o.name==='memory-ingestion-flight'&&o.userData?.memoryId==='memory-history')flight++;if(o.name==='memory-ingestion-arrival'&&o.userData?.memoryId==='memory-history')arrival++;});return {cards:Uni.U.cards.map(c=>c.id),flight,arrival};});
  assert(universeReads>baselineReads,'baseline also exercised repeated unchanged polling');
  assert.deepEqual(baselineState.cards,['memory-history']);
  assert.equal(baselineState.flight,0,'initial historical card does not replay a flight');
  assert.equal(baselineState.arrival,0,'initial historical card does not replay an arrival');
  assert.equal(await page.evaluate(()=>Uni.U.cards.some(c=>c.id==='memory-incoming')),false,'historical initial snapshot must not contain the incoming card');
  const initialAnimationCount=await page.evaluate(()=>{let count=0;Uni.__inspect?.().scene?.traverse(o=>{if((o.name==='memory-ingestion-flight'||o.name==='memory-ingestion-arrival')&&o.userData?.memoryId==='memory-history')count++;});return count;});
  assert.equal(initialAnimationCount,0,'initial historical card does not trigger ingestion animation');
  const anchorChecks=await page.evaluate(()=>{const scene=Uni.__inspect().scene;scene.updateMatrixWorld(true);const core=scene.getObjectByName('gateway-galaxy')?.parent,team=scene.getObjectByName('team-nebula')?.parent?.parent,trunkCount=scene.getObjectByName('gateway-team-trunk')?1:0;if(!core||!team)throw new Error('missing world anchor objects');const coreWorld=core.getWorldPosition(core.position.clone()),teamWorld=team.getWorldPosition(team.position.clone());const streams=[];scene.traverse(o=>{if(o.name==='nebula-stream'&&o.material?.uniforms?.uA&&o.material.uniforms.uB.value.distanceTo(coreWorld)<.001)streams.push(o);});return {trunkCount,streamCount:streams.length,streamSourceError:streams[0]?.material.uniforms.uA.value.distanceTo(teamWorld),streamTargetError:streams[0]?.material.uniforms.uB.value.distanceTo(coreWorld)};});
  assert.equal(anchorChecks.trunkCount,0,'thin gateway→team trunk line is gone (the stream band carries the link)');
  assert.equal(anchorChecks.streamCount,1,'team to core stream exists');
  for(const key of ['streamSourceError','streamTargetError'])assert(anchorChecks[key]<.001,key+' matches actual world center');
  await snap('overview-before-ingest');

  // The next universe poll sees a new card only after this explicit fixture transition.
  const readsBeforeInjection=universeReads;
  injected=true;
  const flightSeen=await page.waitForFunction(()=>{let found=false;Uni.__inspect?.().scene?.traverse(o=>{if(o.name==='memory-ingestion-flight'&&o.userData?.memoryId==='memory-incoming')found=true;});return found;},null,{timeout:20000,polling:50}).then(()=>true).catch(()=>false);
  assert(flightSeen,'in-flight object observed');
  const flightSnapshot=async()=>page.evaluate(()=>{const hits=[];Uni.__inspect?.().scene?.traverse(o=>{if(o.name==='memory-ingestion-flight'&&o.userData?.memoryId==='memory-incoming')hits.push(o);});return hits.length;});
  const flightCount=await flightSnapshot();
  assert(flightCount>0,'named flight exists for incoming card');
  // 截图在软件渲染下要几秒，到站闪光可能在截图期间就结束：先开始盯闪光，再截飞行图
  const arrivalWatch=page.waitForFunction(()=>{let found=false;Uni.__inspect?.().scene?.traverse(o=>{if(o.name==='memory-ingestion-arrival'&&o.userData?.memoryId==='memory-incoming')found=true;});return found;},null,{timeout:15000,polling:50}).then(()=>true).catch(()=>false);
  await snap('ingest-flight');
  const arrivalSeen=await arrivalWatch;
  assert(arrivalSeen,'named arrival pulse observed for incoming card');
  await snap('ingest-arrived');
  assert(universeReads>readsBeforeInjection,'universe polling fetched the injected snapshot');
  const result=await page.evaluate(()=>{const scene=Uni.__inspect?.().scene;const find=name=>{const hits=[];scene?.traverse(o=>{if(o.name===name&&o.userData?.memoryId==='memory-incoming')hits.push({name:o.name,id:o.userData.memoryId,visible:o.visible});});return hits;};return {cards:Uni.U.cards.map(c=>c.id),sceneNames:scene?.children?.map(o=>o.name)||[],flight:find('memory-ingestion-flight'),arrival:find('memory-ingestion-arrival'),incoming:Uni.U.cards.find(c=>c.id==='memory-incoming')?._p||null};});
  assert(flightSeen,'new card produces named in-flight scene object');
  assert(arrivalSeen,'new card produced the named arrival pulse before the screenshot');

  // With no further fixture changes, polling must not retrigger a new-ingest transition.
  const stableReads=universeReads;
  await page.waitForTimeout(2200);
  const stableState=await page.evaluate(()=>{const scene=Uni.__inspect?.().scene;const hits=[];scene?.traverse(o=>{if(o.name==='memory-ingestion-flight'&&o.userData?.memoryId==='memory-incoming')hits.push(o.userData.memoryId);});return {cards:Uni.U.cards.map(c=>c.id),flightCount:hits.length,arrival:scene?.getObjectByName('memory-ingestion-arrival')?.userData?.memoryId||null};});
  assert.deepEqual(stableState.cards,result.cards,'stable snapshots do not duplicate or remove cards');
  assert.equal(stableState.flightCount,0,'flight has completed within stable observation window');
  assert.equal(stableState.arrival,null,'arrival pulse expires without replay on unchanged polling');
  assert(universeReads>stableReads,'unchanged fixture was polled again');
  await snap('ingest-stable');

  await page.evaluate(()=>{CardPanel.open('memory-incoming');});
  await page.locator('#cpTitle').waitFor({state:'visible'});
  await page.locator('#cpContent').fill('Unsaved ingestion fixture edit');
  assert.equal(await page.locator('#cpSave').isEnabled(),true,'editing incoming card enables save without submitting');
  assert.equal(await page.locator('.uv-card:visible').count(),0,'identity labels remain hidden');
  await snap('ingest-editor-labels');

  assert.deepEqual(blockedWrites,[],'no non-GET API requests');
  assert.deepEqual(pageErrors,[],'no uncaught page errors');
  assert.deepEqual(consoleErrors,[],'no browser console errors');
  await writeFile(new URL('report.json',output),JSON.stringify({passed:true,checks:['initial historical card never triggers animation across unchanged polls','injected card is observed in named in-flight object','injected card is observed in named arrival pulse','stable polls do not replay flight','incoming card opens editable panel','identity labels hidden'],universeReads,apiRequests:apiLog,pageErrors,consoleErrors,blockedWrites,incomingSceneNames:result.sceneNames,flightCount,anchorChecks,incomingProjectedPosition:result.incoming},null,2));
  console.log('Universe ingestion browser acceptance OK');
}catch(error){
  await snap('failure').catch(()=>{});
  await writeFile(new URL('report.json',output),JSON.stringify({passed:false,error:error.stack||String(error),universeReads,apiRequests:apiLog,pageErrors,consoleErrors,blockedWrites},null,2));
  throw error;
}finally{await browser.close();}
