// 天球：记忆宇宙和作战地图共用的星空背景
//
// 要的是「怎么转都是星空」：星云在着色器里按视线方向算三维噪声，整球无缝、没有两极拉伸、没有色带
// （最后加一点抖动打散 8 位量化的分层）；亮度压得很低，只给纵深，不抢主体。
// 星星均匀撒满整个天球，另外沿一条倾斜的大圆多撒一些暗星，像一条很淡的银河。

import * as THREE from 'three';

export const NOISE = /* glsl */`
vec3 mod289(vec3 x){return x-floor(x*(1.0/289.0))*289.0;} vec4 mod289(vec4 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);} vec4 taylorInvSqrt(vec4 r){return 1.79284291400159-0.85373472095314*r;}
float snoise(vec3 v){const vec2 C=vec2(1.0/6.0,1.0/3.0);const vec4 D=vec4(0.0,0.5,1.0,2.0);
vec3 i=floor(v+dot(v,C.yyy));vec3 x0=v-i+dot(i,C.xxx);vec3 g=step(x0.yzx,x0.xyz);vec3 l=1.0-g;vec3 i1=min(g.xyz,l.zxy);vec3 i2=max(g.xyz,l.zxy);
vec3 x1=x0-i1+C.xxx;vec3 x2=x0-i2+C.yyy;vec3 x3=x0-D.yyy;i=mod289(i);
vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
float n_=0.142857142857;vec3 ns=n_*D.wyz-D.xzx;vec4 j=p-49.0*floor(p*ns.z*ns.z);vec4 x_=floor(j*ns.z);vec4 y_=floor(j-7.0*x_);
vec4 x=x_*ns.x+ns.yyyy;vec4 y=y_*ns.x+ns.yyyy;vec4 h=1.0-abs(x)-abs(y);vec4 b0=vec4(x.xy,y.xy);vec4 b1=vec4(x.zw,y.zw);
vec4 s0=floor(b0)*2.0+1.0;vec4 s1=floor(b1)*2.0+1.0;vec4 sh=-step(h,vec4(0.0));vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy;vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
vec3 p0=vec3(a0.xy,h.x);vec3 p1=vec3(a0.zw,h.y);vec3 p2=vec3(a1.xy,h.z);vec3 p3=vec3(a1.zw,h.w);
vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));p0*=norm.x;p1*=norm.y;p2*=norm.z;p3*=norm.w;
vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0);m=m*m;
return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));}
float fbm(vec3 p){ float a = 0.5, s = 0.0; for (int i = 0; i < 5; i++) { s += a * snoise(p); p *= 2.03; a *= 0.5; } return s; }`;

function rng(seed) { let x = seed >>> 0 || 1; return () => { x ^= x << 13; x >>>= 0; x ^= x >> 17; x ^= x << 5; x >>>= 0; return x / 4294967296; }; }

