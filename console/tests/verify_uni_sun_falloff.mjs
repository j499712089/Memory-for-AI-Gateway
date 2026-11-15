// Evaluate the gateway galaxy's radial falloff and flare policy offline, without WebGL or live data.
// (The solid sun sphere / corona plane this used to check were replaced by the particle galaxy.)
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
const source = await readFile(new URL('../web/uni3d.js', import.meta.url), 'utf8');
const radius = Number(source.match(/const SUN_R = ([\d.]+);/)[1]);
const galR = Number(source.match(/const GAL_R = ([\d.]+);/)[1]);
assert.ok(radius >= 230 && radius <= 240, 'nucleus radius used by trunks and flare sizing');
assert.ok(galR > radius * 2.5 && galR < 1050, 'galaxy disc is larger than the nucleus and inside the first team orbit');
assert.ok(!source.includes('new THREE.SphereGeometry(SUN_R'), 'no solid sun sphere');
assert.ok(!source.includes('coronaMaterial'), 'no corona plane');
const expression = source.match(/const galaxyFalloff = r => ([^;]+);/)[1];
const falloff = new Function('r', 'GAL_R', `return ${expression};`);
let previous = Infinity;
for (let i = 0; i <= 2000; i++) {
  const light = falloff(i / 2000 * galR * 1.5, galR);
  assert.ok(Number.isFinite(light) && light >= 0 && light <= previous, 'radial light monotonically fades');
  previous = light;
}
assert.equal(falloff(0, galR), 1);
assert.ok(falloff(galR * .5, galR) < .35 && falloff(galR, galR) < .1, 'bright centre, faint outer disc');
assert.equal(falloff(galR * 1.35, galR), 0, 'finite fade at the disc edge');
const flare = source.slice(source.indexOf('  function flare('), source.indexOf('  /* ---------- 随数据重建'));
assert.ok(!flare.includes('shock(core'), 'no large expanding stellar ring');
assert.ok(flare.includes('dur: 650'), 'brief local flare');
assert.ok(flare.includes('sunFlare = Math.min(1.6'), 'flare energy is capped');
// 网关到各团队的细直线主干已去掉，连接只由星云气流带表达
assert.ok(!source.includes('gateway-team-trunk') && !source.includes('createTrunk'), 'no thin gateway-to-team trunk line');
console.log('Universe galaxy falloff OK: monotone radial falloff, finite disc edge, brief capped nucleus flare, no trunk line (offline only)');
