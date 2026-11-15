// Offline verification for the particle galaxy (gateway) and nebula clusters (teams / identity cards).
// Executes the real generators from web/uni3d.js with real Three math; no WebGL, server, or live data.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import * as THREE from '../web/vendor/three/build/three.module.min.js';

const source = await readFile(new URL('../web/uni3d.js', import.meta.url), 'utf8');
// Old solid planet / sun visuals are gone.
for (const gone of ['function planetMaterial', 'function sunMaterial', 'function coronaMaterial', 'function prominenceMaterial', 'function windMaterial', 'saturn-thin-ring', 'new THREE.SphereGeometry(Rp']) assert.ok(!source.includes(gone), 'removed: ' + gone);

// Pull the helper block (rng/hashf + particle generators) out of the module and run it.
const hash = source.match(/const hashf = ([^\n]+);/)[1];
const rngSrc = source.match(/function rng\(seed\) \{[^\n]+\n/)[0];
const block = source.slice(source.indexOf('function dustMaterial()'), source.indexOf('// 轨道上走的金色小火花'));
const { galaxyPoints, nebulaPoints, galaxyFalloff, GAL_R, dustMaterial } = new Function('THREE', 'V', 'TAU',
  `const hashf=${hash}; ${rngSrc}${block}; return { galaxyPoints, nebulaPoints, galaxyFalloff, GAL_R, dustMaterial };`)(THREE, THREE.Vector3, Math.PI * 2);

// Shared additive particle material: per-point size/colour/phase, distance attenuation, energy cap.
const mat = dustMaterial();
assert.equal(mat.blending, THREE.AdditiveBlending); assert.equal(mat.depthWrite, false);
for (const a of ['aSize', 'aColor', 'aPhase', 'aBright', 'aSpin', 'aCore']) assert.ok(mat.vertexShader.includes('attribute float ' + a) || mat.vertexShader.includes('attribute vec3 ' + a), a);
assert.match(mat.vertexShader, /if \(px > uCap\) \{ e \*= uCap \/ px; px = uCap; \}/, 'close-up energy cap');
assert.match(mat.vertexShader, /if \(px < 1\.5\)/, 'sub-pixel energy folding');
assert.match(mat.fragmentShader, /exp\(-r2 \* 9\.0\)/, 'soft gaussian sprite');

const radial = (pts, stride = 3) => { const p = pts.geometry.attributes.position.array, out = []; for (let i = 0; i < p.length; i += stride) out.push(Math.hypot(p[i], p[i + 1], p[i + 2])); return out; };
const attr = (pts, k) => Array.from(pts.geometry.attributes[k].array);

// Galaxy: golden, dense bright nucleus, spiral arms reaching the disc edge, monotone falloff.
const gal = galaxyPoints(7).points(mat), n = gal.geometry.attributes.position.count;
assert.ok(n > 30000 && n < 80000, 'galaxy particle budget ' + n);
let prev = Infinity; for (let r = 0; r <= GAL_R * 1.4; r += 5) { const f = galaxyFalloff(r); assert.ok(f >= 0 && f <= prev + 1e-12, 'galaxy falloff monotone'); prev = f; }
assert.equal(galaxyFalloff(GAL_R * 1.4), 0, 'disc ends');
const rr = radial(gal), br = attr(gal, 'aBright'), col = attr(gal, 'aColor');
const energy = (lo, hi) => rr.reduce((s, r, i) => s + (r >= lo && r < hi ? br[i] : 0), 0) / (Math.PI * (hi * hi - lo * lo));
assert.ok(energy(0, 60) > 8 * energy(300, 500), 'nucleus far brighter per area than the arms');
assert.ok(rr.filter(r => r > GAL_R * .6).length > n * .08, 'arms/dust extend to the outer disc');
let warm = 0; for (let i = 0; i < n; i++) if (col[i * 3] >= col[i * 3 + 1] && col[i * 3 + 1] >= col[i * 3 + 2]) warm++;
assert.ok(warm / n > .97, 'galaxy palette is gold (r >= g >= b)');
// Arm structure: angular histogram in an annulus is strongly non-uniform (two arms), not a uniform disc.
const p = gal.geometry.attributes.position.array, bins = new Array(24).fill(0);
for (let i = 0; i < n; i++) { const x = p[i * 3], z = p[i * 3 + 2], r = Math.hypot(x, z); if (r > 300 && r < 500) bins[Math.floor(((Math.atan2(z, x) + Math.PI) / (Math.PI * 2)) * 24) % 24]++; }
assert.ok(Math.max(...bins) > 2.2 * Math.min(...bins), 'spiral arms concentrate dust');
assert.ok(attr(gal, 'aCore').some(v => v === 1) && attr(gal, 'aSpin').some(v => v > 0), 'flaring nucleus and rotation');

// Nebula: bright white-hot concentrated centre, colour body, sparse dispersing edge (steep falloff, not a uniform ball).
const R = 200, neb = nebulaPoints(new THREE.Color(.28, .56, 1), R, .37, 4000).points(mat);
const nr = radial(neb), nb = attr(neb, 'aBright'), nc = attr(neb, 'aColor'), N = nr.length;
assert.ok(N > 3000 && N < 6000, 'nebula particle budget');
const shell = (lo, hi) => { let e = 0, c = 0; nr.forEach((r, i) => { if (r >= lo * R && r < hi * R) { e += nb[i]; c++; } }); return { e: e / (4 / 3 * Math.PI * ((hi * R) ** 3 - (lo * R) ** 3)), c }; };
const inner = shell(0, .08), mid = shell(.2, .35), outer = shell(.5, .9);
assert.ok(inner.e > 15 * mid.e && mid.e > 15 * outer.e, 'energy density falls off steeply with radius');
assert.ok(outer.c > N * .04, 'edge is sparse but present (dispersing filaments)');
const whiteness = i => Math.min(nc[i * 3], nc[i * 3 + 1], nc[i * 3 + 2]) / Math.max(nc[i * 3], nc[i * 3 + 1], nc[i * 3 + 2]);
const avgW = sel => { let s = 0, c = 0; nr.forEach((r, i) => { if (sel(r)) { s += whiteness(i); c++; } }); return s / c; };
assert.ok(avgW(r => r < .05 * R) > avgW(r => r > .4 * R) + .15 && avgW(r => r > .4 * R) < .5, 'white-hot core, coloured outskirts');
// Irregular: the cloud is not spherically symmetric (filament directions differ by octant).
const oct = new Array(8).fill(0), q = neb.geometry.attributes.position.array;
nr.forEach((r, i) => { if (r > .3 * R) oct[(q[i * 3] > 0) + 2 * (q[i * 3 + 1] > 0) + 4 * (q[i * 3 + 2] > 0)]++; });
assert.ok(Math.max(...oct) > 1.6 * Math.min(...oct), 'feathery, irregular filaments');
// Different seeds give different shapes; same seed is stable.
const a1 = nebulaPoints(new THREE.Color(1, .4, .8), R, .1, 2000).points(mat).geometry.attributes.position.array;
const a2 = nebulaPoints(new THREE.Color(1, .4, .8), R, .1, 2000).points(mat).geometry.attributes.position.array;
const a3 = nebulaPoints(new THREE.Color(1, .4, .8), R, .9, 2000).points(mat).geometry.attributes.position.array;
assert.deepEqual(Array.from(a1), Array.from(a2)); assert.notDeepEqual(Array.from(a1), Array.from(a3));

// Wiring: gateway is the galaxy, teams and identity cards are nebulae, orbits carry gold sparks.
assert.match(source, /galaxyPoints\(7\)\.points\(galMat\)/);
assert.match(source, /nebulaPoints\(hue, Rp \* NEB_TEAM/, 'team nebula');
assert.match(source, /nebulaPoints\(hue, mR \* NEB_CARD/, 'identity-card nebula');
assert.match(source, /new THREE\.Points\(sg, sparkMat\)/, 'orbit sparks');
assert.match(source, /galMat\.uniforms\.uFlare\.value = sunFlare/, 'meteor flare lights the nucleus');
assert.match(source, /new THREE\.Points\(galaxy\.geometry, m\)/, 'expanded gateway reuses galaxy geometry');
console.log(`Universe galaxy/nebula styles OK: galaxy ${n} particles (gold, spiral arms, monotone falloff), nebula steep falloff + white core + irregular filaments (offline only)`);
