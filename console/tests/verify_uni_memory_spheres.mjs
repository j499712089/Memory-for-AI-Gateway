// Execute the actual detail-layout block with real Three geometry; no GPU or live data.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import * as THREE from '../web/vendor/three/build/three.module.min.js';
const source=await readFile(new URL('../web/uni3d.js',import.meta.url),'utf8');
const start=source.indexOf('        const orbit=G.cl.orbit;');
const end=source.indexOf('positions.needsUpdate = true;',start);
assert.ok(start>0 && end>start);
const layout=new Function('G','centerWorld','hashf','TAU','exp = true',source.slice(start,end));
const worldSource=source.match(/function starWorld\(s, out\) \{[^\n]+\}/)[0];
const world=new Function(`${worldSource};return starWorld;`)();
for(const n of [0,1,2,3,13,100]) {
  const center=new THREE.Vector3(410,120,-70), moon=new THREE.Object3D();moon.position.copy(center);moon.updateMatrixWorld();
  const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(Math.max(1,n)*3),3));
  const G={cl:{id:'identity',cards:Array.from({length:n}),orbit:{mR:18,moon},galObj:{grp:{scale:{x:2}}}},pos:new THREE.Vector3(),g:new THREE.Group(),shell:new THREE.Object3D(),stars:{geometry}};
  layout(G,new THREE.Vector3(),()=>.4,Math.PI*2);
  assert.ok(G.pos.distanceTo(center)<1e-8,'network follows its own satellite');
  const expected=18*2*2.8;
  for(let i=0;i<n;i++) {
    const p=new THREE.Vector3().fromBufferAttribute(geometry.attributes.position,i);
    assert.ok(Math.abs(p.length()-expected)<.0001,'all real memory nodes lie on their own sphere');
    const w=world({grp:G,i},new THREE.Vector3());
    assert.ok(w.distanceTo(p.add(center))<.0001,'picking and link coordinates match geometry');
  }
  moon.position.x+=100;moon.updateMatrixWorld();layout(G,new THREE.Vector3(),()=>.4,Math.PI*2);
  assert.equal(G.pos.x,510,'network travels with satellite');
}
for(const exp of [false,true]) {
  const grp=new THREE.Object3D();grp.position.set(320,0,120);grp.updateMatrixWorld();
  const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(9),3));
  const G={cl:{id:'team:pub',cards:[1,2,3],orbit:null,galObj:{Rb:80,grp}},pos:new THREE.Vector3(),g:new THREE.Group(),shell:new THREE.Object3D(),stars:{geometry}};
  const center=new THREE.Vector3(0,0,0);layout(G,center,()=>.4,Math.PI*2,exp);
  assert.ok(G.pos.distanceTo(exp?center:grp.position)<1e-8,'public memories belong to the central planet');
  const radius=(exp?2600*Math.tan(Math.PI*16/180)*.32:80)*1.4;
  assert.ok(Math.abs(new THREE.Vector3().fromBufferAttribute(geometry.attributes.position,0).length()-radius)<.0001);
}
assert.ok(!source.includes('float cyc = fract(uTime /'),'no automatic fake uploads');
assert.ok(source.includes('controls.enabled = true; controls.autoRotate = false; controls.update();'));
console.log('Universe memory spheres OK: 0/1/2/3/13/100 real nodes, per-satellite radius, orbital tracking, projection coordinates, rotation enabled (offline only)');
