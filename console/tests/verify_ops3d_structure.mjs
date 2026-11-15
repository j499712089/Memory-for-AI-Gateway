// Offline structural regressions: real vendored Three.js geometry/math, no WebGL,
// browser, HTTP requests, backend, or local Agent/session records are involved.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const THREE = await import(new URL('../web/vendor/three/build/three.module.min.js', import.meta.url));
const source = await readFile(new URL('../web/ops3d.js', import.meta.url), 'utf8');
const geometrySource = (await readFile(new URL('../web/vendor/three/addons/utils/BufferGeometryUtils.js', import.meta.url), 'utf8'))
  .replace("from 'three'", `from '${new URL('../web/vendor/three/build/three.module.min.js', import.meta.url).href}'`);
const { mergeGeometries } = await import('data:text/javascript;base64,' + Buffer.from(geometrySource).toString('base64'));
const controlSource = (await readFile(new URL('../web/vendor/three/addons/controls/OrbitControls.js', import.meta.url), 'utf8'))
  .replace("from 'three'", `from '${new URL('../web/vendor/three/build/three.module.min.js', import.meta.url).href}'`);
const { OrbitControls } = await import('data:text/javascript;base64,' + Buffer.from(controlSource).toString('base64'));

const gradient = () => ({ addColorStop() {} });
function canvas() {
  const calls = [];
  const context = new Proxy({ createRadialGradient: gradient, createLinearGradient: gradient, measureText: s => ({ width: String(s).length * 15 }),
    fillText(text) { calls.push({text:String(text),font:this.font,color:this.fillStyle}); },
    drawImage(image) { if (image.textCalls) calls.push(...image.textCalls); }, clearRect() { calls.length = 0; } },
    { get: (target, key) => key in target ? target[key] : () => {} });
  return { width: 1, height: 1, style: {}, textCalls:calls, getContext: () => context, remove() { this.removed = true; } };
}
const documentBefore = globalThis.document;
globalThis.document = { createElement: name => { assert.equal(name, 'canvas'); return canvas(); } };
const performanceBefore = globalThis.performance;
let scene, camera, renders = 0, tick = performance.now();
globalThis.performance = { now: () => tick };
class Renderer {
  capabilities = { isWebGL2: true };
  domElement = canvas();
  pixelRatio = 1;
  setPixelRatio(value) { this.pixelRatio = value; }
  getPixelRatio() { return this.pixelRatio; }
  setSize() {}
  dispose() {}
}
const eventTarget = { addEventListener() {}, removeEventListener() {} };
const input = { ...eventTarget, style: {}, getRootNode: () => eventTarget, clientWidth: 1440, clientHeight: 900 };
class Composer {
  addPass(pass) { if (pass.scene) { scene = pass.scene; camera = pass.camera; } }
  setPixelRatio() {}
  setSize() {}
  render() { scene.updateMatrixWorld(); renders++; }
}
class RenderPass { constructor(s, c) { this.scene = s; this.camera = c; } }
class ShaderPass { material = { uniforms: { resolution: { value: new THREE.Vector2() } } }; }
class Pass {}
const skies = new Set();
const createSky = s => { const root = new THREE.Group(); s.add(root); skies.add(root); return { update() {} }; };
// Replace only platform imports. The unmodified engine body constructs every hub,
// orbit, shader attribute, ring and leaf using the production geometry utilities.
const create = new Function('THREE', 'OrbitControls', 'EffectComposer', 'RenderPass', 'UnrealBloomPass', 'OutputPass', 'ShaderPass', 'FXAAShader', 'mergeGeometries', 'createSky', 'NOISE',
  source.replace(/^import .*;\r?\n/gm, '').replace('export async function createOps3D', 'async function createOps3D') + '\nreturn createOps3D;');
const createOps3D = create({ ...THREE, WebGLRenderer: Renderer }, OrbitControls, Composer, RenderPass, Pass, Pass, ShaderPass, {}, mergeGeometries, createSky, '');
const engine = await createOps3D({ host: { insertBefore() {}, firstChild: null }, input });
engine.resize(1440, 900, 1);
assert.equal(engine.detailHub, null);
assert.equal(engine.enterDetail('missing'), false);
assert.equal(engine.exitDetail(), false);

