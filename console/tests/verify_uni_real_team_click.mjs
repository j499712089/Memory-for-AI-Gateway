// Read-only production-data regression: clicking the 作家金库 team body opens its team-public archive.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
const app = 'http://127.0.0.1:8200/';
const keyText = fs.readFileSync('F:/memory_plus/gateway/BOOTSTRAP_CONFIG.txt', 'utf8');
const key = keyText.match(/gw_[A-Za-z0-9_]+/)?.[0];
assert.ok(key, 'bootstrap key unavailable');
const response = await fetch(app + 'api/memory/universe', { headers: { authorization: `Bearer ${key}` } });
assert.equal(response.status, 200, 'read-only universe request failed');
const payload = await response.json();
const team = payload.teams.find(item => item.slug === 'zuojia-jinku');
assert.ok(team, '作家金库 team missing from live universe');
const identityIds = new Set(payload.identity_card_list.filter(item => item.team_id === team.id).map(item => item.id));
const teamPublicCount = payload.cards.filter(card => card.team_id === team.id && !identityIds.has(card.owner)).length;
assert.ok(teamPublicCount > 0, '作家金库 has no team-public archive cards');

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH, args: ['--enable-unsafe-swiftshader'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
const writes = [];
page.on('pageerror', error => errors.push(String(error)));
page.on('requestfailed', request => { if (!request.url().includes('/api/memory/vector/status')) errors.push(`${request.url()} ${request.failure()?.errorText || ''}`); });
await page.route('**/*', async route => {
  const request = route.request();
  const url = request.url();
  if (url.includes('/api/memory/universe')) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) });
  if (request.method() !== 'GET' && request.method() !== 'HEAD' && url.includes('/api/')) { writes.push(`${request.method()} ${url}`); return route.abort(); }
  if (request.resourceType() === 'document') {
    const res = await route.fetch();
    let html = await res.text();
    const seam = `\n<script>window.__realTeam = ${JSON.stringify(team.id)}; window.__realTeamName = ${JSON.stringify(team.name)}; window.__teamProbe = () => { const g = Uni.U.gals.find(x => x.id === window.__realTeam); const r = [...document.querySelectorAll('#view-star canvas')].find(x => x.getBoundingClientRect().width > 100)?.getBoundingClientRect(); return g && g._p && r ? { x: r.left + g._p.x, y: r.top + g._p.y, localX:g._p.x, localY:g._p.y, kind:g.kind } : null; }; </script>\n`;
    html = html.replace('</body>', seam + '</body>');
    const needle = '  function render3(now) {';
    assert.ok(html.includes(needle), 'render3 test seam missing');
    html = html.replace(needle, `  window.__freezeTeamTest = () => { if (G3) G3.controls.autoRotate = false; };\n${needle}`);
    const headers = { ...res.headers() }; delete headers['content-length']; delete headers['content-encoding'];
    return route.fulfill({ status: res.status(), headers, body: html });
  }
  return route.continue();
});

try {
  await page.goto(app, { waitUntil: 'domcontentloaded', timeout: 90000 });
  await page.waitForFunction(() => typeof Uni !== 'undefined' && Uni.U, null, { timeout: 90000 });
  await page.evaluate(() => { document.querySelector('[data-view="star"]')?.click(); document.querySelector('#modeSeg button[data-mode="uni"]')?.click(); });
  await page.waitForFunction(() => document.querySelector('#view-star canvas.uni-gl') && window.__teamProbe?.(), null, { timeout: 90000 });
  await page.evaluate(() => window.__freezeTeamTest());
  await page.waitForTimeout(250);
  const target = await page.evaluate(() => window.__teamProbe());
  assert.ok(target && target.kind === 'team', `team body projection unavailable: ${JSON.stringify(target)}`);
  await page.mouse.click(target.x, target.y);
  await page.waitForFunction(() => document.querySelector('.uv')?.classList.contains('exp'), null, { timeout: 30000 });
  const result = await page.evaluate(() => ({ crumb: document.querySelector('#uvCrumbName')?.textContent, cardPanelOpen: document.body.classList.contains('dw-open'), listRows: document.querySelectorAll('#uvList .uv-row').length, heading: document.querySelector('#uvPlanetInfo')?.innerText.replace(/\\s+/g, ' ').slice(0, 160) }));
  assert.ok(result.crumb?.includes('团队公共'), `wrong archive selected: ${JSON.stringify(result)}`);
  assert.equal(result.cardPanelOpen, false, 'team-body click opened a memory editor');
  assert.ok(result.listRows > 0, `team archive list is empty: ${JSON.stringify(result)}`);
  assert.deepEqual(writes, [], `fixture attempted writes: ${JSON.stringify(writes)}`);
  assert.deepEqual(errors, [], `browser errors: ${JSON.stringify(errors)}`);
  await page.screenshot({ path: 'run/uni-scale/real-zuojia-jinku-expanded.png' });
  console.log(JSON.stringify({ team: team.name, teamId: team.id, teamPublicCount, click: target, ...result, screenshot: 'run/uni-scale/real-zuojia-jinku-expanded.png', writes: writes.length, errors }, null, 2));
} finally {
  await browser.close();
}
