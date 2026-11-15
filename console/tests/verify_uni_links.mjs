// Offline verification for world-anchored gateway/team links. No WebGL, server, or live data.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const source = await readFile(new URL('../web/uni3d.js', import.meta.url), 'utf8');
assert.match(source, /function createTrunk\(color = networkColor/);
assert.match(source, /function updateTrunk\(route, source, target/);
assert.match(source, /source\.getWorldPosition\(route\.source\)/);
assert.match(source, /target\.getWorldPosition\(route\.target\)/);
assert.ok(!source.includes('const startRadius ='), 'center anchors are not trimmed to body edges');
assert.match(source, /g\.home\.set\(Math\.cos\(g\.ang\)/, 'orbital world position stays current');
assert.match(source, /route\.curve\.v0\.copy\(route\.source\)/);
assert.match(source, /route\.curve\.v2\.copy\(route\.target\)/);
assert.match(source, /exp \? 0 : routeMat\.uniforms\.uLevel\.value/, 'links are distinct from expanded orbit layout');
assert.match(source, /float core=1\.0-smoothstep/, 'bright continuous line core');
assert.match(source, /for \(let i = 0; i < 5; i\+\+\)/, 'moving points plus endpoint samples');
assert.match(source, /const u = i < 2 \? i :/, 'stable endpoint lights and flowing points');
assert.match(source, /clip\.xy \+= normal\*vSide\*1\.5\/uViewport/, 'three-pixel total link ribbon');
assert.match(source, /clamp\(aSize \* aHi \* uScale \/ max\(1\.0, -mv\.z\), 4\.5, 9\.0\)/, 'small readable endpoint/flow points');
assert.match(source, /const SUN_R = 235/, 'physical stellar radius increased without inflating the halo');
assert.match(source, /uColor\*halo\*\.18/, 'restrained palette-colored link halo');
assert.match(source, /const all = LINKS\.filter\(/, 'relationship links still come only from input LINKS');
assert.match(source, /const E = constellationEdges\(pts\)/, 'constellation scaffolding remains separate');

// Execute the production route update with moving/scaled parents, rather than a duplicate formula.
const THREE = await import('../web/vendor/three/build/three.module.min.js');
const updateSource = source.slice(source.indexOf('function updateTrunk('), source.indexOf('/* ================================================================== */', source.indexOf('function updateTrunk(')));
const update = new Function(`${updateSource}; return updateTrunk;`)();
const parent = new THREE.Group(), a = new THREE.Object3D(), b = new THREE.Object3D();
parent.position.set(30, -20, 70); parent.scale.setScalar(2); parent.add(a, b);
a.position.set(10, 20, 30); b.position.set(800, -40, 60);
const vector = () => new THREE.Vector3();
const route = { source: vector(), target: vector(), direction: vector(), sample: vector(), group: new THREE.Group(), curve: new THREE.QuadraticBezierCurve3(), material: { uniforms: { uViewport: { value: new THREE.Vector2() }, uLevel: {}, uTime: {} } }, points: { geometry: new THREE.BufferGeometry(), material: { uniforms: { uScale: {}, uTime: {}, uLevel: {} } } } };
route.points.geometry.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(15), 3));
for (const shift of [0, 120]) {
  parent.position.x += shift; parent.updateMatrixWorld(true);
  update(route, a, b, 100, 2, 1800, 940, 1, .3);
  assert.ok(route.curve.v0.distanceTo(a.getWorldPosition(vector())) < 1e-9);
  assert.ok(route.curve.v2.distanceTo(b.getWorldPosition(vector())) < 1e-9);
}
route.points.geometry.dispose();
console.log('Universe links OK: world endpoints, orbital tracking, continuous core, flowing points, edge terminals, separated relationship/obit lines (offline only)');