function world(states = [], leaves = true) {
  const hubs = ['alpha', 'beta', 'gamma'].map((id, i) => {
    const ang = -Math.PI / 2 + i / 3 * Math.PI * 2;
    return { kind: 'hub', id: 'hub:' + id, a: { id, name: id.toUpperCase(), sessions: i === 0 ? states.length : 1, running: i === 0 ? states.filter(x => x === 'running').length : 0 },
      col: ['#46dceb', '#65b5f5', '#7fa8cb'][i], ang, x: Math.cos(ang) * 400, y: 0, z: Math.sin(ang) * 400, gw: true };
  });
  const sess = [];
  for (const [i, h] of hubs.entries()) for (const [j, state] of (i === 0 ? states : ['idle']).entries()) {
    const o = { kind: 'session', id: h.a.id + ':session-' + j, hub: h, col: h.col, x: h.x, y: 0, z: h.z,
      s: { state, title: 'Synthetic ' + state, tool_calls: j * 3 }, leaves: [] };
    if (leaves) o.leaves = ['file', 'mem', 'spawn'].map(kind => ({ kind, label: 'synthetic-' + kind, parent: o, x: h.x, y: 0, z: h.z }));
    sess.push(o);
  }
  const rels = states.length ? [{ a: sess[0].id, b: sess.at(-1).id, A: sess[0], B: sess.at(-1), kind: 'file', cross: true }] : [];
  return { hubs, sess, rels, byKey: new Map(sess.map(o => [o.id, o])), core: { kind: 'core', id: 'core', x: 0, y: 0, z: 0 } };
}
function frame(st = {}, count = 1) { for (let i = 0; i < count; i++) { tick += 100; engine.render(tick, st); } }
const dyn = () => scene.getObjectByName('ops-dyn');
const frameSpin = () => scene.getObjectByName('ops-frame-spin');
const rootFor = id => dyn().children.find(o => o.userData.hubId === id);
const effectivelyVisible = o => { for (; o; o = o.parent) if (!o.visible) return false; return true; };
function assertIsolated(w, id) {
  for (const root of scene.children) assert.equal(root.visible, skies.has(root) || root === frameSpin(), 'only background and selected-agent frame survive detail');
  for (const root of frameSpin().children) assert.equal(root.visible, root === dyn(), 'detail hides frame siblings outside dynamic Agent content');
  for (const root of dyn().children) assert.equal(root.visible, root.userData.hubId === id, 'no outer ring, pipeline, remote hub or transient effect leaks');
  assert.equal(w.core._q, null, 'hidden central core is not pickable');
  assert.equal(w.core._R, 0);
  for (const h of w.hubs) if (h.id !== id) assert.equal(h._q, null, 'hidden hub is not pickable');
  for (const o of w.sess) {
    assert.equal(o._rq, null, 'hidden outer ring is not pickable');
    if (o.hub.id !== id) { assert.equal(o._q, null); for (const lf of o.leaves) assert.equal(lf._q, null); }
  }
  assert.deepEqual(engine.sectors, []);
}
function assertGeometry(w, orbitCount) {
  const h = w.hubs[0], pg = rootFor(h.id), mine = w.sess.filter(o => o.hub === h);
  const sat = [];
  const nucleus = pg.getObjectByName('agent-nebula-nucleus'); assert.ok(nucleus, 'every Agent has its own neural core');
  const nucleusPoints = nucleus.children.find(o => o.isPoints); assert.ok(nucleusPoints.geometry.attributes.position.count > 320);
  nucleusPoints.geometry.computeBoundingBox();
  const extent = nucleusPoints.geometry.boundingBox.getSize(new THREE.Vector3());
  assert.ok(extent.x > 15 && extent.y > 15 && extent.z > 15, 'neural core has volume in all three axes');
  assert.ok(pg.getObjectByName('agent-turbine-rotor')); assert.ok(pg.getObjectByName('agent-turbine-stator'));
  assert.ok(pg.getObjectByName('agent-assembly-guides'));
  pg.traverse(o => { if (o.geometry?.attributes.aLive) sat.push(o); });
  assert.equal(sat.length, orbitCount ? 1 : 0);
  assert.equal(mine.length, sat.reduce((n, s) => n + s.geometry.attributes.position.count, 0));
  if (mine.length >= 3) {
    const bounds = new THREE.Box3().setFromPoints(mine.map(o => o._loc));
    const spread = bounds.getSize(new THREE.Vector3());
    assert.ok(spread.x > 20 && spread.y > 20 && spread.z > 20, 'dialogue nodes occupy all three dimensions rather than a flat orbit');
  }
  for (const o of mine) {
    for (const leaf of o.leaves) assert.ok(Math.abs(leaf._loc.y - o._loc.y) <= 2.001, 'leaf follows its dialogue node height');
  }
  const layers = [...new Set(mine.map(o => o._lay))].sort();
  assert.deepEqual(layers, Array.from({ length: orbitCount }, (_, i) => i + 1), 'session layers do not overlap the core at zero');
  for (const o of mine) {
    assert.equal(o._legs[0].l0, 0);
    assert.equal(o._legs.at(-1).l1, o._lay, 'pulse and mesh endpoints use the same layer');
    for (const lf of o.leaves) assert.equal(lf._lay, orbitCount + 1, 'all file/memory outputs get a separate upper layer');
  }
  for (const s of sat) assert.deepEqual([...new Set(s.geometry.attributes.aLay.array)].sort(), layers);
  pg.traverse(o => {
    const attr = o.geometry?.attributes;
    if (!attr) return;
    for (const [key, a] of Object.entries(attr)) {
      assert.ok([...a.array].every(Number.isFinite), `${o.type}.${key} has finite geometry`);
      assert.equal(a.count, attr.position.count, `${key} attribute count matches positions`);
    }
  });
  assert.ok([...pg.children].length > 0);
}

