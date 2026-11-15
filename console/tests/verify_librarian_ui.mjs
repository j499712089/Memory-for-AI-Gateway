// 记忆管理员页：三种提炼模式说明 + 模型路由编辑器（真实 GET，PATCH 被拦截不落库）
import assert from 'node:assert/strict';
import { mkdir, writeFile, readFile } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const ROOT = path.resolve(import.meta.dirname, '..');
const OUT = path.join(ROOT, 'run', 'librarian-ui');
const BASE = 'http://127.0.0.1:8200';
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE || 'playwright-core').href);

const cfgText = await readFile('F:\\memory_plus\\gateway\\BOOTSTRAP_CONFIG.txt', 'utf8');
const KEY = (cfgText.match(/API Key:\s*(\S+)/) || [])[1];
assert.ok(KEY, '读不到 bootstrap key');

await mkdir(OUT, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_PATH || undefined,
  args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const pagesErrors = [];
page.on('pageerror', e => pagesErrors.push(String(e)));
await page.addInitScript(k => localStorage.setItem('mgw.apiKey', k), KEY);

let saved = null;
const fetchedModels = [];
await page.route('**/api/memory/vector/config', async route => {
  const req = route.request();
  if (req.method() === 'GET') return route.continue();
  saved = JSON.parse(req.postData() || '{}');
  await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true }) });
});
await page.route('**/api/upstream-channels/fetch-models', async route => {
  fetchedModels.push(JSON.parse(route.request().postData() || '{}'));
  await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, models: ['deepseek-flash', 'gpt-6.1-sol'] }) });
});

await page.goto(BASE + '/memory-gateway-dashboard.html', { waitUntil: 'domcontentloaded' });
await page.waitForSelector('.rail-btn[data-view="librarian"]', { timeout: 30000 });
await page.click('.rail-btn[data-view="librarian"]');
await page.waitForSelector('#lbModeHelp .lb-help-it', { timeout: 30000 });
await page.waitForFunction(() => document.querySelectorAll('#lbRoutes .lb-route').length > 0, null, { timeout: 30000 });

const help = await page.$$eval('#lbModeHelp .lb-help-it', els => els.map(e => ({
  mode: e.dataset.v, title: e.querySelector('b').textContent.trim(), on: e.classList.contains('on'),
  text: e.querySelector('span').textContent.trim(),
})));
assert.equal(help.length, 3, '三种模式都要有说明');
assert.deepEqual(help.map(h => h.mode), ['auto', 'llm', 'rule']);
assert.equal(help.filter(h => h.on).length, 1, '只有当前模式高亮');
for (const h of help) assert.ok(h.text.length > 20, `${h.mode} 说明太短`);

const channel = await page.textContent('#lbStatus dl.kv dd:nth-of-type(5)').catch(() => '');
const rows = await page.$$eval('#lbRoutes .lb-route', els => els.map(e => ({
  ch: e.querySelector('.lb-route-ch').value,
  chText: e.querySelector('.lb-route-ch').selectedOptions[0]?.textContent.trim() || '',
  model: e.querySelector('.lb-route-md').value,
})));
assert.ok(rows.length >= 1, '至少要显示当前路由');
assert.ok(/deepseek-flash/.test(rows[0].model), '第一条路由应是 deepseek-flash：' + rows[0].model);

await page.click('#lbRouteAdd');
await page.waitForFunction(() => document.querySelectorAll('#lbRoutes .lb-route').length === 2, null, { timeout: 5000 });
await page.fill('#lbRoutes .lb-route:nth-child(2) .lb-route-md', 'gpt-6.1-sol');
await page.click('#lbRouteSave');
await page.waitForFunction(() => window.__savedDone === true, null, { timeout: 1500 }).catch(() => {});
await page.waitForTimeout(400);

assert.ok(saved, '保存路由应发出 PATCH /api/memory/vector/config');
assert.ok(Array.isArray(saved.routes), 'PATCH 里应带 routes 数组');
assert.equal(saved.routes.length, 2, '应保存两条路由，实际 ' + JSON.stringify(saved.routes));
assert.equal(saved.routes[0].channel_id, rows[0].ch, '第一条通道保持原样');
assert.equal(saved.routes[0].model, rows[0].model, '第一条模型保持原样');
assert.equal(saved.routes[1].model, 'gpt-6.1-sol', '第二条模型应是新填的');

await page.evaluate(() => document.querySelector('#lbRoot').scrollIntoView({ block: 'start' }));
await page.waitForTimeout(200);
await page.screenshot({ path: path.join(OUT, 'librarian-top.png') });
await page.evaluate(() => document.querySelector('#lbRoutes').scrollIntoView({ block: 'center' }));
await page.waitForTimeout(200);
await page.screenshot({ path: path.join(OUT, 'librarian-mode-routes.png'), fullPage: false });
const shot = path.join(OUT, 'librarian-page.png');
await page.screenshot({ path: shot, fullPage: true });

const report = { stage: 'ok', channelLine: (channel || '').trim(), help, rows, saved, fetchedModels, pagesErrors, shot };
await writeFile(path.join(OUT, 'librarian-ui.json'), JSON.stringify(report, null, 2));
console.log('Librarian UI OK: 三种模式说明可见，路由新增/顺序/保存请求体正确');
console.log(JSON.stringify({ rows, saved, pagesErrors }, null, 2));
await browser.close();
