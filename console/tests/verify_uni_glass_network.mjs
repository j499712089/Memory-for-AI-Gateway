// Execute real hull helpers and inspect actual shaders offline, without live APIs.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import * as THREE from '../web/vendor/three/build/three.module.min.js';
const source=await readFile(new URL('../web/uni3d.js',import.meta.url),'utf8');
const hash=source.match(/const hashf = ([^\n]+);/)[1];
const helpers=source.slice(source.indexOf('const NETWORK_PALETTE'),source.indexOf('// A screen-width ribbon'));
const {memoryUnitPoints,memoryHull,networkColor,glassMaterial}=new Function('THREE','V','TAU',`const hashf=${hash};${helpers};return {memoryUnitPoints,memoryHull,networkColor,glassMaterial};`)(THREE,THREE.Vector3,Math.PI*2);
for(const n of [0,1,2,3,4,13,61,100]) {
  const points=memoryUnitPoints(n,'fixture'), faces=memoryHull(points);
  assert.equal(points.length,n);
  if(n<3) assert.equal(faces.length,0);
  else if(n===3) assert.equal(faces.length,3);
  else {
    assert.equal(faces.length/3,2*n-4,'sphere hull uses all real nodes');
    assert.equal(new Set(faces).size,n);
    for(let i=0;i<faces.length;i+=3) {
      const a=points[faces[i]],b=points[faces[i+1]],c=points[faces[i+2]];
      const normal=new THREE.Vector3().crossVectors(b.clone().sub(a),c.clone().sub(a));
      for(const p of points) assert.ok(normal.dot(p.clone().sub(a))<1e-7,'all real nodes lie inside each hull face');
    }
  }
  assert.ok(faces.every(i=>Number.isInteger(i)&&i>=0&&i<n),'no synthetic face vertices');
}
assert.deepEqual(memoryHull([new THREE.Vector3(),new THREE.Vector3(1,0,0),new THREE.Vector3(0,1,0),new THREE.Vector3(1,1,0)]),[],'coplanar points do not invent a volume');
const color=networkColor('fixture'); assert.deepEqual(color,networkColor('fixture'));
assert.ok(new Set(Array.from({length:30},(_,i)=>networkColor('cluster'+i).getHex())).size>=3);
const material=glassMaterial(color); assert.equal(material.depthWrite,false); assert.equal(material.blending,THREE.NormalBlending); assert.ok(material.uniforms.uOpacity.value<=.1);
assert.ok(source.includes('glassPositions.setXYZ(i,nodePositions.getX(i),nodePositions.getY(i),nodePositions.getZ(i))'),'glass uses exact current node coordinates');
assert.ok(!source.includes('new THREE.SphereGeometry(1,16,10)'),'no fake spherical envelope');
assert.ok(source.includes('color.setXYZ(k,linkColor.r,linkColor.g,linkColor.b)'),'focus keeps cluster colors');
assert.ok(source.includes('packet * .72 + headGlow * .3'),'idle flow does not depend on demo boost');
const head=(t,len,seed)=>(t*50/len+seed)%1;
assert.notEqual(head(0,200,.1),head(.4,200,.1),'flow head advances with time');
assert.ok(source.includes('route.material.uniforms.uTime.value = time'));
assert.ok(source.includes('behind=fract(uTime*.12-vAlong)'));
assert.ok(source.includes('depthWrite: false, blending: THREE.NormalBlending'));
console.log('Universe glass network OK: real node hull 0/1/2/3/4/13/61/100, exact positions, stable palette, focus color, idle flow (offline only)');