try {
  // Empty Agent and every populated subset of active/idle/done rows, including
  // idle-only and done-only single-orbit worlds that previously threw at [3].
  const subsets = [[], ['running'], ['active'], ['idle'], ['done'], ['running', 'idle'], ['running', 'done'], ['idle', 'done'], ['running', 'idle', 'done'], ['running', 'active', 'idle', 'done']];
  for (const states of subsets) {
    const orbitCount = new Set(states.map(s => s === 'active' ? 'running' : s)).size;
    const w = world(states); engine.setWorld(w); frame({}, 2); assertGeometry(w, orbitCount);
    const overview = new Map(); scene.traverse(o => overview.set(o, o.visible));
    engine.controls.autoRotate = false;
    const priorPosition = camera.position.clone(), priorTarget = engine.controls.target.clone();
    assert.equal(engine.enterDetail(w.hubs[0].id), true);
    assert.equal(engine.detailHub, w.hubs[0].id);
    assert.equal(engine.focused, w.hubs[0].id); assert.equal(engine.exploded, w.hubs[0].id);
    assertIsolated(w, w.hubs[0].id); frame({ inset: [260, 330, 140, 60], focus: w.sess[0]?.id }, 24);
    assertIsolated(w, w.hubs[0].id);
    assert.equal(camera.view.offsetX, 35, 'detail centers within the supplied sidebar gutters');
    assert.equal(camera.view.offsetY, -40, 'detail centers below the measured header');
    assert.equal(engine.canvas.style.clipPath, 'inset(140px 330px 60px 260px)', 'all four measured stage edges clip exactly');
    assert.ok(engine.layers.every(L => L.hubId === w.hubs[0].id && Number.isFinite(L.x) && Number.isFinite(L.y)));
    assert.deepEqual(engine.layers.map(L => L.lay), [-2, -1, 0, ...Array.from({ length: orbitCount }, (_, i) => i + 1), ...(states.length ? [orbitCount + 1] : [])]);
    const assertMaterialAnchors = () => {
      const selected = w.sess.filter(o => o.hub === w.hubs[0]);
      for (const L of engine.layers.filter(L => L.lay > 0)) {
        const anchor = selected.find(o => o._lay === L.lay) || selected.flatMap(o => o.leaves).find(lf => lf._lay === L.lay);
        assert.ok(anchor?._q, `layer ${L.lay} has a material anchor`);
        assert.ok(Math.hypot(L.x - anchor._q.x, L.y - anchor._q.y) < 1e-6, `layer ${L.lay} follows its actual session/leaf position`);
      }
    };
    assertMaterialAnchors();
    const anchorBefore = engine.layers.find(L => L.lay > 0);
    const priorAnchor = anchorBefore && {x:anchorBefore.x,y:anchorBefore.y};
    frame({ inset: [260, 330, 140, 60], focus: w.sess[0]?.id }, 4);
    assertMaterialAnchors();
    if (priorAnchor) {
      const anchorAfter = engine.layers.find(L => L.lay > 0);
      assert.ok(Math.hypot(anchorAfter.x-priorAnchor.x,anchorAfter.y-priorAnchor.y) > .01, 'material anchor moves with the rotating hierarchy');
    }
    for (const o of w.sess.filter(o => o.hub === w.hubs[0])) {
      assert.ok(o._q?.on, 'all selected session nodes project');
      assert.ok(o._q.x > 260 && o._q.x < 1110 && o._q.y > 140 && o._q.y < 840, 'selected session nodes fit the central detail viewport');
      for (const lf of o.leaves) assert.ok(lf._q?.on, 'selected file/memory leaves project');
    }
    for (const L of engine.layers) assert.ok(L.x >= 0 && L.x < 1440 && L.y >= 0 && L.y < 900, 'layer anchors fit the viewport');
    assert.equal(engine.enterDetail('alpha'), true, 'agent-id alias is accepted');
    assert.equal(engine.enterDetail('missing'), false, 'bad id preserves the current detail');
    assert.equal(engine.detailHub, w.hubs[0].id);
    assert.equal(engine.exitDetail(), true);
    assert.equal(engine.canvas.style.clipPath, '', 'Agent return removes stage clipping immediately');
    frame({}, 16);
    assert.equal(engine.detailHub, null); assert.equal(engine.exploded, null); assert.deepEqual(engine.layers, []);
    for (const [o, visible] of overview) assert.equal(o.visible, visible, 'exit restores original visibility, not an unconditional show');
    assert.ok(camera.position.distanceTo(priorPosition) < 1e-6, `exit returns to previous camera: drift=${camera.position.distanceTo(priorPosition)}, auto=${engine.controls.autoRotate}, states=${states}`);
    assert.ok(engine.controls.target.distanceTo(priorTarget) < 1e-6, 'exit returns to previous orbit target');
    assert.equal(engine.sectors.length, 3);
  }

  // Isolation survives feed, channel, live-effect and world rebuilds. No real
  // records are loaded: these are synthetic object graphs generated above.
  let w = world(['running', 'idle', 'done']); engine.setWorld(w); frame({}, 2);
  const angleBeforeCollab = engine.frameSpinAngle;
  engine.demo(1800); frame({}, 8);
  assert.ok(engine.frameSpinAngle > angleBeforeCollab, 'collaboration advances the unified frame rotation');
  const angleBeforeDetail = engine.frameSpinAngle;
  const hiddenBeforeEntry = frameSpin().children.find(o => o !== dyn()); hiddenBeforeEntry.visible = false;
  engine.enterDetail('alpha'); frame({}, 20);
  assert.equal(engine.frameSpinAngle, angleBeforeDetail, 'detail keeps the exploded frame orientation stable');
  engine.setChannels([{ a: w.sess[0].id, b: w.sess.at(-1).id }]);
  engine.setFeed([{ at: '2026-01-01T00:00:00Z', kind: 'tool', agent: 'alpha', text: 'synthetic command' }]);
  for (const kind of ['prompt', 'reply', 'tool', 'memory', 'collab', 'message']) engine.pulse(kind, w.sess[0].id, w.sess.at(-1).id);
  frame({ focus: w.sess[0].id }, 3); assertIsolated(w, 'hub:alpha');
  const exBefore = rootFor('hub:alpha').children.find(o => o.type === 'Group').children.find(o => o.type === 'Group');
  assert.ok(exBefore);
  w = world(['running', 'active', 'idle', 'done']); engine.setWorld(w);
  assert.equal(engine.detailHub, 'hub:alpha'); assert.equal(engine.exploded, 'hub:alpha');
  assertIsolated(w, 'hub:alpha'); frame({}, 20); assertGeometry(w, 3);
  engine.resize(640, 1000, 1); frame({ inset: [260, 330, 140, 260] }, 20);
  assert.equal(engine.canvas.style.clipPath, 'inset(140px 330px 260px 260px)', 'narrow stages never shrink the supplied gutters');
  for (const o of w.sess.filter(o => o.hub.id === 'hub:alpha')) assert.ok(o._q.x > 260 && o._q.x < 310 && o._q.y > 140 && o._q.y < 740, 'portrait resize refits the actual narrow stage');
  frame({ inset: [0, 0, 180, 340] }, 20);
  assert.equal(camera.view.offsetY, 80, 'top/bottom-only changes refresh the camera');
  assert.equal(engine.canvas.style.clipPath, 'inset(180px 0px 340px 0px)');
  assert.equal(engine.enterDetail('beta'), true); frame({}, 20); assertIsolated(w, 'hub:beta');
  assert.ok(engine.layers.every(L => L.hubId === 'hub:beta'));
  engine.toggleExplode(); assert.equal(engine.exploded, null); assert.equal(engine.detailHub, 'hub:beta');
  engine.toggleExplode(); assert.equal(engine.exploded, 'hub:beta'); frame({}, 15);
  assert.equal(engine.unfocus(), true); frame({}, 15); assert.equal(engine.detailHub, null);
  assert.equal(hiddenBeforeEntry.visible, false, 'preexisting hidden overview root stays hidden');
  engine.enterDetail('alpha'); frame({}, 3); engine.resetView(); frame({}, 15);
  assert.equal(engine.detailHub, null); assert.equal(engine.focused, null); assert.equal(engine.exploded, null);
  engine.enterDetail('alpha'); frame({}, 15);
  const gone = world([]); gone.hubs = gone.hubs.slice(1); gone.sess = gone.sess.filter(o => o.hub.id !== 'hub:alpha'); gone.byKey = new Map(gone.sess.map(o => [o.id, o]));
  engine.setWorld(gone); frame({}, 15); assert.equal(engine.detailHub, null, 'removed selected Agent automatically exits detail');
  engine.resize(1440, 900, 1); engine.resetView(); frame({}, 20);
  for (const sec of engine.sectors) {
    const q = engine.project(Math.cos(sec.mid) * 740, 0, Math.sin(sec.mid) * 740);
    assert.equal(engine.hitRing(q.x, q.y)?.id, sec.h.id, 'continuous outer annulus selects its Agent sector');
  }
  assert.equal(engine.hitRing(0, 0), null);
  const coreToruses = [];
  scene.getObjectByName('gateway-core').traverse(o => {
    if (o.geometry?.type === 'TorusGeometry') coreToruses.push(o);
  });
  assert.deepEqual(coreToruses.map(o => o.geometry.parameters.radius), [110], 'core retains only the outer thin ring; innermost radius-96 ring is removed');
  const coreRingAngle = coreToruses[0].parent.rotation.y;
  frame({}, 4);
  assert.ok(coreToruses[0].parent.rotation.y > coreRingAngle, 'remaining core ring rotates without a removed-ring index dependency');
  const rootsBeforeCore = new Map(frameSpin().children.map(o => [o, o.visible]));
  engine.focus('core', 'core'); frame({ inset: [320, 300, 150, 80] }, 20);
  assert.equal(engine.canvas.style.clipPath, 'inset(150px 300px 80px 320px)');
  assert.equal(camera.view.offsetX, -10); assert.equal(camera.view.offsetY, -35);
  for (const L of engine.layers) assert.ok(L.x > 320 && L.x < 1140 && L.y > 150 && L.y < 820, 'all core engineering anchors fit the measured stage');
  assert.equal(engine.focused, 'core'); assert.equal(engine.layers.length, 7, 'seven engineering assembly callouts');
  assert.equal(engine.hitRing(720, 450), null, 'hidden annulus is not pickable in core view');
  for (const h of gone.hubs) assert.equal(h._q, null, 'hidden Agent cannot intercept core picking');
  assert.ok(engine.layers.some(L => L.name.includes('记忆网关')), 'legacy core focus still works');
  engine.resize(760, 850, 1); frame({ inset: [230, 250, 130, 180] }, 20);
  assert.equal(engine.canvas.style.clipPath, 'inset(130px 250px 180px 230px)');
  for (const L of engine.layers) assert.ok(L.x > 230 && L.x < 510 && L.y > 130 && L.y < 670, 'resized core fits the narrow stage');
  frame({ inset: [230, 250, 190, 120] }, 20);
  assert.equal(camera.view.offsetY, -35, 'core refreshes vertical-only stage changes');
  engine.toggleExplode(); frame({}, 12); assert.equal(engine.exploded, null);
  engine.toggleExplode(); frame({}, 12); assert.equal(engine.exploded, 'core');
  engine.resize(1440, 900, 1);
  engine.unfocus(); frame({ inset: [260, 330] }, 20);
  assert.equal(engine.canvas.style.clipPath, '', 'core return removes stage clipping');
  assert.equal(camera.view.offsetY, 0, 'two-element overview insets clear vertical offsets');
  for (const [o, visible] of rootsBeforeCore) assert.equal(o.visible, visible, 'core return restores prior visibility');
  scene.traverse(o => { if (o.geometry && o.visible) assert.ok(effectivelyVisible(o) || !o.parent.visible); });
  const bodies = [];
  scene.traverse(o => { if (o.name === 'agent-nebula-body') bodies.push(o); });
  assert.equal(bodies.length, gone.hubs.length, 'every Agent has a whole-nebula rotation group');
  const bodyBefore = bodies.map(o => ({ angle: o.rotation.y, center: o.parent.position.clone() }));
  frame({}, 10);
  bodies.forEach((body, i) => {
    assert.ok(body.rotation.y > bodyBefore[i].angle, 'whole Agent nebula keeps rotating');
    assert.ok(body.parent.position.distanceTo(bodyBefore[i].center) < 1e-9, 'self rotation cannot move the Agent center');
    assert.ok(body.getObjectByName('agent-nebula-nucleus') && body.getObjectByName('agent-nebula-envelope'), 'nucleus and envelope share the rotating body');
  });
  const semantic = scene.getObjectByName('ops-semantic-rings');
  assert.equal(semantic.children.length, 3, 'three broad rings: sessions/routes, knowledge layers, native assets');
  const printed = [
    ['sessions', 616, ['会话 · 路由'], ['SESSIONS / ROUTING']],
    ['memory', 760, ['L0 原话', 'L1 记忆卡片', 'L2 项目简报', 'L3 岗位说明'], ['RAW TEXT', 'MEMORY CARD', 'PROJECT BRIEF', 'ROLE PROFILE']],
    ['native', 906, ['原生资产'], ['NATIVE L1-L4']],
  ];
  for (const [index, ring] of semantic.children.entries()) {
    const [key, radius, chinese, english] = printed[index];
    assert.equal(ring.name, 'semantic-ring:' + key);
    const spin = ring.getObjectByName('semantic-spin:' + key);
    assert.ok(spin?.isGroup && spin.parent === ring, 'each posture group owns a separate local-axis spin group');
    const labels = []; ring.traverse(o => { if (o.isSprite && o.name.startsWith('semantic-label:')) labels.push(o); });
    assert.equal(labels.length, 0, 'semantic text is embedded in the annulus, not floating badges');      const lamps = spin.children.filter(o => o.name === 'semantic-current-lamp');
      const lampHalos = spin.children.filter(o => o.name === 'semantic-current-lamp-halo');
      assert.ok(lamps.length >= 36, 'segmented color ring has fixed-position light points');
      assert.equal(lampHalos.length, lamps.length, 'each light point has a matching soft halo');
      assert.ok(lamps.every(o => o.geometry?.type === 'SphereGeometry' && !o.material.depthWrite), 'lights stay small and do not create a filled band');
      assert.ok(lampHalos.every(o => o.isSprite && !o.material.depthWrite), 'light halos remain translucent');
      assert.ok(!spin.children.some(o => ['semantic-current-scatter', 'semantic-scatter-halo', 'semantic-edge-glow'].includes(o.name)), 'no moving arc or floating scatter remains');
      const rails = spin.children.filter(o => o.name === 'semantic-edge-light');
    assert.equal(rails.length, 4, 'two crisp edges with restrained narrow halos');
    const centers = rails.map(rail => {
      const p = rail.geometry.attributes.position;
      const inner = Math.hypot(p.getX(0), p.getZ(0)), outer = Math.hypot(p.getX(1), p.getZ(1));
      assert.ok(outer - inner < 5, 'light strip cannot become a full-width fill');
      return (inner + outer) / 2;
    });
    assert.ok(Math.abs(Math.max(...centers) - Math.min(...centers) - 64) < .001, 'empty framed band retains 64-unit width');
    const textRing = spin.children.find(o => o.isMesh && o.material?.map);
    assert.ok(textRing && textRing.geometry.attributes.uv.count > 0, 'each ring carries its own colored text texture');
    assert.deepEqual(textRing.rotation.toArray().slice(0, 3), [0, 0, 0], 'XZ text geometry is not rotated into a vertical arc');
    const positions = textRing.geometry.attributes.position;
    for (let i = 0; i < positions.count; i++) {
      assert.equal(positions.getY(i), 0, 'printed band vertices lie in their local XZ plane');
      const r = Math.hypot(positions.getX(i), positions.getZ(i));
      assert.ok(Math.abs(r - (i % 2 ? radius + 25 : radius - 20)) < .001, 'printed band follows the intended annulus radii');
    }
    const image = textRing.material.map.image;
    assert.equal(image.width, 4096); assert.equal(image.height, 192);
    for (const title of chinese) assert.equal(image.textCalls.filter(c => c.text === title && /78px/.test(c.font)).length, chinese.length === 1 ? 4 : 1, 'Chinese titles are painted in the intended annulus sectors');
    for (const title of english) assert.equal(image.textCalls.filter(c => c.text.startsWith(title + '  ') && /43px/.test(c.font)).length, english.length === 1 ? 4 : 1, 'each sector paints its English semantic label and data');
    assert.equal(new Set(image.textCalls.map(c => c.color)).size, 1, 'bilingual labels share the ring semantic color');
    assert.equal(textRing.material.toneMapped, false, 'printed labels retain stable readable color');
    assert.equal(textRing.material.map.colorSpace, THREE.SRGBColorSpace);
    assert.ok(lamps.length > 0 && lamps.every(o => Number.isFinite(o.userData.phase)), 'fixed lights create the flowing effect without a moving sweep');
  }
  // 色轮扇区（m05723）：记忆环 / 原生资产环按阶段切成不等角度的彩色弧，中心保持镂空（不是实心圆盘）。
  for (const key of ['memory', 'native']) {
    const wheel = scene.getObjectByName('semantic-color-wheel:' + key);
    assert.ok(wheel, `color wheel present on ${key}`);
    const sectors = wheel.children.filter(o => o.name === 'semantic-color-sector');
    assert.ok(sectors.length >= 4, `${key} has multiple colored sectors`);
    const halos = wheel.children.filter(o => o.name === 'semantic-sector-halo');
    assert.equal(halos.length, sectors.length * 4, 'each colored sector has faint halos on both edges');
    for (const halo of halos) assert.ok(halo.material.opacity <= .035, 'sector glow stays translucent');
    const spans = sectors.map(o => o.userData.spanDeg);
    assert.equal(new Set(spans.map(s => Math.round(s))).size, spans.length, `${key} sectors occupy unequal degrees`);
    assert.ok(Math.abs(spans.reduce((a, b) => a + b, 0) - 360) < 1e-6, `${key} sectors tile the full 360°`);
    for (const arc of sectors) {
      assert.ok(arc.userData.innerRadius > 0, `${key} colored arc is an annulus, not an opaque disk`);
      assert.ok(arc.geometry.parameters.outerRadius - arc.geometry.parameters.innerRadius <= 2, `${key} sector is a fine line without deck fill`);
      const pos = arc.geometry.attributes.position;
      let inner = Infinity;
      for (let i = 0; i < pos.count; i++) inner = Math.min(inner, Math.hypot(pos.getX(i), pos.getY(i)));
      assert.ok(inner > arc.userData.innerRadius - 1 && inner < arc.userData.innerRadius + 1, `${key} arc keeps the banded hollow center`);
      assert.equal(arc.rotation.x, -Math.PI / 2, `${key} arc lies coplanar with the XZ ring`);
      assert.ok(!arc.material.depthWrite && arc.material.transparent, `${key} arc stays a dim additive glow`);
    }
  }
  const memoryWheel = scene.getObjectByName('semantic-color-wheel:memory');
  const yellow = memoryWheel.children.find(o => o.userData?.label?.includes('记忆卡片'));
  assert.equal(Math.round(yellow.userData.startDeg), 30, 'yellow memory sector begins at 30°');
  assert.equal(Math.round(yellow.userData.spanDeg), 90, 'yellow memory sector spans 30°–120°');
  const ringMotionBefore = semantic.children.map(ring => ({ posture: ring.rotation.clone(), spin: ring.children[0].rotation.clone() }));
  frame({}, 10);
  const spinDeltas = semantic.children.map((ring, i) => {
    const before = ringMotionBefore[i], spin = ring.children[0];
    for (const axis of ['x', 'z']) assert.equal(ring.rotation[axis], 0, `ring ${i} stays coplanar on ${axis.toUpperCase()}`);
    assert.equal(ring.rotation.y, before.posture.y, 'ring wrapper remains centered while the local band spins');
    assert.equal(spin.rotation.x, before.spin.x, 'self-spin does not change local X posture');
    assert.equal(spin.rotation.z, before.spin.z, 'self-spin does not change local Z posture');
    const delta = spin.rotation.y - before.spin.y;
    assert.ok(Math.abs(delta) > 1e-7, 'each ring self-spins about local Y within the shared plane');
    return delta;
  });
  assert.ok(spinDeltas[0] > 0 && spinDeltas[1] < 0 && spinDeltas[2] > 0, 'adjacent rings self-spin in opposite directions');
  assert.ok(Math.abs(spinDeltas[0]) < Math.abs(spinDeltas[1]) && Math.abs(spinDeltas[1]) < Math.abs(spinDeltas[2]), 'all three rings have distinct self-spin speeds');
  engine.setActivity({concurrency: 0, inbound_rpm: 0});
  const idleBefore = semantic.children.map(ring => ({x: ring.rotation.x, spin: ring.children[0].rotation.y}));
  frame({}, 50); // Five seconds on the same clock as the rendered scene.
  for (const [i, ring] of semantic.children.entries()) {
    assert.equal(ring.rotation.x, 0, 'idle ring stays in the shared plane');
    assert.ok(Math.abs(ring.children[0].rotation.y - idleBefore[i].spin) > .1, 'idle self-spin remains visible on the Remotion clock');
  }
  const held = semantic.children.map(ring => ring.rotation.x);
  engine.render(tick, {}); engine.render(tick, {});
  assert.deepEqual(semantic.children.map(ring => ring.rotation.x), held, 'same paused timeline time cannot advance rotations');
  assert.ok(scene.getObjectByName('core-hud-segmented-assembly'), 'neural core retains a visible mechanical underlay');
  assert.equal(engine.setTurbo(true), true); assert.equal(engine.setTurbo(false), false, 'legacy turbo API remains compatible');
  engine.setWorld(world(['running', 'idle', 'done']));
  engine.setRotationSpeed(1); frame({}, 30);
  const speedBody = rootFor('hub:alpha').getObjectByName('agent-nebula-body');
  const normalAngle = speedBody.rotation.y; frame();
  const normalDelta = speedBody.rotation.y - normalAngle;
  assert.ok(normalDelta > 0, 'baseline rotates the whole Agent');
  const beforeSpeedChange = speedBody.rotation.y;
  engine.setRotationSpeed(4);
  assert.equal(speedBody.rotation.y, beforeSpeedChange, 'changing speed does not jump the current phase');
  frame();
  const smoothedMultiplier = 1 + 3 * (1 - Math.exp(-.1 * 5));
  assert.ok(Math.abs(engine.rotationSpeedNow - smoothedMultiplier) < 1e-9, 'new speed eases from the current speed');
  assert.ok(Math.abs((speedBody.rotation.y-beforeSpeedChange) / normalDelta - smoothedMultiplier) < 1e-8, 'rotation integrates frame delta at the smoothed speed');
  const pausedAngle = speedBody.rotation.y, pausedSpeed = engine.rotationSpeedNow;
  engine.render(tick, {}); engine.render(tick, {});
  assert.equal(speedBody.rotation.y, pausedAngle, 'paused scene cannot rotate after a speed change');
  assert.equal(engine.rotationSpeedNow, pausedSpeed, 'speed interpolation pauses with the scene clock');
  frame({}, 30);
  const fastAngle = speedBody.rotation.y; frame();
  assert.ok(Math.abs((speedBody.rotation.y-fastAngle) / normalDelta - 4) < 1e-5, 'settled 4x speed scales motion without accumulated phase jumps');
  assert.equal(engine.adjustRotationSpeed(1), 5); assert.equal(engine.adjustRotationSpeed(-1), 4);
  assert.equal(engine.setRotationSpeed(Infinity), 4); assert.equal(engine.setRotationSpeed(0), 4);
  assert.equal(engine.setRotationSpeed(1e6), 256); assert.equal(engine.setRotationSpeed(.0001), .01);
  engine.setRotationSpeed(1); frame({}, 35);
  assert.ok(Math.abs(engine.rotationSpeedNow-1) < 1e-6, 'normal speed restores the original baseline');
  assert.equal(engine.setView('front'), true, 'fixed front view starts a camera transition');
  frame({}, 20);
  const topDirection = camera.position.clone().sub(engine.controls.target).normalize();
  assert.ok(topDirection.y > .999, 'front preset looks down over the entire assembly');
  const fixedPose = camera.position.clone(), fixedTarget = engine.controls.target.clone();
  frame({}, 300);
  assert.ok(camera.position.distanceTo(fixedPose) < 1e-6, 'preset camera remains fixed beyond idle timeout');
  assert.ok(engine.controls.target.distanceTo(fixedTarget) < 1e-6);
  assert.equal(engine.controls.autoRotate, false);
  assert.equal(engine.setView('front'), true, 'repeated preset selection keeps the same view');
  frame({}, 20);
  assert.ok(camera.position.distanceTo(fixedPose) < 1e-6);
  assert.ok(!engine.exploded, 'preset selection never explodes the assembly');
  engine.setView('side'); frame({}, 20); assert.equal(engine.assemblyView, 'side');
  const sideDirection = camera.position.clone().sub(engine.controls.target).normalize();
  assert.ok(sideDirection.y > .5 && sideDirection.y < .85, 'side preset is an elevated oblique bird view');
  assert.ok(Math.abs(sideDirection.x) > .2 && Math.abs(sideDirection.z) > .2);
  assert.equal(engine.zoomAgent('beta'), true, 'Agent identity id resolves to its hub');
  frame({}, 20);
  assert.equal(engine.assemblyView, 'agent:hub:beta');
  const localTarget = engine.controls.target.clone();
  assert.ok(localTarget.length() > 100, 'local zoom aims at Agent rather than the assembly center');
  assert.equal(engine.zoomAgent('hub:beta'), true, 'hub id resolves to the same camera destination');
  frame({}, 20);
  assert.ok(engine.controls.target.distanceTo(localTarget) < 1e-6);
  assert.equal(engine.zoomAgent('missing'), false);
  engine.resetView(); frame({}, 20);
  assert.equal(engine.controls.enabled, true, 'Escape reset restores camera controls');
  engine.setActivity({concurrency: 3, inbound_rpm: 4});
  engine.resize(1440, 900, 1); frame({}, 10);
  assert.equal(engine.setTeams([{ id: 'team-a', count: 4 }]), true);
  assert.equal(engine.setTeams([{ id: 'team-a', count: 4 }]), false);
  const effects = () => scene.getObjectByName('ops-team-deposits');
  const event = (stage, id, status = 'success', extra = {}) => ({ team_id: 'team-a', stage, event_id: id, status, ...extra });
  assert.equal(engine.memoryStage(event('L0', 'history', 'success', { history: true })).reason, 'history');
  assert.equal(engine.memoryStage(event('L0', 'unknown', 'success', { team_id: 'absent' })).reason, 'unknown-team');
  assert.equal(engine.memoryStage(event('L0', 'unknown', 'success')).accepted, true, 'unknown-team rejection does not consume event');
  assert.equal(engine.memoryStage(event('L0', 'unknown', 'success')).reason, 'duplicate');
  assert.equal(engine.memoryStage(event('L1', 'missing-source', 'success', { agent_id: 'missing' })).reason, 'unknown-source');
  assert.equal(engine.memoryStage(event('L1', 'no-status', undefined, { status: undefined })).reason, 'invalid-status');
  assert.equal(engine.memoryStage(event('L8', 'bad-stage')).reason, 'invalid-stage');
  assert.equal(engine.memoryStage(event('L0', '')).reason, 'missing-event-id');
  for (const stage of ['L0', 'L1', 'L2', 'L3']) {
    assert.equal(engine.memoryStage(event(stage, stage, 'success', { agent_id: 'beta', source: 'assets' })).accepted, true);
    const packet = effects().children.at(-1);
    assert.equal(packet.userData.agent, 'beta');
    assert.equal(packet.userData.source, 'assets');
    assert.equal(packet.userData.namespace, 'knowledge');
  }
  assert.equal(new Set(effects().children.slice(-4).map(g => g.children.length)).size, 4, 'each level has a distinct satellite assembly');
  assert.equal(engine.memoryStage(event('classify', 'classify', 'completed', { namespace: 'native', source: 'jobs' })).accepted, true);
  const completed = effects().children.at(-1);
  assert.equal(engine.memoryStage(event('classify', 'classify-false', 'success', { namespace: 'native' })).reason, 'unproven-stage');
  assert.equal(engine.memoryStage(event('l3_updated', 'native-l3', 'success', { namespace: 'native', source: 'assets' })).accepted, true);
  assert.equal(effects().children.at(-1).userData.label, '团队身份');
  assert.equal(engine.memoryStage(event('L1', 'transition', 'processing')).accepted, true);
  assert.equal(engine.memoryStage(event('L1', 'transition', 'success')).accepted, true);
  assert.equal(effects().children.filter(g => g.userData.eventId === 'transition').length, 1, 'terminal event replaces in-flight pending');
  assert.equal(engine.memoryStage(event('L1', 'transition', 'failed')).reason, 'duplicate', 'late terminal conflicts cannot reverse success');
  const countBefore = scene.getObjectByName('team:team-a').userData.team.count;
  frame({}, 20);
  assert.equal(scene.getObjectByName('team:team-a').userData.team.count, countBefore, 'animations never invent counts');
  const target = scene.getObjectByName('team:team-a').children.find(o => o.isSprite).position;
  const completedHead = completed.children.find(o => o.isSprite);
  assert.ok(completedHead.position.distanceTo(target) > 100, 'job completion never arrives as persisted memory');
  assert.equal(engine.depositMemory('absent'), false); assert.equal(engine.depositMemory('team-a'), true);
  frame({}, 35);
  assert.equal(effects().children.length, 0, 'transient GPU assemblies expire');
  assert.match(source, /mountOpsTimeline/, 'Remotion mounting is preserved');
  assert.match(source, /motionTimeline\.dispose\(\)/, 'Remotion lifetime is preserved');
  // Each connected hub AND session owns one straight segment to the actual core.
  engine.resetView(); frame({}, 20);
  const connected = world(['running', 'idle']);
  connected.hubs[2].gw = false;
  connected.sess[0].gw = true;
  connected.sess.at(-1).gw = true;
  engine.setWorld(connected); frame({}, 3);
  const directMesh = () => scene.getObjectByName('gateway-direct-links');
  const expectedIds = [...connected.hubs.filter(h => h.gw), ...connected.sess.filter(s => s.gw)].map(o => o.id);
  assert.deepEqual(directMesh().userData.gatewayNodeIds, expectedIds);
  assert.equal(new Set(expectedIds).size, 4, 'unconnected siblings do not inherit gateway lines');
  const coreRoot = scene.getObjectByName('gateway-core');
  assert.ok(coreRoot, 'actual gateway core is addressable');
  const checkDirectEndpoints = () => {
    const mesh = directMesh(), position = mesh.geometry.attributes.position;
    assert.equal(position.count, expectedIds.length * 48);
    const end = coreRoot.getWorldPosition(new THREE.Vector3());
    for (const [i, id] of expectedIds.entries()) {
      const node = connected.sess.find(o => o.id === id);
      const start = node ? new THREE.Vector3(node.x, node.y, node.z) : rootFor(id).getWorldPosition(new THREE.Vector3());
      for (let j = 0; j < 48; j++) {
        const actual = mesh.localToWorld(new THREE.Vector3().fromBufferAttribute(position, i * 48 + j));
        const u = (Math.floor(j / 2) + j % 2) / 24;
        assert.ok(actual.distanceTo(start.clone().lerp(end, u)) < .003, `direct endpoint/collinearity ${id} at ${u}`);
      }
    }
  };
  checkDirectEndpoints();
  const oldPosition = new THREE.Vector3(connected.sess[0].x, connected.sess[0].y, connected.sess[0].z);
  frame({}, 25); checkDirectEndpoints();
  assert.ok(oldPosition.distanceTo(new THREE.Vector3(connected.sess[0].x, connected.sess[0].y, connected.sess[0].z)) > .1, 'connected session really moves');
  engine.focus('hub:alpha'); frame({}, 25); checkDirectEndpoints();
  engine.unfocus(); engine.resetView(); frame({}, 20);
  const coreBefore = coreRoot.getWorldPosition(new THREE.Vector3());
  assert.equal(engine.setRingView('sessions'), true); frame({}, 20);
  assert.equal(engine.setRingView('sessions'), true); frame({}, 30);
  assert.ok(engine.assemblyExplode > .9, 'whole assembly really explodes');
  assert.ok(coreBefore.distanceTo(coreRoot.getWorldPosition(new THREE.Vector3())) > 20, 'actual core moves during assembly explosion');
  checkDirectEndpoints();
  engine.resetView(); frame({}, 25); checkDirectEndpoints();
  const removedMesh = directMesh(); let disposedGeometry = 0, disposedMaterial = 0;
  removedMesh.geometry.addEventListener('dispose', () => disposedGeometry++);
  removedMesh.material.addEventListener('dispose', () => disposedMaterial++);
  engine.setWorld(world()); frame({}, 2);
  assert.equal(disposedGeometry, 1, 'rebuild releases direct-line geometry');
  assert.equal(disposedMaterial, 1, 'rebuild releases direct-line material');
  assert.equal(removedMesh.parent, null);
  assert.equal(directMesh().userData.gatewayNodeIds.length, 3, 'rebuild has one line per connected node without leftovers');
  const disconnected = world(); disconnected.hubs.forEach(h => h.gw = false);
  engine.setWorld(disconnected); frame({}, 2);
  assert.equal(directMesh(), undefined, 'disconnect removes all direct gateway lines');
  engine.setRotationSpeed(64); frame({}, 40);
  const fullTurnBefore = semantic.children.map(ring => ({posture: ring.rotation.clone(), spin: ring.children[0].rotation.y}));
  frame({}, 400);
  semantic.children.forEach((ring, i) => {
    for (const axis of ['x', 'z']) assert.equal(ring.rotation[axis], 0, `ring ${i} stays coplanar throughout accelerated full turns`);
    assert.ok(Math.abs(ring.rotation.y - fullTurnBefore[i].posture.y) < 1e-12, `ring ${i} wrapper stays centered during in-plane turns`);
    assert.ok(Math.abs(ring.children[0].rotation.y - fullTurnBefore[i].spin) > Math.PI * 2, `ring ${i} completes continuous in-plane 360-degree rotation`);
  });
  console.log(`ops3d structure OK: coplanar independent self-spin and unfilled colored sector rails; gateway per-node direct endpoints, motion, explosion, rebuild/disposal; ${subsets.length} orbit fixtures (0/1/2/3), isolated detail, layer/leaf geometry, projection, resize, rebuild, effects, restore; ${renders} offline frames`);
} finally {
  engine.dispose();
  globalThis.performance = performanceBefore;
  if (documentBefore === undefined) delete globalThis.document;
  else globalThis.document = documentBefore;
}