// palette：三种很暗的星云色（线性空间），level 整体亮度；band：银河那条大圆的法线
export function createSky(scene, { palette = [[.016, .03, .07], [.034, .02, .06], [.012, .042, .05]], level = 1, seed = 7 } = {}) {
  const band = new THREE.Vector3(.35, 1, .22).normalize();
  const mat = new THREE.ShaderMaterial({
    uniforms: { uC1: { value: new THREE.Vector3(...palette[0]) }, uC2: { value: new THREE.Vector3(...palette[1]) }, uC3: { value: new THREE.Vector3(...palette[2]) },
      uLevel: { value: level }, uBand: { value: band }, uSeed: { value: seed * 1.37 } },
    vertexShader: `varying vec3 vDir; void main(){ vDir = position; vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0); gl_Position = p.xyww; }`,
    fragmentShader: NOISE + `uniform vec3 uC1, uC2, uC3, uBand; uniform float uLevel, uSeed; varying vec3 vDir;
      void main(){
        vec3 d = normalize(vDir);
        float bandW = exp(-pow(dot(d, uBand) * 3.2, 2.0));                    // 离银河那条大圆越近星云越多
        float n = fbm(d * 1.5 + uSeed), m = fbm(d * 3.4 + uSeed + 9.0);
        float cloud = smoothstep(-0.05, 0.85, n * 0.65 + m * 0.35 + bandW * 0.35);
        float h1 = fbm(d * 0.8 + uSeed + 21.0) * 0.5 + 0.5, h2 = fbm(d * 1.2 + uSeed + 40.0) * 0.5 + 0.5;
        vec3 col = mix(uC1, uC2, smoothstep(0.35, 0.7, h1)); col = mix(col, uC3, smoothstep(0.6, 0.85, h2));
        // 暗尘带：细节噪声把云切出一些暗缝
        float dust = smoothstep(0.1, 0.5, fbm(d * 6.0 + uSeed + 70.0));
        vec3 c = col * cloud * cloud * (0.55 + 0.45 * (1.0 - dust)) * uLevel;
        float dn = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5;   // 抖动，打散色带
        gl_FragColor = vec4(c + dn * 0.0035, 1.0); }`,
    side: THREE.BackSide, depthWrite: false, depthTest: false,
  });
  const sky = new THREE.Mesh(new THREE.SphereGeometry(1000, 64, 32), mat);
  sky.renderOrder = -20; sky.frustumCulled = false;
  sky.onBeforeRender = (r, s, cam) => sky.position.copy(cam.position);   // 天球跟着镜头走：永远在无穷远
  scene.add(sky);

  // 星：均匀撒满 + 沿银河大圆多一些；绝大多数很暗，零星几颗亮的
  const r = rng(seed * 97), N = 2600, NB = 1600, n = N + NB;
  const P = new Float32Array(n * 3), C = new Float32Array(n * 3), S = new Float32Array(n), PH = new Float32Array(n);
  const tmp = new THREE.Vector3(), u1 = new THREE.Vector3(1, 0, 0).cross(band).normalize(), u2 = band.clone().cross(u1).normalize();
  for (let i = 0; i < n; i++) {
    if (i < N) { const u = r() * 2 - 1, t = r() * Math.PI * 2, q = Math.sqrt(1 - u * u); tmp.set(q * Math.cos(t), u, q * Math.sin(t)); }
    else { const t = r() * Math.PI * 2, off = (r() + r() + r() - 1.5) * .16; tmp.copy(u1).multiplyScalar(Math.cos(t)).addScaledVector(u2, Math.sin(t)).addScaledVector(band, off).normalize(); }
    tmp.multiplyScalar(900); P.set([tmp.x, tmp.y, tmp.z], i * 3);
    const bright = i < N && r() < .035, b = bright ? .55 + r() * .4 : (i < N ? .07 + Math.pow(r(), 2.4) * .24 : .05 + r() * .1), warm = r() < .14;
    C.set(warm ? [b, b * .88, b * .7] : [b * .86, b * .93, b], i * 3); S[i] = bright ? 2.4 + r() * 1.6 : 1.1 + r() * 1.1; PH[i] = r();
  }
  const g = new THREE.BufferGeometry();
  for (const [k, v, sz] of [['position', P, 3], ['aColor', C, 3], ['aSize', S, 1], ['aPhase', PH, 1]]) g.setAttribute(k, new THREE.BufferAttribute(v, sz));
  const sm = new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uPx: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; uniform float uTime, uPx; varying vec3 vC;
      void main(){ vC = aColor * (0.8 + 0.2 * sin(uTime * (0.6 + aPhase) + aPhase * 30.0)); vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        gl_Position = p.xyww; gl_PointSize = aSize * uPx; }`,
    fragmentShader: `varying vec3 vC; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard; gl_FragColor = vec4(vC * exp(-r2 * 5.0), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, depthTest: false,
  });
  const stars = new THREE.Points(g, sm); stars.renderOrder = -19; stars.frustumCulled = false;
  stars.onBeforeRender = (r2, s, cam) => stars.position.copy(cam.position);
  scene.add(stars);
  return {
    update(t, pxRatio) { sm.uniforms.uTime.value = t; sm.uniforms.uPx.value = pxRatio; },
  };
}
