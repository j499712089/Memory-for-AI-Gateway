import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {chromium} from '../run/browser-tools/node_modules/playwright-core/index.mjs';
const html = await readFile(new URL('../web/memory-gateway-dashboard.html', import.meta.url), 'utf8');
const css = html.match(/<style>([\s\S]*?)<\/style>/)[1];
const header = html.slice(html.indexOf('<div class="ae-top">'), html.indexOf('<aside class="ae-col ae-left">'));
const browser = await chromium.launch({headless:true, executablePath:'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'});
try {
  const page = await browser.newPage();
  await page.setContent(`<style>${css}</style><section id="view-ops" style="position:relative;width:100vw;height:100vh">${header}<aside class="ae-col ae-left"></aside></section>`);
  let checks=0;
  for(const width of [1837,1600,1366,1200,1024,768,600,390]) {
    await page.setViewportSize({width,height:800});
    const result=await page.evaluate(()=>{
      const host=document.querySelector('#view-ops'), header=host.querySelector('.ae-top');
      host.style.setProperty('--ops-header-bottom',`${header.getBoundingClientRect().height+14}px`);
      const buttons=[...host.querySelectorAll('.ae-tr button')];
      const boxes=buttons.map(b=>({id:b.id,...Object.fromEntries(['left','right','top','bottom','width','height'].map(k=>[k,b.getBoundingClientRect()[k]])),scroll:b.scrollWidth,client:b.clientWidth}));
      return {boxes,header:header.getBoundingClientRect().bottom,side:host.querySelector('.ae-col').getBoundingClientRect().top};
    });
    for(const b of result.boxes){
      assert(b.left>=0&&b.right<=width,`${width}: ${b.id} inside viewport`);
      assert(b.scroll<=b.client+1,`${width}: ${b.id} text fits`);
      for(const c of result.boxes.filter(c=>c.id!==b.id)) assert(!(b.left<c.right&&b.right>c.left&&b.top<c.bottom&&b.bottom>c.top),`${width}: ${b.id}/${c.id} overlap`);
    }
    assert(result.side>=result.header+13,'panels below wrapping header');
    checks++;
  }
  for(const [label,destination] of [['MEMORY','librarian'],['SESSIONS','timeline'],['MODELS','keys'],['ROUTING','channels'],['AI AGENTS','ops']]) assert(html.includes(`data-ops-destination="${destination}">${label}</button>`));
  assert(html.includes('else Views.go(destination)'));
  console.log(`${checks} Chromium header widths passed: no clipped controls, no overlaps, navigation wired`);
}finally{await browser.close();}
