// Real Chromium layout regression using the served terminal and synthetic text only.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {chromium} from '../run/browser-tools/node_modules/playwright-core/index.mjs';
const base = 'http://127.0.0.1:8200';
const source = await readFile(new URL('../web/ops-terminal.js', import.meta.url), 'utf8');
const served = await (await fetch(base + '/ops-terminal.js?v=center-layout-20261027')).text();
assert.equal(served.replaceAll('\r\n', '\n'), source.replaceAll('\r\n', '\n'), 'service serves changed terminal');
const dashboard = await (await fetch(base + '/memory-gateway-dashboard.html')).text();
assert(dashboard.includes("import('/ops-terminal.js?v=center-layout-20261027')"), 'dashboard bypasses stale module cache');
const browser = await chromium.launch({headless:true,executablePath:'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'});
try {
  const page = await browser.newPage();
  await page.setContent(`<style>body{margin:0}#view-ops{position:relative;width:100vw;height:100vh}.ae-col{position:absolute;top:58px;bottom:40px;width:300px}.ae-left{left:14px}.ae-right{right:14px;width:340px}@media(max-width:1200px){.ae-left{width:250px}.ae-right{width:280px}}.hide-l .ae-left,.hide-r .ae-right{visibility:hidden}</style><div id="view-ops"><aside class="ae-col ae-left"></aside><aside class="ae-col ae-right"></aside></div>`);
  await page.evaluate(async code => {
    const {createOpsTerminal} = await import(URL.createObjectURL(new Blob([code], {type:'text/javascript'})));
    window.terminal = createOpsTerminal({host:document.querySelector('#view-ops')});
    window.terminal.update({events:[{kind:'tool',text:'read · synthetic-layout-test.py',at:1,agent:'test'}],now:0});
  }, served);
  let checks = 0;
  for (const width of [1782,1440,1200,1033,901,900,808,600,390]) {
    await page.setViewportSize({width,height:800});
    for (const state of ['', 'hide-l', 'hide-r', 'hide-l hide-r']) {
      await page.evaluate(state => document.querySelector('#view-ops').className = state, state);
      const box = await page.evaluate(() => {
        const host = document.querySelector('#view-ops');
        const node = host.querySelector('[id^="ops-terminal-"]');
        const b = node.getBoundingClientRect();
        const left = host.querySelector('.ae-left').getBoundingClientRect();
        const right = host.querySelector('.ae-right').getBoundingClientRect();
        return {visible:getComputedStyle(node).display !== 'none', x:b.left, y:b.top, right:b.right, width:b.width,
          leftEdge:host.classList.contains('hide-l') ? 28 : left.right,
          rightEdge:host.classList.contains('hide-r') ? innerWidth-28 : right.left,
          sidebarLeft:right.left, mapBottom:innerHeight-right.bottom};
      });
      assert.equal(box.visible, width > 900, `${width}/${state} visibility`);
      if (box.visible) {
        assert(box.width > 0 && box.width <= 640, 'bounded terminal width');
        // The terminal belongs in the upper-right blank region, not centered over the map.
        const gutter = width > 1200 ? 16 : 14;
        const safeLeft = box.leftEdge + (state.includes('hide-l') ? 0 : gutter);
        const safeRight = box.rightEdge - (state.includes('hide-r') ? 0 : gutter);
        assert(box.x >= safeLeft - 1, `${width}/${state}: terminal remains inside map bounds`);
        if (!state.includes('hide-r')) {
          assert(box.right <= safeRight + 1, `${width}/${state}: terminal stays inside right-safe boundary`);
          assert(box.right < box.sidebarLeft - 10, `${width}/${state}: terminal avoids right sidebar`);
        } else {
          // When the right panel is hidden, the terminal is allowed to reclaim that blank space.
          assert(box.right >= width - 20, `${width}/${state}: terminal uses upper-right blank area`);
        }
        assert(box.y >= 50 && box.y < 80, `${width}/${state}: terminal remains in upper-right region (y=${box.y})`);
      }
      assert.equal(box.mapBottom,40,'terminal does not shrink the universe sidebar');
      checks++;
    }
  }
  await page.evaluate(() => window.terminal.dispose());
  assert.equal(await page.locator('[id^="ops-terminal-"]').count(),0,'cleanup removes styles and panel');
  console.log(`${checks} Chromium terminal layout checks passed; served assets verified`);
} finally { await browser.close(); }
