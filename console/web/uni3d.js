// 记忆宇宙 · 三维引擎（three.js）
//
// 一片星空：中央一个金色螺旋星系，四周各色小星云绕它转；层次靠明度和远近拉开，色调统一，特效克制：
//   星系：记忆网关——金色螺旋星系（全是粒子）：白热的星系核、几道紧的亮内环（差速转）、两条金色旋臂带着羽状细丝往外散，
//     外缘零星金屑；记忆沉淀进来时星系核闪一下（耀斑）；它自己的星座是绕它转的小星云
//   团队：每个团队一团各自颜色的星云（蓝、青、紫、品红、绿、长春花蓝…）：白热的小核心 → 本色辉光 → 不规则的羽状细丝往外散开渐隐，
//     各自一条很淡的金色轨道绕星系公转（越外越慢，开普勒），轨道上有几颗金色小火花在走；主管（星系 → 团队）跟着转；
//     镜头飞到某个团队后会跟着它走
//   卫星：团队里每张身份卡（和团队公共记忆）是一小团绕团队星云转的星云，同一团队的卫星在同一个轨道面上，半径一圈圈排开；
//     轨道线是卫星身后渐隐的一道彗尾（越靠近卫星越亮）
//   星联网络：卫星周围那一小片星点就是它的记忆（一颗星 = 一条记忆），星点之间细线相连
//   管线：星系 → 团队的主管、团队 → 卫星的支管；平时只偶尔走一道暗光，
//     后端真的沉淀了新记忆时，一颗流星从星系核出发、落到它的星位上，流星走过的管线被点亮再慢慢衰减
//   关联：记忆之间的语义关联是很淡的弧线；悬停 / 选中时它的关联整条亮起
// 镜头：拖动 360° 环绕（倾角限幅，不会翻转），右键平移，滚轮缩放，闲置时缓慢自转。
// 点星系 / 星云：镜头沿一条拱起的弧线飞过去（起停都是 smootherstep，没有急停急起），途中视场微微张开、星空拉成光线（径向拖影 + 跃迁星线），
//   到了以后那团星云的卫星轨道亮一下、推出一圈光波；点空白处同样飞回。展开星座时镜头和每个星座都按时间缓动、错峰入位。
// 「展开」一个星座时：镜头滑到正面，星系退到左边、星座排成一列（屏幕槽位由页面给），右侧列表和扇形光束由页面叠加层画。

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { FXAAShader } from 'three/addons/shaders/FXAAShader.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { createSky, NOISE } from '/sky3d.js';
import { createLibrarianAvatar } from '/librarian-avatar.js';

const TAU = Math.PI * 2;
const V = THREE.Vector3;
const hashf = (s, k = 0) => { let h = 2166136261 ^ k; s = String(s); for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } h ^= h >>> 15; h = Math.imul(h, 2246822507); h ^= h >>> 13; return (h >>> 0) / 4294967296; };
function rng(seed) { let x = seed >>> 0 || 1; return () => { x ^= x << 13; x >>>= 0; x ^= x >> 17; x ^= x << 5; x >>>= 0; return x / 4294967296; }; }
const SUN_R = 235;   // 星系核亮区的半径：主管从这里出发，耀斑光也按它定尺寸
const OVERVIEW_NODE_CAP = 3000;
function overviewVisibleCount(count, expanded) { return expanded ? count : Math.min(count, OVERVIEW_NODE_CAP); }
// 星云配色（线性空间）：团队按序号取，同一张图里色相分开、明度接近
const NEBULA = [[.28, .56, 1], [.2, .86, .95], [.62, .4, 1], [1, .42, .86], [.42, .95, .5], [.56, .62, 1]];
const ORBIT_GOLD = new THREE.Color(.78, .6, .34);
const NEB_TEAM = 4, NEB_CARD = 7;   // 星云半径 = 团队行星半径 / 卫星半径 × 这个倍数

/* ---------------- 着色器 ---------------- */
// 圆形高斯光点（没有十字星芒）
function pointsMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, uLevel: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aHi;
      uniform float uScale, uTime, uLevel; varying vec3 vC;
      void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0);
        vC = aColor * (0.84 + 0.16 * sin(uTime * 1.6 + aPhase * 6.283)) * aHi * uLevel;
        gl_PointSize = aSize * aHi * uScale / max(1.0, -mv.z); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC;
      void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
        gl_FragColor = vec4(vC * (exp(-r2 * 16.0) * 2.0 + exp(-r2 * 3.0) * 0.28), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 记忆星：每条记忆一颗小星——清楚的亮核 + 一圈小小的柔光；屏幕尺寸夹在 3.5~11px，远看也认得出，又比星云核心小、暗
function memoryMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, uLevel: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aHi;
      uniform float uScale, uTime, uLevel; varying vec3 vC;
      void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0);
        vC = aColor * (0.92 + 0.08 * sin(uTime * 1.3 + aPhase * 6.283)) * min(aHi, 1.25) * uLevel;
        gl_PointSize = clamp(aSize * uScale / max(1.0, -mv.z), 4.0, 8.0) * (0.9 + 0.1 * min(aHi, 1.0)); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC;
      void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
        gl_FragColor = vec4(vC * (exp(-r2 * 10.0) * 0.52 + exp(-r2 * 2.4) * 0.045), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 记忆的种类色（和页面图例一致）
const KIND_COL = { fact: [.22, .53, .9], decision: [.56, .52, .91], lesson: [.79, .52, .1], procedure: [.1, .62, .44], constraint: [.9, .4, .4], preference: [.84, .32, .51] };
// 星云 ↔ 星系的气流：一束细的粒子丝（几股、彼此略微分开，像彗尾 / 气桥），颜色从星云色渐变到星系金；
// 两端最密最亮、中段变细变淡；几颗小亮点沿着它慢慢来回走。曲线是三次贝塞尔，四个控制点每帧由 CPU 给（跟着公转走）。
//   aU 沿线位置、aOff 横向偏移（两维，单位 = 束宽）、aMove 是否是走动的亮点（> 0 = 速度，正负 = 方向）
const STREAM_VS = `attribute float aU; attribute vec2 aOff; attribute float aMove; attribute float aSize; attribute float aBright; attribute float aPhase;
  uniform vec3 uA, uC1, uC2, uB, uColA, uColB; uniform float uTime, uScale, uWidth, uLevel; varying vec3 vC;
  vec3 bez(float u){ float v = 1.0 - u; return v*v*v*uA + 3.0*v*v*u*uC1 + 3.0*v*u*u*uC2 + u*u*u*uB; }
  void main(){
    float u = aMove != 0.0 ? fract(aU + uTime * aMove) : aU;
    vec3 p = bez(u), tg = normalize(bez(min(1.0, u + 0.01)) - bez(max(0.0, u - 0.01)) + vec3(1e-4));
    vec3 n = normalize(cross(tg, vec3(0.0, 1.0, 0.0)) + vec3(1e-4)), bn = cross(n, tg);
    float mid = sin(3.14159 * u);
    float w = uWidth * (0.22 + 0.9 * mid) * smoothstep(0.0, 0.12, u) * (1.0 - smoothstep(0.88, 1.0, u));                                      // 中段散开
    p += (n * aOff.x + bn * aOff.y * 0.45) * w;
    float ends = exp(-u * 4.5) + exp(-(1.0 - u) * 4.5);                        // 两端亮、中段淡
    float e = aBright * (aMove != 0.0 ? smoothstep(0.0, 0.08, u) * smoothstep(1.0, 0.92, u) : (0.45 + 0.55 * ends)) * (0.8 + 0.2 * sin(uTime * 0.9 + aPhase * 6.283));
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    float px = aSize * uScale / max(1.0, -mv.z);
    if (px < 1.5) { e *= px * px / 2.25; px = 1.5; } px = min(px, 14.0);
    vC = mix(uColA, uColB, smoothstep(0.1, 0.9, u)) * e * uLevel; gl_PointSize = px; gl_Position = projectionMatrix * mv; }`;
function createStream(colA, colB, seed, n = 2600, width = 60) {
  const r = rng(Math.floor(seed * 1e9) + 3), U = [], O = [], M = [], S = [], B = [], PH = [];
  const K = 5 + Math.floor(r() * 3), strands = Array.from({ length: K }, (_, k) => ({ x: (k / (K - 1) - .5) * 1.6 + gauss(r) * .15, y: gauss(r) * .8, w: .6 + r() * .6 }));
  for (let i = 0; i < n; i++) {
    let u = r(); if (r() < .45) { const e = Math.pow(r(), 2.2) * .35; u = r() < .5 ? e : 1 - e; }   // 两端更密
    const st = strands[Math.floor(r() * K)], j = .06 + .12 * Math.sin(Math.PI * u);
    U.push(u); O.push(st.x + gauss(r) * j, st.y + gauss(r) * j); M.push(0); S.push(20 + r() * 10); B.push(.5 * st.w); PH.push(r());
  }
  for (let i = 0; i < 6; i++) {                                                     // 走动的亮点：慢，少数逆行
    U.push(r()); O.push(gauss(r) * .3, gauss(r) * .3); M.push((.018 + r() * .02) * (i % 3 === 2 ? -1 : 1)); S.push(44); B.push(1.1); PH.push(r());
  }
  const g = new THREE.BufferGeometry(), N = U.length;
  g.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(N * 3), 3));
  for (const [k, v, sz] of [['aU', U, 1], ['aOff', O, 2], ['aMove', M, 1], ['aSize', S, 1], ['aBright', B, 1], ['aPhase', PH, 1]]) g.setAttribute(k, new THREE.Float32BufferAttribute(v, sz));
  const mat = new THREE.ShaderMaterial({
    uniforms: { uA: { value: new V() }, uC1: { value: new V() }, uC2: { value: new V() }, uB: { value: new V() }, uColA: { value: new V(colA.r, colA.g, colA.b) }, uColB: { value: new V(colB.r, colB.g, colB.b) },
      uTime: { value: 0 }, uScale: { value: 1 }, uWidth: { value: width }, uLevel: { value: 0 } },
    vertexShader: STREAM_VS, fragmentShader: `varying vec3 vC; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard; gl_FragColor = vec4(vC * (exp(-r2 * 10.0) * 0.9 + exp(-r2 * 2.5) * 0.1), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
  const pts = new THREE.Points(g, mat); pts.frustumCulled = false; pts.name = 'nebula-stream';
  return { pts, mat, lv: .4, bend: (hashf(seed, 5) - .5) * 2 };
}
const STREAM_GOLD = new THREE.Color(1, .72, .36);
// 每帧：A = 星云中心，B = 星系核；控制点让曲线先沿公转切向出去、再拐着弯进星系（轻微的 S 形），离开盘面一点点
function updateStream(s, A, B, dir, level, t, H, arm = 0) {
  const m = s.mat.uniforms, d = A.distanceTo(B);
  const rad = tmpS.copy(A).sub(B); rad.y = 0; rad.normalize();
  const tan = tmpS2.set(-rad.z, 0, rad.x).multiplyScalar(dir);
  m.uA.value.copy(A);
  if (arm > 0) {
    // Team stream lands at the live gateway center; arm only shapes the approach curve.
    const a0 = Math.atan2(A.z - B.z, A.x - B.x), a1 = a0 - dir * 1.25, R0 = Math.hypot(A.x - B.x, A.z - B.z);
    m.uB.value.copy(B);
    const k = Math.max(arm, R0) * .5 * 1.25 * .34;
    m.uC1.value.copy(A).addScaledVector(tan, -k * 1.1).addScaledVector(rad, -R0 * .25); m.uC1.value.y += k * .12 * s.bend;
    m.uC2.value.set(-Math.sin(a1), 0, Math.cos(a1)).multiplyScalar(dir * k).add(B); m.uC2.value.x += Math.cos(a1) * R0 * .15; m.uC2.value.z += Math.sin(a1) * R0 * .15;
  } else {
    m.uB.value.copy(B);
    m.uC1.value.copy(A).addScaledVector(tan, d * .55).addScaledVector(rad, -d * .12); m.uC1.value.y += d * .05 * s.bend;
    m.uC2.value.copy(B).addScaledVector(rad, d * .3).addScaledVector(tan, -d * .38 * (.7 + .3 * s.bend)); m.uC2.value.y -= d * .04;
  }
  m.uTime.value = t; m.uScale.value = H; m.uLevel.value = level; s.pts.visible = level > .01;
}
const tmpS = new THREE.Vector3(), tmpS2 = new THREE.Vector3();
// 流光：aU 沿线 0..1、aLen 世界长度。每条线按自己的周期间歇传输（aDuty 是传输时间占比），淡入淡出，错开相位
const FLOW_VS = `attribute float aU; attribute float aLen; attribute float aSeed; attribute vec3 aColor; attribute float aHi; attribute float aDuty;
  varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vHi; varying float vDuty;
  void main(){ vU = aU; vLen = aLen; vSeed = aSeed; vC = aColor; vHi = aHi; vDuty = aDuty; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
const FLOW_FS = `uniform float uTime, uBase, uLevel, uSpeed, uPeriod, uBoost;
  varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vHi; varying float vDuty;
  void main(){
    float head = fract(uTime * uSpeed / max(vLen, 1.0) + vSeed);
    float d = (head - vU) * vLen;
    float packet = (d >= 0.0 ? exp(-d / 22.0) * (1.0-smoothstep(50.0,85.0,d)) : 0.0);
    float headGlow = exp(-abs(d) / 3.5);
    gl_FragColor = vec4(vC * (uBase + packet * .72 + headGlow * .3 + packet * uBoost) * vHi * uLevel, 1.0); }`;
function flowMaterial(base, speed = 60, period = 9) {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uBase: { value: base }, uLevel: { value: 1 }, uSpeed: { value: speed }, uPeriod: { value: period }, uBoost: { value: 0 } },
    vertexShader: FLOW_VS, fragmentShader: FLOW_FS, blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 沉淀点亮管线：流星头部最亮，身后沿管线指数衰减；流星过去后整条再慢慢熄灭
function trailMaterial(col, rev) {
  return new THREE.ShaderMaterial({
    uniforms: { uHead: { value: 0 }, uFade: { value: 1 }, uLen: { value: 100 }, uRev: { value: rev ? 1 : 0 }, uC: { value: col } },
    vertexShader: `attribute float aU; varying float vU; void main(){ vU = aU; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uHead, uFade, uLen, uRev; uniform vec3 uC; varying float vU;
      void main(){ float u = uRev > 0.5 ? 1.0 - vU : vU, d = (uHead - u) * uLen;
        float a = d < 0.0 ? 0.0 : exp(-d / 32.0) * 1.5 + exp(-d / 95.0) * 0.16;
        gl_FragColor = vec4(uC * a * uFade, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 尘埃粒子（星系 / 星云共用）：柔和的高斯光点，每个点自己的大小、颜色、相位、亮度；轻微闪烁
//   aSpin：绕自身 Y 轴的角速度（星系内圈差速转，旋臂整体慢转；星云为 0）
//   aCore：耀斑时被点亮的权重（核心 1，外缘 0）
//   能量封顶：近看时点会变得很大，超过 uCap 像素就封顶并按比例压亮度，拉近不会冲成一片白；
//   太小（< 1.5px）时把面积折进亮度，远看不闪烁
function dustMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, uLevel: { value: 1 }, uFlare: { value: 0 }, uCap: { value: 30 }, uSpread: { value: 0 }, uPhase: { value: 0 }, uTilt: { value: 0 }, uLaunchI: { value: [0, 0, 0, 0, 0] }, uLaunchP: { value: [0, 0, 0, 0, 0] } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aBright; attribute float aSpin; attribute float aCore; attribute float aArm; attribute float aAlong;
      uniform float uScale, uTime, uLevel, uFlare, uCap, uSpread, uPhase, uTilt; uniform float uLaunchI[5]; uniform float uLaunchP[5]; varying vec3 vC;
      void main(){ vec3 p = position; float rr = length(p.xz), rn = clamp(rr / 880.0, 0.0, 1.0);
        float an = uPhase * (1.0 + 0.9 * exp(-rr / 150.0) - 0.35 * rn), c = cos(an), s = sin(an);
        p.xz = vec2(c * p.x - s * p.z, s * p.x + c * p.z);
        float ct = cos(uTilt), st = sin(uTilt); p.yz = vec2(ct * p.y - st * p.z, st * p.y + ct * p.z);   // 极慢进动（倾角 ≤3°）
        vec2 tg = rr > 1.0 ? vec2(-p.z, p.x) / rr : vec2(0.0);
        p.xz = p.xz * (1.0 + uSpread * (0.05 + 0.07 * rn)) + tg * sin(aPhase * 71.3) * uSpread * (4.0 + 10.0 * rn);
        p.y = p.y * (1.0 + 0.05 * uSpread) + sin(aPhase * 97.1) * uSpread * 4.0;
        vec4 mv = modelViewMatrix * vec4(p, 1.0);
        float bm = 1.0;
        if (aArm >= 0.0) {
          float cp = fract(uTime / 3.6 + aArm * 0.2), d = aAlong - cp;
          bm += 0.6 * exp(-d * d / 0.045);
          int li = int(aArm + 0.5);
          float dl = aAlong - uLaunchP[li];
          bm += uLaunchI[li] * 2.2 * exp(-dl * dl / 0.02);
          bm = min(bm, 2.0);
        }
        float px = aSize * length(modelMatrix[0].xyz) * uScale / max(1.0, -mv.z);
        float e = aBright * (0.8 + 0.2 * sin(uTime * (0.5 + aPhase * 1.6) + aPhase * 6.283)) * uLevel * (1.0 + uFlare * aCore) * bm;
        if (px < 1.5) { e *= px * px / 2.25; px = 1.5; }
        if (px > uCap) { e *= uCap / px; px = uCap; }
        vC = aColor * e * mix(1.25, 0.68, aCore); gl_PointSize = px; gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC;
      void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
        gl_FragColor = vec4(vC * (exp(-r2 * 9.0) * 0.85 + exp(-r2 * 2.5) * 0.15), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 粒子缓冲：push(x, y, z, 颜色, 大小, 亮度, 自转, 核心权重, 相位, 臂号, 沿臂位置) → THREE.Points
function dustBuffer() {
  const P = [], C = [], S = [], B = [], SP = [], CO = [], PH = [], AR = [], AL = [];
  return {
    push(x, y, z, c, size, bright, spin = 0, core = 0, ph = Math.random(), arm = -1, along = 0) { P.push(x, y, z); C.push(c[0], c[1], c[2]); S.push(size); B.push(bright); SP.push(spin); CO.push(core); PH.push(ph); AR.push(arm); AL.push(along); },
    get count() { return S.length; },
    points(mat) {
      const g = new THREE.BufferGeometry();
      for (const [k, v, sz] of [['position', P, 3], ['aColor', C, 3], ['aSize', S, 1], ['aBright', B, 1], ['aSpin', SP, 1], ['aCore', CO, 1], ['aPhase', PH, 1], ['aArm', AR, 1], ['aAlong', AL, 1]]) g.setAttribute(k, new THREE.Float32BufferAttribute(v, sz));
      const pts = new THREE.Points(g, mat); pts.frustumCulled = false; return pts;
    },
  };
}
const gauss = r => { let u = 0; for (let i = 0; i < 3; i++) u += r(); return (u - 1.5) * 1.414; };   // 近似标准正态
const mixc = (a, b, k) => [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k];
// 星系的径向亮度：核心亮、往外指数衰减，到盘外沿归零（单调）
const GAL_R = 880;
const galaxyFalloff = r => Math.exp(-r / (GAL_R * .42)) * (1 - Math.min(1, Math.max(0, (r - GAL_R) / (GAL_R * .35))));
// 记忆网关：一个金色螺旋星系（盘面在 XZ 平面，镜头约 28° 俯角看过去正好是斜着的椭圆）
//   核球：白金色、很亮、很集中；内环：几道紧的亮环（差速转）；
//   旋臂：两条对数螺旋（第三条很淡），金色尘埃沿臂高斯散开，越外越宽越暗，臂上斜出一根根羽状细丝；
//   外缘：零星金色碎屑；整盘一层很淡的弥散光
const ARM_K = 5, ARM_R0 = 120, ARM_COT = 1 / Math.tan(.31);
const armAngle = (k, rr) => k * TAU / ARM_K + Math.log(rr / ARM_R0) * ARM_COT;   // 对数螺线：5 条叶片等分
const spinF = r => 1 + .9 * Math.exp(-r / 150) - .35 * Math.min(1, r / GAL_R);    // 常态差速：内圈约 1.9×，外缘约 0.65×（与着色器一致）
function galaxyPoints(seed = 7) {
  const r = rng(seed), b = dustBuffer();
  const WHITE = [1, .95, .84], GOLD = [1, .7, .32], AMBER = [.85, .45, .16], PALE = [1, .84, .58], ARM_GOLD = [.91, .76, .48];
  const thick = rr => gauss(r) * (3 + 26 * Math.exp(-rr / 70));
  for (let i = 0; i < 4200; i++) {
    const rr = Math.min(180, -Math.log(1 - r() * .999) * 24), a = r() * TAU, k = Math.exp(-rr / 40);
    b.push(Math.cos(a) * rr, thick(rr) * .9, Math.sin(a) * rr, mixc(PALE, WHITE, k), 18 + 8 * k, .03 + .1 * k, 0, 1);
  }
  const RINGS = [[42, .9], [66, .8], [92, .7], [122, .55], [156, .42], [196, .3], [240, .2]];
  for (let i = 0; i < 9000; i++) {
    const [R0, w] = RINGS[Math.floor(Math.pow(r(), 1.25) * RINGS.length)], rr = R0 + gauss(r) * (2 + R0 * .025), a = r() * TAU;
    const lump = .55 + .45 * Math.sin(a * 3 + R0) * Math.sin(a * 5 - R0 * .3);
    b.push(Math.cos(a) * rr, thick(rr) * .4, Math.sin(a) * rr, mixc(GOLD, PALE, w * .7), 14, w * .09 * (.5 + lump * .5), 0, .7);
  }
  // 叶片：5 条臂，根部亮金白 → 梢部暗琥珀；记下臂号与沿臂位置
  for (let i = 0; i < 36000; i++) {
    const k = Math.floor(r() * ARM_K), rr = ARM_R0 + -Math.log(1 - r() * .985) * GAL_R * .32;
    if (rr > GAL_R * 1.25) continue;
    const w = 12 + rr * .14, off = gauss(r) * w, a = armAngle(k, rr) + off / rr;
    const f = galaxyFalloff(rr), ridge = Math.exp(-off * off / (2 * w * w * .35)), along = Math.min(1, Math.max(0, (rr - ARM_R0) / (GAL_R * 1.1)));
    b.push(Math.cos(a) * rr, thick(rr), Math.sin(a) * rr, mixc(ARM_GOLD, AMBER, Math.pow(along, 1.2)), 17 + ridge * 4, .30 * (.35 + f * 1.4) * (.65 + ridge * .35) * (.55 + .45 * along), 0, 0, undefined, k, along);
  }
  for (let i = 0; i < 6000; i++) {
    const rr = ARM_R0 * .6 + -Math.log(1 - r() * .97) * GAL_R * .3, a = r() * TAU, f = galaxyFalloff(rr);
    b.push(Math.cos(a) * rr, thick(rr), Math.sin(a) * rr, mixc(AMBER, GOLD, f), 14, .07 * (.3 + f), 0, 0);
  }
  for (let s = 0; s < 130; s++) {
    const k = Math.floor(r() * ARM_K), rr0 = ARM_R0 * 1.1 + Math.pow(r(), .8) * GAL_R * .85, a0 = armAngle(k, rr0) + gauss(r) * .08;
    const len = 40 + r() * 120, dir = a0 + (r() < .5 ? 1 : -1) * (.5 + r() * .5), n = Math.floor(len * 1.1), f = galaxyFalloff(rr0);
    let x = Math.cos(a0) * rr0, z = Math.sin(a0) * rr0, d = dir;
    for (let j = 0; j < n; j++) {
      const t = j / n; d += gauss(r) * .05; x += Math.cos(d + Math.PI / 2) * 1; z += Math.sin(d + Math.PI / 2) * 1;
      const sc = 1 + t * 3.5;
      b.push(x + gauss(r) * sc, gauss(r) * 3, z + gauss(r) * sc, mixc(AMBER, PALE, f), 14, .34 * (.3 + f * 1.3) * Math.exp(-t * 2.2), 0, 0);
    }
  }
  for (let i = 0; i < 3200; i++) {
    const rr = ARM_R0 + Math.sqrt(r()) * GAL_R * 1.25, a = armAngle(Math.floor(r() * ARM_K), rr) + gauss(r) * .9, br = r() < .06 ? .9 : .18;
    b.push(Math.cos(a) * rr, gauss(r) * 6, Math.sin(a) * rr, r() < .5 ? GOLD : PALE, br > .5 ? 16 : 11, br * (.4 + galaxyFalloff(rr)), 0, 0);
  }
  for (let i = 0; i < 1800; i++) {
    const rr = -Math.log(1 - r() * .99) * GAL_R * .18, a = r() * TAU;
    b.push(Math.cos(a) * rr, thick(rr), Math.sin(a) * rr, GOLD, 110, .005 * (.4 + galaxyFalloff(rr)), 0, .3);
  }
  return b;
}
// 团队行星 / 身份卡卫星：一小团星云。白热的小核心 → 本色的辉光 → 不规则的羽状细丝往外散开、渐隐，
// 密度按半径指数陡降（中心集中、边缘稀疏），不是均匀的球；每团用自己的种子，形状各不相同
function nebulaPoints(col, R, seed, n = 4000) {
  const r = rng(Math.floor(seed * 1e9) + 1), b = dustBuffer();
  const c = [col.r, col.g, col.b], hot = mixc(c, [1, 1, 1], .3), tip = mixc(c, [col.b, col.r, col.g], .18), deep = mixc(c, [0, 0, 0], .35);
  const flat = new THREE.Quaternion().setFromEuler(new THREE.Euler(r() * TAU, r() * TAU, 0)), q = new V();
  const E = Math.min(3.2, (R / 200) * (R / 200) * 4000 / n);          // 单位面积能量归一：半径小、点多的团不会更亮
  const add = (x, y, z, cc, size, br, core) => { q.set(x, y * .62, z).applyQuaternion(flat); b.push(q.x, q.y, q.z, cc, size, br * E, 0, core); };
  const rnd3 = s => new V(gauss(r), gauss(r), gauss(r)).multiplyScalar(s);
  // 白热核心：很小、很集中
  const nc = Math.floor(n * .05);
  for (let i = 0; i < nc; i++) { const p = rnd3(R * .03); add(p.x, p.y, p.z, hot, R * .13, 1.6 / nc, 1); }
  // 本色辉光：半径按指数分布，越靠里越偏白
  for (let i = 0; i < n * .16; i++) {
    const rr = -Math.log(1 - r() * .995) * R * .1, d = rnd3(1).normalize().multiplyScalar(rr), k = Math.exp(-rr / (R * .1));
    add(d.x, d.y, d.z, mixc(c, hot, k * .25), R * (.09 + .06 * k), .035 + .10 * k, k);
  }
  // 不规则的团块：几坨偏心的云，让轮廓不是圆的
  const clumps = Array.from({ length: 4 + Math.floor(r() * 4) }, () => ({ p: rnd3(1).normalize().multiplyScalar(R * (.12 + r() * .3)), s: R * (.05 + r() * .07) }));
  for (let i = 0; i < n * .08; i++) {
    const cl = clumps[Math.floor(r() * clumps.length)], p = cl.p.clone().add(rnd3(cl.s)), k = Math.exp(-p.length() / (R * .25));
    add(p.x, p.y, p.z, mixc(deep, c, .4 + .6 * k), R * .09, .03 + .05 * k, k * .5);
  }
  // 羽状细丝：弯曲的游走路径，起点靠近核心，中途分叉；越往外横向抖得越开、越暗，尖端色相偏一点
  const strands = [], K = 6 + Math.floor(r() * 5), STEP = 18;
  const walk = (p, d, len, w) => { const path = [p.clone()]; for (let j = 0; j < STEP; j++) { d.add(rnd3(.55)).normalize(); p = p.clone().addScaledVector(d, len / STEP); path.push(p); } strands.push({ path, w }); return path; };
  for (let s = 0; s < K; s++) {
    const d = rnd3(1).normalize(), path = walk(d.clone().multiplyScalar(R * .04), d, R * (.5 + r() * .55), .7 + r() * .5);
    for (let k = 0; k < 2; k++) { const j = 4 + Math.floor(r() * 9), dd = path[j + 1].clone().sub(path[j]).normalize().add(rnd3(.9)).normalize(); walk(path[j], dd, R * (.2 + r() * .3), .45 + r() * .3); }
  }
  const NS = strands.length;
  for (let i = 0; i < n * .63; i++) {
    const st = strands[Math.floor(r() * NS)], t = Math.pow(r(), 1.35), u = t * STEP, j = Math.min(STEP - 1, Math.floor(u)), p = st.path[j].clone().lerp(st.path[j + 1], u - j);
    const rad = p.length() / R, sc = R * (.006 + .025 * t + .025 * rad), fade = Math.exp(-rad * 3);
    p.add(rnd3(sc));
    add(p.x, p.y, p.z, mixc(mixc(c, tip, Math.min(1, rad * 1.4)), hot, fade * .25), R * (.04 + .025 * fade), (.11 + .32 * fade) * st.w, fade * .4);
  }
  // 散开的碎点：稀疏、很暗
  for (let i = 0; i < n * .08; i++) {
    const p = rnd3(1).normalize().multiplyScalar(R * (.3 + Math.pow(r(), .7) * .9));
    add(p.x, p.y, p.z, tip, R * .045, .04 + r() * .08, 0);
  }
  return b;
}
// 轨道上走的金色小火花：位置全在着色器里按角度算（aA 起始角、aW 角速度、aR 半径）
function sparkMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uScale: { value: 1 }, uLevel: { value: 1 } },
    vertexShader: `attribute float aA; attribute float aW; attribute float aR; uniform float uTime, uScale; varying float vA;
      void main(){ float a = aA + uTime * aW; vec4 mv = modelViewMatrix * vec4(cos(a) * aR, 0.0, sin(a) * aR, 1.0);
        vA = 0.65 + 0.35 * sin(uTime * 2.3 + aA * 7.0); gl_PointSize = clamp(14.0 * uScale / max(1.0, -mv.z), 2.0, 9.0); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `uniform float uLevel; varying float vA; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
      gl_FragColor = vec4(vec3(1.0, 0.78, 0.42) * (exp(-r2 * 10.0) * 1.6 + exp(-r2 * 2.5) * 0.12) * vA * uLevel, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 卫星轨道的彗尾：轨道线放在跟卫星一起转的组里，卫星在角度 0，身后（角度往正方向）越远越暗
function trailOrbitMaterial(col) {
  return new THREE.ShaderMaterial({
    uniforms: { uC: { value: col }, uLevel: { value: 1 }, uGlow: { value: 0 } },
    vertexShader: `attribute float aA; varying float vA; void main(){ vA = aA; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform vec3 uC; uniform float uLevel, uGlow; varying float vA;
      void main(){ float k = exp(-vA / 1.25) * 0.85 + 0.07; gl_FragColor = vec4(uC * k * uLevel * (1.0 + uGlow * 2.0), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 行星的大轨道：一圈很淡的线，上面几段光慢慢滑过
function bigOrbitMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uLevel: { value: 1 } },
    vertexShader: `attribute float aA; varying float vA; void main(){ vA = aA; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uTime, uLevel; varying float vA;
      void main(){ float d = pow(0.5 + 0.5 * sin(vA * 6.0 - uTime * 0.12), 24.0); gl_FragColor = vec4(vec3(0.78, 0.6, 0.34) * (0.12 + d * 0.38) * uLevel, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 跃迁：径向拖影 + 一点色散，中心是镜头正要飞去的那颗星（只在飞行途中打开）
const WarpShader = {
  uniforms: { tDiffuse: { value: null }, uAmt: { value: 0 }, uC: { value: new THREE.Vector2(.5, .5) } },
  vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: `uniform sampler2D tDiffuse; uniform float uAmt; uniform vec2 uC; varying vec2 vUv;
    void main(){ vec2 d = vUv - uC; vec3 acc = vec3(0.0); float tot = 0.0;
      for (int i = 0; i < 14; i++) { float k = float(i) / 13.0, w = 1.0 - k * 0.7; vec2 o = d * k * uAmt;
        acc += vec3(texture2D(tDiffuse, vUv - o).r, texture2D(tDiffuse, vUv - o * 0.95).g, texture2D(tDiffuse, vUv - o * 0.9).b) * w; tot += w; }
      gl_FragColor = vec4(acc / tot, 1.0); }`,
};
// 一圈软边的光环贴图（耀斑激波 / 行星到站的光波），四边透明
function ringTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 256; const x = c.getContext('2d');
  const g = x.createRadialGradient(128, 128, 0, 128, 128, 128);
  g.addColorStop(0, 'rgba(255,255,255,0)'); g.addColorStop(.72, 'rgba(255,255,255,0)'); g.addColorStop(.86, 'rgba(255,255,255,.85)'); g.addColorStop(.9, 'rgba(255,255,255,.3)'); g.addColorStop(1, 'rgba(255,255,255,0)');
  x.fillStyle = g; x.fillRect(0, 0, 256, 256);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}
function glowTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 128; const x = c.getContext('2d');
  const g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
  g.addColorStop(0, 'rgba(255,255,255,1)'); g.addColorStop(.15, 'rgba(255,255,255,.5)'); g.addColorStop(.45, 'rgba(255,255,255,.1)'); g.addColorStop(1, 'rgba(255,255,255,0)');
  x.fillStyle = g; x.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}
// 给一段几何体每个顶点挂上同样的属性
function tag(g, attrs, uOverride) {
  const n = g.attributes.position.count;
  if (!uOverride && g.attributes.uv) { const uv = g.attributes.uv, a = new Float32Array(n); for (let i = 0; i < n; i++) a[i] = uv.getX(i); g.setAttribute('aU', new THREE.BufferAttribute(a, 1)); }
  for (const [k, v] of Object.entries(attrs)) {
    const sz = Array.isArray(v) ? v.length : 1, arr = new Float32Array(n * sz);
    for (let i = 0; i < n; i++) for (let j = 0; j < sz; j++) arr[i * sz + j] = Array.isArray(v) ? v[j] : v;
    g.setAttribute(k, new THREE.BufferAttribute(arr, sz));
  }
  return g;
}
// 大簇（>600 颗星）的连线：按网格找最近邻，O(n)；几千颗时原来的 MST + 补边是 O(n³)，会把整页卡死
function proximityEdges(pts) {
  const n = pts.length, CELL = 34, grid = new Map(), seen = new Set(), edges = [], cand = [];
  const at = (x, y) => x + ',' + y;
  for (let i = 0; i < n; i++) { const k = at(Math.floor(pts[i][0] / CELL), Math.floor(pts[i][1] / CELL)); let a = grid.get(k); if (!a) grid.set(k, a = []); a.push(i); }
  for (let i = 0; i < n; i++) {
    const cx = Math.floor(pts[i][0] / CELL), cy = Math.floor(pts[i][1] / CELL), x = pts[i][0], y = pts[i][1];
    cand.length = 0;
    for (let ox = -1; ox <= 1; ox++) for (let oy = -1; oy <= 1; oy++) {
      const a = grid.get(at(cx + ox, cy + oy)); if (!a) continue;
      for (const j of a) if (j !== i) { const lo = j < i ? j : i, hi = j < i ? i : j; if (!seen.has(lo * n + hi)) cand.push(j); }
    }
    if (!cand.length) continue;
    cand.sort((p, q) => ((pts[p][0] - x) ** 2 + (pts[p][1] - y) ** 2) - ((pts[q][0] - x) ** 2 + (pts[q][1] - y) ** 2));
    for (let k = 0; k < cand.length && k < 2; k++) {
      const j = cand[k], a = j < i ? j : i, b = j < i ? i : j, key = a * n + b;
      if (seen.has(key)) continue;
      seen.add(key); edges.push([a, b]);
    }
  }
  return edges;
}
// 星联网络的连线：最小生成树 + 一条补边，稀疏不成网
function constellationEdges(pts) {
  const n = pts.length, edges = [];
  if (n < 2) return edges;
  if (n > 600) return proximityEdges(pts);
  const inT = new Array(n).fill(false), best = new Array(n).fill(Infinity), par = new Array(n).fill(-1); best[0] = 0;
  for (let k = 0; k < n; k++) {
    let u = -1; for (let i = 0; i < n; i++) if (!inT[i] && (u < 0 || best[i] < best[u])) u = i;
    inT[u] = true; if (par[u] >= 0) edges.push([par[u], u]);
    for (let v = 0; v < n; v++) if (!inT[v]) { const d = Math.hypot(pts[u][0] - pts[v][0], pts[u][1] - pts[v][1]); if (d < best[v]) { best[v] = d; par[v] = u; } }
  }
  if (n >= 5) {
    let bi = -1, bj = -1, bd = Infinity;
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { if (edges.some(e => (e[0] === i && e[1] === j) || (e[0] === j && e[1] === i))) continue; const d = Math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1]); if (d < bd) { bd = d; bi = i; bj = j; } }
    if (bi >= 0) edges.push([bi, bj]);
  }
  return edges;
}
const circle = (R, n = 160) => { const p = []; for (let i = 0; i < n; i++) { const a = i / n * TAU, b = (i + 1) / n * TAU; p.push(Math.cos(a) * R, 0, Math.sin(a) * R, Math.cos(b) * R, 0, Math.sin(b) * R); } return p; };

const PUB_NEB = [[1, .36, .66], [.62, .4, 1], [.3, .82, 1], [1, .74, .38]];   // 公共记忆星云：粉 / 紫 / 青 / 金
const NETWORK_PALETTE = [[.18,.78,1], [.18,.9,.72], [.64,.42,1], [.28,.48,1]];
const networkColor = id => new THREE.Color(...NETWORK_PALETTE[Math.floor(hashf(id, 83) * NETWORK_PALETTE.length)]);

/* ================================================================== */
export async function createUni3D({ host, before, input }) {
  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance' });
  if (!renderer.capabilities.isWebGL2) throw new Error('需要 WebGL2');
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.outputColorSpace = THREE.SRGBColorSpace;
  const glc = renderer.domElement; glc.className = 'uni-gl'; host.insertBefore(glc, before);
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0x020306);
  // 记忆管理员不再画人形：只读它的运行状态，驱动中央星系的呼吸（见 updateTurbine）
  const librarian = createLibrarianAvatar({ THREE, scene, style: 'universe' });
  const camera = new THREE.PerspectiveCamera(32, 1, 10, 40000);
  // 不开 MSAA：这台机器上多重采样的半浮点目标会让辉光整帧变黑
  const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType }));
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), .36, .45, .92); composer.addPass(bloom);
  const warp = new ShaderPass(WarpShader); warp.enabled = false; composer.addPass(warp);
  composer.addPass(new OutputPass());
  const fxaa = new ShaderPass(FXAAShader); composer.addPass(fxaa);
  const GLOW = glowTexture(), RINGTX = ringTexture();
  const sprite = (col, op, scale, parent, map = GLOW) => { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map, color: col, blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, opacity: op })); s.scale.setScalar(scale); if (parent) parent.add(s); return s; };

  // 镜头：环绕、平移、缩放；倾角限幅不翻转；闲置 20 秒后恢复缓慢自转
  const controls = new OrbitControls(camera, input);
  Object.assign(controls, { enableDamping: true, dampingFactor: .06, rotateSpeed: .5, zoomSpeed: .8, panSpeed: .6, minPolarAngle: .32, maxPolarAngle: 1.42,
    minDistance: 220, maxDistance: 60000, autoRotate: true, autoRotateSpeed: .16, screenSpacePanning: true });
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
  const HOME0 = new V(0, 2100, 3950), HOME = { pos: HOME0.clone(), tgt: new V(0, 0, 0) };   // 约 28° 俯角：轨道面看得出层次；按最外的轨道放远
  camera.position.copy(HOME.pos).multiplyScalar(1.6); controls.target.copy(HOME.tgt);
  let lastTouch = -1e9, intro = true;
  controls.addEventListener('start', () => { controls.autoRotate = false; lastTouch = performance.now(); intro = false; });
  controls.addEventListener('end', () => { lastTouch = performance.now(); });

  /* ---------- 天球：着色器算的暗星云 + 均匀淡星（见 sky3d.js），怎么转都是星空 ---------- */
  const SKY = createSky(scene, { level: .85, seed: 7 });

  /* ---------- 星系：记忆网关 ---------- */
  const core = new THREE.Group(); scene.add(core);
  const galMat = dustMaterial(), galaxy = galaxyPoints(7).points(galMat);
  galaxy.rotation.set(.1, 0, -.05); galaxy.scale.setScalar(.85); galaxy.name = 'gateway-galaxy'; core.add(galaxy);
  core.userData = { R: SUN_R * 1.9 };
  // 星系核耀斑：核心的粒子整体提亮（uFlare × aCore），中心再一团很快散掉的柔光
  const shocks = []; let sunFlare = 0, nextFlare = 0;
  function shock(parent, col, r0, r1, dur, op = .9) { const sp = sprite(col, 0, r0, parent, RINGTX); shocks.push({ sp, t0: performance.now(), dur, r0, r1, op }); }
  function flare(k = 1) {
    sunFlare = Math.min(1.6, sunFlare + .7 * k);
    const sp = sprite(new THREE.Color(1.0, .74, .36), 0, SUN_R * .2, core); sp.material.depthTest = false;
    shocks.push({ sp, t0: performance.now(), dur: 650, r0: SUN_R * .2, r1: SUN_R * .55, op: .22 * Math.min(1.4, k) });
  }

  /* ---------- 涡轮（第五轮）：角速度由目标速度经指数平滑（τ≈1.5 s）驱动，角度只由速度积分；差速自转；发射只抬高目标速度（封顶 ×3），不叠冲量、不形变 ---------- */
  const OMEGA0 = TAU / 50, SPEED_CAP = 3, LAUNCH_MS = 9000, RUN_EXTRA = .35, SPIN_TAU = 1.5;
  const launches = [];
  let phi = 0, omega = OMEGA0, lastTurnNow = 0, nextArm = 0, nextRunPulse = 0;
  // 加速目标包络：0.35 s 起升，0.9 s 达峰，之后指数回落（时间常数 2 s）
  function launchBoost(tau) {
    if (tau < .35) return 0;
    if (tau < .9) return Math.sin(Math.PI / 2 * (tau - .35) / .55);
    return Math.exp(-(tau - .9) / 2);
  }
  // 叶片亮带（沿臂从根到梢）保持不变
  function launchBand(tau) {
    const band = tau < .35 ? .6 * Math.sin(Math.PI / 2 * tau / .35) : tau < .9 ? .6 + .4 * Math.sin(Math.PI / 2 * (tau - .35) / .55) : Math.exp(-(tau - .9) / .45);
    return { band, pos: tau < .35 ? 0 : Math.min(1, (tau - .35) / .55) };
  }
  function updateTurbine(now, runLevel) {
    for (let i = launches.length - 1; i >= 0; i--) if (now - launches[i].t0 > LAUNCH_MS) launches.splice(i, 1);
    if (runLevel < .1) nextRunPulse = 0;
    if (!reducedMotion && runLevel > .5 && now >= nextRunPulse) { launches.push({ t0: now, arm: nextArm, amp: .35 }); nextArm = (nextArm + 1) % ARM_K; nextRunPulse = now + 2600; }
    let boost = 0; const li = [0, 0, 0, 0, 0], lp = [0, 0, 0, 0, 0];
    for (const L of launches) {
      const tau = (now - L.t0) / 1000;
      boost += launchBoost(tau) * L.amp;
      const b = launchBand(tau); if (b.band * L.amp > li[L.arm]) { li[L.arm] = b.band * L.amp; lp[L.arm] = b.pos; }
    }
    const target = Math.min(SPEED_CAP, 1 + 2 * boost + runLevel * RUN_EXTRA) * OMEGA0;   // 目标速度：常速 + 加速（封顶 ×3）
    const wall = lastTurnNow ? Math.min(.5, Math.max(0, (now - lastTurnNow) / 1000)) : 0; lastTurnNow = now;
    const sub = Math.max(1, Math.ceil(wall / .05)), h = wall / sub;   // 大帧间隔拆成 ≤50 ms 小步，避免单步跳变
    for (let q = 0; q < sub; q++) { omega += (target - omega) * (1 - Math.exp(-h / SPIN_TAU)); phi += omega * h; }   // 转速平滑趋近目标；角度只由速度积分
    const tilt = .0524 * Math.sin(TAU * now / 1000 / 25);             // 进动：周期 25 s，幅度 3°
    for (const m of [galMat, detailGalaxy && detailGalaxy.material]) if (m) {
      m.uniforms.uPhase.value = phi; m.uniforms.uSpread.value = 0; m.uniforms.uTilt.value = tilt;
      m.uniforms.uLaunchI.value = li; m.uniforms.uLaunchP.value = lp;
    }
  }

  /* ---------- 随数据重建 ---------- */
  const dyn = new THREE.Group(); scene.add(dyn);
  const lineMat = flowMaterial(.2, 50, 11), routeMat = flowMaterial(.06, 120, 9), pipeMat = flowMaterial(.08, 90, 10), linkMat = flowMaterial(.05, 70, 14);
  const orbitMat = bigOrbitMaterial(), sparkMat = sparkMaterial();
  let GAL = [], groups = [], cardStar = new Map(), linkObj = null, LINKS = [], coreOrbits = null;
  let detailGalaxy = null;
  const meteors = [], ingestArrivals = [], ingestQueue = [], dustMats = [galMat], trailMats = [];
  const reducedMotion = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
  function clearIngestion() {
    for (const a of ingestArrivals) { a.group.removeFromParent(); a.group.traverse(o => { if (o.material) o.material.dispose(); }); }
    ingestArrivals.length = 0; ingestQueue.length = 0;
    for (const m of meteors) disposeMeteor(m); meteors.length = 0;
  }
  function notifyIngest(ids) {
    if (!Array.isArray(ids)) return;
    for (const id of ids) {
      const s = cardStar.get(id); if (!s || ingestQueue.includes(id) || meteors.some(m => m.ingest && m.id === id) || ingestArrivals.some(a => a.group.userData.memoryId === id)) continue;
      ingestQueue.push(id);
    }
    while (ingestQueue.length > 24) ingestQueue.shift();
  }
  function finishIngest(m, now) {   // 流星到站：星位闪一下
    const p = new THREE.Group(); p.name = 'memory-ingestion-arrival'; p.userData.memoryId = m.id;
    const pulse = sprite(new THREE.Color(1.15, .85, .35), 1, 38, p); pulse.name = 'memory-ingestion-arrival-pulse'; p.add(pulse); dyn.add(p);
    ingestArrivals.push({ group: p, pulse, start: now, duration: reducedMotion ? 1 : 650 });
  }
  function updateIngestion(now) {
    while (ingestQueue.length && meteors.length < MAX_METEORS) { const s = cardStar.get(ingestQueue.shift()); if (s) launchMeteor(s, now, true); }
    for (let i = ingestArrivals.length - 1; i >= 0; i--) {
      const a = ingestArrivals[i], s = cardStar.get(a.group.userData.memoryId), u = (now - a.start) / a.duration;
      if (!s || u >= 1) { dyn.remove(a.group); a.pulse.material.dispose(); ingestArrivals.splice(i, 1); continue; }
      a.group.position.copy(starWorld(s, new V())); a.pulse.material.opacity = Math.max(0, 1 - u); a.group.scale.setScalar(1 + u * .8);
    }
  }
  const right = new V(), up = new V(), tmp = new V(), tmp2 = new V();


  function clear() {
    clearIngestion();
    dyn.traverse(o => { if (o.geometry) o.geometry.dispose(); if (o.material && o.material.isShaderMaterial && !SHARED.includes(o.material)) o.material.dispose(); });
    for (const g of GAL) if (g.grp !== core) { scene.remove(g.grp); g.grp.traverse(o => { if (o.geometry) o.geometry.dispose(); if (o.material && !SHARED.includes(o.material) && o.material.dispose) o.material.dispose(); }); }
    if (coreOrbits) { core.remove(coreOrbits); coreOrbits.traverse(o => { if (o.geometry) o.geometry.dispose(); if (o.material && !SHARED.includes(o.material) && o.material.dispose) o.material.dispose(); }); coreOrbits = null; }
    dyn.clear(); dyn.userData.routeMeshes = []; GAL = []; groups = []; cardStar = new Map(); linkObj = null; linkFocus = '§'; dustMats.length = 0; dustMats.push(galMat); if (detailGalaxy) dustMats.push(detailGalaxy.material); trailMats.length = 0;
  }
  // 展开网关星座时，屏幕中央那颗放大的星系：和网关同一份粒子几何，自己一份材质
  function ensureDetailGalaxy() {
    if (detailGalaxy) return detailGalaxy;
    const m = dustMaterial(); dustMats.push(m);
    detailGalaxy = new THREE.Points(galaxy.geometry, m); detailGalaxy.frustumCulled = false; detailGalaxy.visible = false; detailGalaxy.rotation.copy(galaxy.rotation); scene.add(detailGalaxy);
    return detailGalaxy;
  }
  function clearDetailGalaxy() {
    if (!detailGalaxy) return;
    detailGalaxy.visible = false; detailGalaxy.position.set(0, 0, 0); detailGalaxy.scale.setScalar(1);
  }

  const SHARED = [lineMat, routeMat, pipeMat, linkMat, orbitMat, sparkMat];

  // galaxies: [{ id, name, kind: 'core' | 'team' }]；clusters: [{ id, gal, color, cards }]；links: [{ a, b }]
  function setData({ galaxies, clusters, links }) {
    clear(); LINKS = links || [];
    const teams = galaxies.filter(g => g.kind === 'team'), nT = Math.max(1, teams.length);
    const RG0 = 2000, RGS = 400, RG = RG0;            // 第 i 颗行星的轨道半径 RG0 + i × RGS；最内轨 ≥ 1.8 × 星系外缘（≈1100）
    const maxR = RG0 + Math.max(0, teams.length - 1) * RGS, RMAX = maxR;
    RFIT = maxR + 56 * NEB_TEAM * .8; fitHome();   // 初始镜头：所有团队 + 星云刚好入画，留约 8% 边距
    const galById = new Map();
    const byGal = new Map(); for (const cl of clusters) { const k = galaxies.some(g => g.id === cl.gal) ? cl.gal : '__core'; if (!byGal.has(k)) byGal.set(k, []); byGal.get(k).push(cl); }
    // 每个团队一条很淡的金色轨道（上面几段光慢慢滑过），轨道上两三颗金色小火花在走
    teams.forEach((_, i) => {
      const RO = RG0 + i * RGS, og = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(circle(RO, 240), 3)), aa = [];
      for (let q = 0; q < 240; q++) aa.push(q / 240 * TAU, (q + 1) / 240 * TAU); og.setAttribute('aA', new THREE.Float32BufferAttribute(aa, 1)); dyn.add(new THREE.LineSegments(og, orbitMat));
      const ns = 2 + (i % 2), sg = new THREE.BufferGeometry(), sA = [], sW = [], sR = [];
      for (let q = 0; q < ns; q++) { sA.push(q / ns * TAU + i * 1.7); sW.push((.05 + .03 * hashf(i, q)) * (q % 2 ? -1 : 1) * Math.pow(RMAX / RO, 1.2) * .5); sR.push(RO); }
      sg.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(ns * 3), 3));
      for (const [k, v] of [['aA', sA], ['aW', sW], ['aR', sR]]) sg.setAttribute(k, new THREE.Float32BufferAttribute(v, 1));
      const sp = new THREE.Points(sg, sparkMat); sp.frustumCulled = false; dyn.add(sp);
    });
    for (const g of galaxies) {
      if (g.kind === 'core') { g.grp = core; g.home = new V(0, 0, 0); g.R = SUN_R * 1.9; g.Rb = SUN_R; GAL.push(g); galById.set(g.id, g); continue; }
      const i = teams.indexOf(g), a = Math.PI + (i + (i % 2) * .5) / nT * TAU, hue = new THREE.Color(...NEBULA[i % NEBULA.length]);
      const n = (byGal.get(g.id) || []).reduce((s, cl) => s + cl.cards.length, 0), Rp = Math.min(56, 40 + 12 * Math.log2(1 + n / 40));   // 星云尺寸对数缩放并封顶（大团队不撑成巨球）
      const RO = RG0 + i * RGS;
      g.home = new V(Math.cos(a) * RO, 0, Math.sin(a) * RO); g.R = Rp * 1.5; g.hue = hue; g.Rb = Rp; g.ang = a; g.ang0 = a; g.RO = RO;
      g.w = TAU / 240 * (1 + .06 * (1 - RO / RMAX));   // 公转：约 4 分钟一圈，内圈只快一点点——各团队几乎同步转，始终均匀环绕一圈，不会过几分钟就挤到一边
      const grp = new THREE.Group(); grp.position.copy(g.home); scene.add(grp); g.grp = grp;
      // 团队星云（粒子数按记忆量略增，封顶）：整团慢慢自转
      const body = new THREE.Group(); body.rotation.z = (hashf(g.id, 4) - .5) * .5; grp.add(body);
      const nm = dustMaterial(); dustMats.push(nm); g.bodyMaterial = nm;
      nm.uniforms.uLevel.value = Math.min(1, Math.sqrt(3200 / (3400 + Math.min(1800, n * 25)))); nm.uniforms.uCap.value = 14;   // 点多的团队按总能量归一，颜色保持本色不糊白
      const neb = nebulaPoints(hue, Rp * NEB_TEAM * .8, hashf(g.id, 9), 3400 + Math.min(1800, n * 25)).points(nm); neb.name = 'team-nebula'; body.add(neb);
      grp.userData = { body, R: Rp * 1.5 };
      GAL.push(g); galById.set(g.id, g);
      // 主管：恒星表面 → 行星表面，微微拱起
      if (galaxies.some(gal => gal.kind === 'core')) {
        // 星云 → 星系的气流就是连接（原来那根细直线主管已去掉，银河带足够表达）
        g.stream = createStream(hue, STREAM_GOLD, hashf(g.id, 11), 2200, Rp * 1.1); dyn.add(g.stream.pts);
      }
    }
    // 卫星：同一颗行星的卫星在同一个轨道面上，半径一圈圈排开，相位按黄金角错开
    for (const [gid, list] of byGal) {
      const g = galById.get(gid) || GAL[0], isCore = g.kind === 'core';
      const plane = new THREE.Group();
      plane.rotation.set(isCore ? .1 : .32 + hashf(g.id, 5) * .25, 0, (hashf(g.id, 6) - .5) * (isCore ? .15 : .4));
      if (isCore) { coreOrbits = plane; core.add(plane); } else g.grp.add(plane);
      list.forEach((cl, k) => {
        cl.galObj=g;
        if(cl.id===g.id+':pub' || cl.id==='__pub') { cl.orbit=null;cl.home=g.grp.position.clone();return; }
        const n = cl.cards.length, mR = 11 + Math.min(12, Math.sqrt(n) * 2.6), rad = isCore ? 470 + k * 66 : g.Rb * 2.1 + 36 + k * 50;
        const spin = new THREE.Group(); plane.add(spin); let tm = null;
        {                                             // 轨道线 = 卫星身后的彗尾（跟卫星一起转）
          const og = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(circle(rad, 160), 3)), aa = [];
          for (let q = 0; q < 160; q++) aa.push(q / 160 * TAU, (q + 1) / 160 * TAU);
          og.setAttribute('aA', new THREE.Float32BufferAttribute(aa, 1));
          tm = trailOrbitMaterial(ORBIT_GOLD.clone().multiplyScalar(.45)); trailMats.push({ m: tm, g, cl });
          spin.add(new THREE.LineSegments(og, tm));
        }
        // 身份卡星云：颜色取团队的色相、往自己的星联色偏一点（网关的卫星直接用星联色）
        const hue = isCore ? networkColor(cl.id) : g.hue.clone().lerp(networkColor(cl.id), .4), mm = dustMaterial(); dustMats.push(mm); mm.uniforms.uCap.value = 12;
        const moon = new THREE.Group(); moon.position.set(rad, 0, 0); spin.add(moon);
        const neb = nebulaPoints(hue, mR * NEB_CARD, hashf(cl.id, 9), 1600 + Math.min(1200, n * 30)).points(mm); neb.name = 'identity-nebula'; moon.add(neb);
        const c = new THREE.LineCurve3(new V(g.Rb * 1.08, 0, 0), new V(rad - mR * 1.5, 0, 0));
        const pipe = new THREE.Mesh(tag(new THREE.TubeGeometry(c, 12, 1.4, 6, false), { aLen: c.getLength(), aSeed: hashf(cl.id), aColor: [1, .86, .62], aHi: 1, aDuty: .07 }), pipeMat); pipe.visible=false; spin.add(pipe);
        const halo = new THREE.Mesh(new THREE.SphereGeometry(mR*1.2,24,16), new THREE.MeshBasicMaterial({color:0xffdf9c,wireframe:true,transparent:true,opacity:.65,depthWrite:false}));
        halo.name='identity-selection-outline'; halo.visible=false; moon.add(halo);
        // 卫星星云 → 所属团队星云（网关的卫星 → 星系核）的一小股气流
        const stream = createStream(hue, isCore ? STREAM_GOLD : g.hue, hashf(cl.id, 12), 420, mR * 2.2); dyn.add(stream.pts);
        cl.orbit = { stream, spin, halo, w: TAU / ((isCore ? 150 : 64) + k * 26), ph: k * 2.39996 + hashf(cl.id) * .4, moon, mm, pipe: c, mR, rad, tm };
        cl.galObj = g;
        spin.rotation.y = cl.orbit.ph; plane.updateMatrixWorld(true);
        cl.home = moon.getWorldPosition(new V());
      });
    }
    // 星联网络：每个星座的星点（记忆）围在卫星旁，最小生成树连线；始终朝向镜头
    for (const cl of clusters) {
      const n = cl.cards.length, r = rng(Math.floor(hashf(cl.id) * 1e9));
      const R = 30 + Math.sqrt(n) * 16, pts = [], mR = cl.orbit ? cl.orbit.mR : 14;
      if (n > 600) {
        // 大簇：黄金角螺旋一次撒点，均匀且不重叠；原来 40 轮 O(n²) 松弛在几千颗时要好几秒
        for (let i = 0; i < n; i++) { const t = (i + .5) / n, a = i * 2.399963229728653, d = mR * 2 + Math.sqrt(t) * (R - mR * 2); pts.push([Math.cos(a) * d * 1.25, Math.sin(a) * d * .85]); }
      } else {
        for (let i = 0; i < n; i++) { const a = r() * TAU, d = mR * 2 + Math.sqrt(r()) * (R - mR * 2); pts.push([Math.cos(a) * d * 1.25, Math.sin(a) * d * .85]); }
        for (let it = 0; it < 40; it++) for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
          const dx = pts[j][0] - pts[i][0], dy = pts[j][1] - pts[i][1], d = Math.hypot(dx, dy) || .01;
          if (d < 24) { const k = (24 - d) / d * .5; pts[i][0] -= dx * k; pts[i][1] -= dy * k; pts[j][0] += dx * k; pts[j][1] += dy * k; }
        }
      }
      const color = networkColor(cl.id), isPub = cl.id === '__pub';
      const g = new THREE.Group(); dyn.add(g);
      if (isPub) {   // 中心的公共记忆：一团彩色星云（粉 / 紫 / 青 / 金几层叠加），不画蓝色网线
        const layers = [[PUB_NEB[0], 1, 0], [PUB_NEB[1], .85, .35], [PUB_NEB[2], .75, -.4], [PUB_NEB[3], .55, .1]];
        layers.forEach(([c3, sc, off], li) => {
          const mm = dustMaterial(); dustMats.push(mm); mm.uniforms.uCap.value = 26; mm.uniforms.uLevel.value = 1.15;   // 各色云团错开放：叠在一起会加成白色
          const neb = nebulaPoints(new THREE.Color(...c3), SUN_R * 2.1 * sc, hashf(cl.id, 20 + li), 2600).points(mm);
          const la = li * TAU / layers.length + .6; neb.position.set(Math.cos(la) * SUN_R * .55, Math.sin(la) * SUN_R * .4, 0); neb.name = 'public-nebula'; g.add(neb);
        });
      }
      const N1 = Math.max(1, n), P = new Float32Array(N1 * 3), C = new Float32Array(N1 * 3), S = new Float32Array(N1), PH = new Float32Array(N1), HI = new Float32Array(N1).fill(1);
      const DENS = Math.max(.3, Math.sqrt(120 / Math.max(120, Math.min(n, OVERVIEW_NODE_CAP))));   // 星多的星座单颗变小：几千颗叠加也不糊成白团
      cl.cards.forEach((c, i) => {
        P.set([pts[i][0], pts[i][1], 0], i * 3);
        const kc = isPub ? new THREE.Color(...PUB_NEB[Math.floor(hashf(c.id, 3) * PUB_NEB.length)]) : KIND_COL[c.kind] ? new THREE.Color(...KIND_COL[c.kind]) : color.clone(); kc.lerp(new THREE.Color(1, 1, 1), isPub ? .15 : .04);   // 保留各类色相，避免白光叠加后趋同
        const dk = Math.min(1, Math.max(.12, DENS * DENS * 1.3)); C.set([kc.r * dk, kc.g * dk, kc.b * dk], i * 3);   // 密的星座整体压暗，保持本色
        S[i] = (30 + (c.importance || 0) * 6 + (c.pinned ? 10 : 0) + Math.min(12, (c.degree || 0) * 2)) * DENS; PH[i] = hashf(c.id);
        cardStar.set(c.id, { card: c, i, lx: pts[i][0], ly: pts[i][1], cl, grp: null });
      });
      const sg = new THREE.BufferGeometry();
      for (const [k, v, sz] of [['position', P, 3], ['aColor', C, 3], ['aSize', S, 1], ['aPhase', PH, 1], ['aHi', HI, 1]]) sg.setAttribute(k, new THREE.BufferAttribute(v, sz));
      const stars = new THREE.Points(sg, memoryMaterial()); stars.visible = n > 0; stars.frustumCulled = false; stars.userData.nodeCount = n; stars.userData.overviewCount = Math.min(n, OVERVIEW_NODE_CAP); stars.userData.visibleCount = n; g.add(stars);
      const E = constellationEdges(pts);
      // Overview drawRange is a prefix, so place edges among the first 3000 nodes first.
      E.sort((a, b) => Number(b[0] < OVERVIEW_NODE_CAP && b[1] < OVERVIEW_NODE_CAP) - Number(a[0] < OVERVIEW_NODE_CAP && a[1] < OVERVIEW_NODE_CAP));
      const overviewEdgeCount = E.findIndex(([a, b]) => a >= OVERVIEW_NODE_CAP || b >= OVERVIEW_NODE_CAP);
      const overviewEdges = overviewEdgeCount < 0 ? E.length : overviewEdgeCount;
      const lp = [], la = { aU: [], aLen: [], aSeed: [], aColor: [], aHi: [], aDuty: [] };
      for (const [a, b] of E) {
        const L = Math.hypot(pts[b][0] - pts[a][0], pts[b][1] - pts[a][1]), sd = hashf(cl.id, a * 31 + b);
        lp.push(pts[a][0], pts[a][1], 0, pts[b][0], pts[b][1], 0);
        la.aU.push(0, 1); la.aLen.push(L, L); la.aSeed.push(sd, sd); { const lk = Math.min(1, Math.max(.08, DENS * DENS)); la.aColor.push(color.r*lk,color.g*lk,color.b*lk,color.r*lk,color.g*lk,color.b*lk); } la.aHi.push(1, 1); la.aDuty.push(.25, .25);
      }
      let lines = null;
      if (lp.length && !isPub) {
        const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.Float32BufferAttribute(lp, 3));
        for (const [k, v] of Object.entries(la)) lg.setAttribute(k, new THREE.Float32BufferAttribute(v, k === 'aColor' ? 3 : 1));
        lines = new THREE.LineSegments(lg, lineMat); g.add(lines);
      }
      stars.userData.overviewEdgeCount = overviewEdges;
      const G = { cl, g, stars, lines, color, edges: E, basePositions: P.slice(), R: R * 1.25, pos: (cl.home || new V()).clone(), scale: 1, lv: 1 };
      for (const s of cardStar.values()) if (s.cl === cl) s.grp = G;
      groups.push(G);
    }
    buildLinks();
  }

  // 记忆之间的关联：每帧按星的位置重算的弧线（星联网络朝向镜头，位置会随镜头变）
  function buildLinks() {
    const all = LINKS.filter(l => cardStar.has(l.a) && cardStar.has(l.b));
    // 上万张卡时关联会到几万条：概览里本来就分辨不出来，均匀抽样压住每帧开销（手动连的线永远保留）
    const CAP = 20000, step = all.length > CAP ? Math.ceil(all.length / CAP) : 1;
    const ls = step > 1 ? all.filter((l, i) => l.kind === 'manual' || i % step === 0) : all;
    const n = ls.length, seg = n > 8000 ? 12 : 24;
    if (!n) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * seg * 6), 3));
    const at = { aU: new Float32Array(n * seg * 2), aLen: new Float32Array(n * seg * 2), aSeed: new Float32Array(n * seg * 2), aColor: new Float32Array(n * seg * 6), aHi: new Float32Array(n * seg * 2).fill(1), aDuty: new Float32Array(n * seg * 2).fill(.18) };
    ls.forEach((l, li) => { const sd = hashf(l.a + l.b); for (let i = 0; i < seg; i++) for (let e = 0; e < 2; e++) { const k = (li * seg + i) * 2 + e; at.aU[k] = (i + e) / seg; at.aSeed[k] = sd; const lc = networkColor(cardStar.get(l.a).cl.id).lerp(networkColor(cardStar.get(l.b).cl.id),.5); at.aColor.set([lc.r,lc.g,lc.b], k * 3); } });
    for (const [k, v] of Object.entries(at)) g.setAttribute(k, new THREE.BufferAttribute(v, k === 'aColor' ? 3 : 1));
    linkObj = new THREE.LineSegments(g, linkMat); linkObj.frustumCulled = false; linkObj.userData.ls = ls; linkObj.userData.seg = seg; dyn.add(linkObj);
  }
  const bez = (a, c, b, u, out) => { const v = 1 - u; return out.set(v * v * a.x + 2 * v * u * c.x + u * u * b.x, v * v * a.y + 2 * v * u * c.y + u * u * b.y, v * v * a.z + 2 * v * u * c.z + u * u * b.z); };
  function starWorld(s, out) { const G = s.grp; return out.fromBufferAttribute(G.stars.geometry.attributes.position, s.i).multiplyScalar(G.scale).applyQuaternion(G.g.quaternion).add(G.pos); }
  let linkFocus = '§';
  function updateLinks(focus, show, selectedCluster = null, detail = false, center = null) {
    if (!linkObj) return;
    linkObj.visible = show; if (!show) return;
    const ls = linkObj.userData.ls, seg = linkObj.userData.seg || 24, pos = linkObj.geometry.attributes.position.array, len = linkObj.geometry.attributes.aLen.array;
    const A = new V(), B = new V(), C = new V(), p0 = new V(), p1 = new V();
    ls.forEach((l, li) => {
      const sa = cardStar.get(l.a), sb = cardStar.get(l.b);
      if (!sa.grp.g.visible || !sb.grp.g.visible || (!detail && (sa.i >= sa.grp._visibleCount || sb.i >= sb.grp._visibleCount))) { pos.fill(0, li*seg*6, (li+1)*seg*6); return; }
      starWorld(sa, A); starWorld(sb, B);
      C.copy(A).add(B).multiplyScalar(.5).addScaledVector(up, A.distanceTo(B) * .22);
      if (detail && center) {
        const origin=sa.grp===sb.grp ? sa.grp.pos : center;
        C.copy(A).add(B).multiplyScalar(.5).sub(origin);
        if (C.lengthSq()<1) C.set(0,1,0);
        C.normalize().multiplyScalar(Math.max(A.distanceTo(origin),B.distanceTo(origin))*1.8).add(origin);
      }
      const L = A.distanceTo(B) * 1.08;
      for (let i = 0; i < seg; i++) { bez(A, C, B, i / seg, p0); bez(A, C, B, (i + 1) / seg, p1); pos.set([p0.x, p0.y, p0.z, p1.x, p1.y, p1.z], (li * seg + i) * 6); len[(li * seg + i) * 2] = len[(li * seg + i) * 2 + 1] = L; }
    });
    linkObj.geometry.attributes.position.needsUpdate = true; linkObj.geometry.attributes.aLen.needsUpdate = true;
    const focusKey = String(focus || '') + '|' + String(selectedCluster || '') + '|' + detail;
    if (focusKey !== linkFocus) {
      linkFocus = focusKey;
      const hi = linkObj.geometry.attributes.aHi, color = linkObj.geometry.attributes.aColor;
      ls.forEach((l, li) => {
        const owned = selectedCluster && (cardStar.get(l.a).cl.id===selectedCluster || cardStar.get(l.b).cl.id===selectedCluster);
        const v = focus ? ((l.a===focus || l.b===focus) ? 3 : detail ? 0 : .12) : selectedCluster ? (owned ? 2.6 : .1) : 1;
        const linkColor = networkColor(cardStar.get(l.a).cl.id).lerp(networkColor(cardStar.get(l.b).cl.id),.5);
        for(let k=li*seg*2;k<(li+1)*seg*2;k++) { hi.array[k]=v; color.setXYZ(k,linkColor.r,linkColor.g,linkColor.b); }
      });
      hi.needsUpdate = true; color.needsUpdate = true;
    }
  }

  /* ---------- 能量流星：从某条臂梢沿切线甩出，弧线飞向星位；头是能量球，尾是向后变宽、变暗、变红的粒子彗尾（美术指导 v1） ---------- */
  const METEOR_N = 100, MAX_METEORS = 6, METEOR_LEAD = 350, METEOR_DUR = 2400, ARM_TIP = GAL_R * .85;
  const WG_C = [1, .96, .8], GOLD_C = [1, .72, .32], AMBER_C = [.85, .45, .16], UPV = new V(0, 1, 0);
  const tmpMet = new V(), tmpA = new V(), tmpB = new V(), tmpSide = new V(), tmpP = new V();
  const galaxySource = () => (detailGalaxy && detailGalaxy.visible ? detailGalaxy : galaxy);
  // 臂梢的世界坐标与切线方向（和着色器里的差速转同一套角度）
  function armTip(arm, out, tan) {
    const src = galaxySource(); src.updateMatrixWorld(true);
    const R = ARM_TIP, th = armAngle(arm, R) + phi * spinF(R);
    const L = new V(Math.cos(th) * R, 0, Math.sin(th) * R), T = new V(-Math.sin(th), 0, Math.cos(th));
    out.copy(L).applyMatrix4(src.matrixWorld);
    tan.copy(T).multiplyScalar(60).add(L).applyMatrix4(src.matrixWorld).sub(out).normalize();
    return out;
  }
  function meteorTailMaterial() {
    return new THREE.ShaderMaterial({
      uniforms: { uScale: { value: 1 } },
      vertexShader: `attribute vec3 aC; attribute float aA; attribute float aS; varying vec3 vC; varying float vA; uniform float uScale;
        void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0); vC = aC; vA = aA; gl_PointSize = clamp(aS * uScale / max(1.0, -mv.z), 1.5, 48.0); gl_Position = projectionMatrix * mv; }`,
      fragmentShader: `varying vec3 vC; varying float vA;
        void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
          gl_FragColor = vec4(vC * vA * (exp(-r2 * 6.0) * 0.85 + exp(-r2 * 2.0) * 0.25), 1.0); }`,
      blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
    });
  }
  function launchMeteor(s, now, ingest) {
    if (meteors.length >= MAX_METEORS) return false;
    const arm = nextArm; nextArm = (nextArm + 1) % ARM_K;
    if (!reducedMotion) launches.push({ t0: now, arm, amp: 1 });
    const P0 = new V(), T0 = new V(); armTip(arm, P0, T0);
    const E = starWorld(s, new V()), D = Math.max(1, P0.distanceTo(E));
    const C = P0.clone().addScaledVector(T0, D * .5).addScaledVector(UPV, D * .32);
    const grp = new THREE.Group(); if (ingest) grp.name = 'memory-ingestion-flight'; else grp.name = 'memory-replay-meteor'; grp.userData.memoryId = s.card.id; dyn.add(grp);
    const MK = Math.max(1, RFIT / 1200);   // 场景变大后流星跟着放大，远景里仍有 ~10px 亮头
    const outer = sprite(new THREE.Color(1, .6, .22), 0, 30 * MK, grp), inner = sprite(new THREE.Color(1.3, 1.15, .8), 0, 9 * MK, grp);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(METEOR_N * 3), 3));
    geo.setAttribute('aC', new THREE.BufferAttribute(new Float32Array(METEOR_N * 3), 3));
    geo.setAttribute('aA', new THREE.BufferAttribute(new Float32Array(METEOR_N), 1));
    geo.setAttribute('aS', new THREE.BufferAttribute(new Float32Array(METEOR_N), 1));
    const mat = meteorTailMaterial(), tail = new THREE.Points(geo, mat); tail.frustumCulled = false; grp.add(tail);
    meteors.push({ id: s.card.id, s, ingest, arm, t0: now + METEOR_LEAD, dur: METEOR_DUR, P0, C, E, grp, outer, inner, tail, geo, mat, MK, seed: Math.random() * 100, arrived: false });
    return true;
  }
  function disposeMeteor(m) {
    for (const sp of [m.outer, m.inner]) sp.material.dispose();
    dyn.remove(m.grp); m.geo.dispose(); m.mat.dispose();
  }
  function updateMeteors(now) {
    const N = METEOR_N;
    for (let i = meteors.length - 1; i >= 0; i--) {
      const m = meteors[i], tau = (now - m.t0) / m.dur, started = tau > 0;
      const after = tau > 1 ? (tau - 1) * m.dur / 400 : 0;
      if (started && !m.arrived && tau >= 1) { m.arrived = true; if (m.ingest) finishIngest(m, now); }   // 先到站再回收：掉帧 / 切回后台标签页时也不漏掉到站闪光
      if (after >= 1) { disposeMeteor(m); meteors.splice(i, 1); continue; }
      const u = smoother(Math.min(1, Math.max(0, tau))), fade = started ? 1 - Math.min(1, after) : 0;
      const hp = bez(m.P0, m.C, m.E, u, tmpMet), flick = 1 + .15 * Math.sin(62.8 * (now - m.t0) / 1000 + m.seed);
      const headA = started && tau < 1 ? Math.min(1, tau * 12) : 0;
      m.outer.position.copy(hp); m.inner.position.copy(hp);
      m.outer.material.opacity = .9 * headA * flick; m.outer.scale.setScalar(30 * m.MK * flick); m.inner.material.opacity = headA;
      const pos = m.geo.attributes.position.array, cc = m.geo.attributes.aC.array, aa = m.geo.attributes.aA.array, ss = m.geo.attributes.aS.array;
      for (let j = 0; j < N; j++) {
        const k = j / (N - 1), uj = Math.max(0, u - k * .45);
        bez(m.P0, m.C, m.E, Math.max(0, uj - .01), tmpA); bez(m.P0, m.C, m.E, Math.min(1, uj + .01), tmpB);
        const tg = tmpB.sub(tmpA).normalize(), side = tmpSide.crossVectors(tg, UPV).normalize();
        const rj = Math.sin(j * 12.9898 + m.seed * 78.233) * 43758.5453, rf = rj - Math.floor(rj), rk = Math.sin(j * 4.1 + m.seed) * .5 + .5;
        const spark = j % 11 === 0 ? 3 : 1;   // 少量细碎火花
        const sw = ((rf - .5) * k * 14 * spark + Math.sin(tau * 5 + j * .37) * k * 3) * m.MK, lift = (rk - .5) * k * 9 * spark * m.MK;   // 细尾，随机散开，不成排
        const p = bez(m.P0, m.C, m.E, uj, tmpP).addScaledVector(side, sw).addScaledVector(UPV, lift);
        pos[j * 3] = p.x; pos[j * 3 + 1] = p.y; pos[j * 3 + 2] = p.z;
        const cr = k < .35 ? mixc(WG_C, GOLD_C, k / .35) : mixc(GOLD_C, AMBER_C, Math.min(1, (k - .35) / .65));
        cc[j * 3] = cr[0]; cc[j * 3 + 1] = cr[1]; cc[j * 3 + 2] = cr[2];
        aa[j] = started ? Math.pow(1 - k, 1.3) * fade : 0;
        ss[j] = (j % 11 === 0 ? 12 : 7) * (1 - .7 * k) * m.MK;   // 尾宽只有头的 1–2 倍，向后渐细
      }
      for (const key of ['position', 'aC', 'aA', 'aS']) m.geo.attributes[key].needsUpdate = true;
      m.mat.uniforms.uScale.value = Hpx * .9;
    }
  }

  /* ---------- 镜头 / 布局 ---------- */
  let RFIT = 5400;   // 所有团队轨道 + 星云的外缘半径（初始镜头按它取景）
  let Wpx = 1, Hpx = 1, lastNow = 0, wasExp = false, lastExpandedCluster = null, saved = null, boostUntil = 0;
  const refCam = new THREE.PerspectiveCamera(32, 1, 10, 40000), refFwd = new V(), ORIGIN = new V();
  const REF = { pos: new V(0, Math.sin(.3) * 2600, Math.cos(.3) * 2600) };
  const plane = new THREE.Plane(), ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  function placeRef() { refCam.position.copy(REF.pos); refCam.lookAt(ORIGIN); refCam.updateMatrixWorld(); refCam.getWorldDirection(refFwd); }
  function screenToWorld(sx, sy, out) {   // 展开模式的屏幕槽位 → 正面参考镜头下、过原点的平面上的世界坐标
    ndc.set(sx / Wpx * 2 - 1, -(sy / Hpx) * 2 + 1); ray.setFromCamera(ndc, refCam);
    plane.setFromNormalAndCoplanarPoint(refFwd, ORIGIN); return ray.ray.intersectPlane(plane, out) || out.set(0, 0, 0);
  }
  function project(v, out) { tmp.copy(v).project(camera); out.x = (tmp.x + 1) / 2 * Wpx; out.y = (1 - tmp.y) / 2 * Hpx; out.z = tmp.z; return out; }
  function pxPerUnit(v) { tmp.copy(v).applyMatrix4(camera.matrixWorldInverse); return Hpx / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * Math.max(1, -tmp.z)); }

  /* ---------- 飞行：镜头沿一条拱起的弧线飞（smootherstep 起停，没有急停急起），途中视场张开、星空拉成光线 ---------- */
  const smoother = u => u * u * u * (u * (u * 6 - 15) + 10);
  let flight = null, focusGid = null, warpAmt = 0;
  const tq = new V(), tq2 = new V(), tq3 = new V(), tq4 = new V();
  // 跃迁星线：挂在镜头上的几百根短线，飞行时迎面扑来（只在飞的时候画）
  const WS = 520, wPos = new Float32Array(WS * 6), wCol = new Float32Array(WS * 6), wStar = [];
  { const r = rng(99); for (let i = 0; i < WS; i++) { const a = r() * TAU, rad = 160 + Math.pow(r(), .6) * 1500; wStar.push({ x: Math.cos(a) * rad, y: Math.sin(a) * rad * .62, z: -200 - r() * 3800, b: .35 + r() * .65 }); } }
  const wGeo = new THREE.BufferGeometry(); wGeo.setAttribute('position', new THREE.BufferAttribute(wPos, 3)); wGeo.setAttribute('color', new THREE.BufferAttribute(wCol, 3));
  const wLines = new THREE.LineSegments(wGeo, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false }));
  wLines.frustumCulled = false; wLines.visible = false; camera.add(wLines); scene.add(camera);
  function startFlight(p1, q1, dur = 1900, kick = 1, onDone = null) {
    const p0 = camera.position.clone(), q0 = controls.target.clone(), D = p0.distanceTo(p1);
    const c = p0.clone().lerp(p1, .5); c.y += D * .2; c.addScaledVector(p0.clone().sub(q0).normalize(), D * .12);   // 先抬起、略往后拉，再扑过去
    flight = { t0: performance.now(), dur, p0, p1: p1.clone(), c, q0, q1: q1.clone(), kick: Math.min(1, .3 + D / 2600) * kick, onDone, follow: null, f0: null };
    controls.enabled = false; controls.autoRotate = false;
  }
  function stepFlight(now) {
    const u = Math.min(1, Math.max(0, (now - flight.t0) / flight.dur)), e = smoother(u), eq = smoother(Math.min(1, u * 1.12));
    if (flight.follow) { tq3.copy(flight.follow.grp.position).sub(flight.f0); tq4.copy(flight.p1).add(tq3); bez(flight.p0, flight.c, tq4, e, camera.position); tq4.copy(flight.q1).add(tq3); controls.target.copy(flight.q0).lerp(tq4, eq); }
    else { bez(flight.p0, flight.c, flight.p1, e, camera.position); controls.target.copy(flight.q0).lerp(flight.q1, eq); }
    camera.lookAt(controls.target);
    const s = Math.sin(Math.PI * u); warpAmt = Math.pow(s, 1.6) * flight.kick;
    camera.fov = 32 + 8 * Math.pow(s, 1.3) * flight.kick; camera.updateProjectionMatrix();
    if (u >= 1) { const f = flight; flight = null; warpAmt = 0; camera.fov = 32; camera.updateProjectionMatrix(); lastTouch = now; if (f.onDone) f.onDone(); }
  }
  // 飞到一颗星前面：保持当前方位角，仰角压到约 24°，距离按它的卫星 / 星座外沿算
  function galView(g) {
    const tgt = g.grp.position.clone();
    let reach = g.kind === 'core' ? SUN_R * 3 : g.Rb * 2.6;
    if (g.kind !== 'core') for (const G of groups) if (G.cl.galObj === g && G.cl.orbit) reach = Math.max(reach, G.cl.orbit.rad + G.R * .8);
    const d = camera.position.clone().sub(controls.target); d.y = 0; if (d.lengthSq() < 1) d.set(0, 0, 1); d.normalize().multiplyScalar(Math.cos(.42)); d.y = Math.sin(.42);
    return [tgt.clone().addScaledVector(d, Math.max(560, reach * 3.6)), tgt];
  }
  function focusGal(id) {
    if (wasExp) return;
    const g = id && GAL.find(x => x.id === id);
    if (!g) { if (!focusGid) return; focusGid = null; startFlight(HOME.pos, HOME.tgt, 1800, .8); return; }
    if (focusGid === g.id && !flight) return;
    focusGid = g.id; const [p1, q1] = galView(g);
    startFlight(p1, q1, 1900, 1, () => {
      if (g.kind === 'team') g._last = g.grp.position.clone();
      g.reveal = performance.now();
      if (g.kind === 'core') flare(1.3);
      else shock(g.grp, g.hue.clone().multiplyScalar(.8), g.Rb * 1.4, g.Rb * 8, 1800, .5);
    });
    if (g.kind === 'team') { flight.follow = g; flight.f0 = g.grp.position.clone(); }
  }

  // st: { hover, sel, expanded, focusCluster }
  function render(now, st) {
    const t = now / 1000, dt = Math.min(.1, Math.max(0, (now - (lastNow || now)) / 1000)); lastNow = now;
    const ease = rate => 1 - Math.exp(-rate * dt);
    const exp = !!st.expanded, expChanged = exp !== wasExp, focusChanged = exp && st.focusCluster !== lastExpandedCluster, layoutChanged = expChanged || focusChanged;
    for (const g of GAL) if (g.kind === 'team') {      // 公转
      g.ang = g.ang0 + t * g.w; g.home.set(Math.cos(g.ang) * g.RO, 0, Math.sin(g.ang) * g.RO); g.grp.position.copy(g.home);
    }
    const fg = focusGid && GAL.find(x => x.id === focusGid);
    if (fg && fg.kind === 'team' && !flight && !exp && fg._last) { tq2.copy(fg.grp.position).sub(fg._last); camera.position.add(tq2); controls.target.add(tq2); }
    if (fg) fg._last = (fg._last || new V()).copy(fg.grp.position);
    // 镜头：开场从远处飞进来；展开时飞到正面参考机位、收起时飞回原来的位置——都是按时间缓动的飞行
    if (intro) { intro = false; startFlight(HOME.pos, HOME.tgt, 3200, .45); }
    if (exp && !wasExp) { saved = { pos: (flight ? flight.p1 : camera.position).clone(), tgt: (flight ? flight.q1 : controls.target).clone() }; flight = null; startFlight(REF.pos, ORIGIN, 1500, .5); }
    if (!exp && wasExp) { const sv = saved || { pos: HOME.pos, tgt: HOME.tgt }; saved = null; startFlight(sv.pos, sv.tgt, 1500, .5); }
    wasExp = exp; lastExpandedCluster = exp ? (st.focusCluster || null) : null;
    if (flight) stepFlight(now);
    else if (exp) { controls.enabled = true; controls.autoRotate = false; controls.update(); }
    else { controls.enabled = true; if (!controls.autoRotate && now - lastTouch > 20000) controls.autoRotate = true; controls.update(); }
    camera.updateMatrixWorld();
    right.setFromMatrixColumn(camera.matrixWorld, 0); up.setFromMatrixColumn(camera.matrixWorld, 1);
    for (const m of [lineMat, routeMat, pipeMat, linkMat]) m.uniforms.uTime.value = t;
    orbitMat.uniforms.uTime.value = t; sparkMat.uniforms.uTime.value = t; sparkMat.uniforms.uScale.value = Hpx * .9;
    const boost = Math.max(0, Math.min(1, (boostUntil - now) / 900));   // 演示快结束时 0.9 秒淡出
    routeMat.uniforms.uBoost.value = boost; pipeMat.uniforms.uBoost.value = boost; linkMat.uniforms.uBoost.value = Math.max(.1,boost * .7); lineMat.uniforms.uBoost.value = boost * .5;
    SKY.update(t, renderer.getPixelRatio());
    // 星系 / 星云：粒子材质的时间、尺寸；星系核的耀斑慢慢退
    sunFlare *= Math.exp(-dt * 1.4);
    for (const m of dustMats) { m.uniforms.uTime.value = t; m.uniforms.uScale.value = Hpx * .9; }
    galMat.uniforms.uFlare.value = sunFlare * 1.6;
    for (let i = shocks.length - 1; i >= 0; i--) {
      const k = shocks[i], u = (now - k.t0) / k.dur;
      if (u >= 1) { k.sp.parent && k.sp.parent.remove(k.sp); k.sp.material.dispose(); shocks.splice(i, 1); continue; }
      const e = 1 - Math.pow(1 - u, 3); k.sp.scale.setScalar(k.r0 + (k.r1 - k.r0) * e); k.sp.material.opacity = k.op * Math.pow(1 - u, 1.6);
    }
    // 星系 / 团队星云：总览保留完整轨道；expanded 把选中星座所属团队居中，周围展示同团队星链
    const focusCluster = st.focusCluster && groups.find(G => G.cl.id === st.focusCluster);
    const centerGal = focusCluster?.cl.galObj || GAL.find(g => g.kind === 'core') || GAL[0];
    const expandedCenter = exp && centerGal;
    const centerWorld = expandedCenter ? screenToWorld(Wpx * .5, Hpx * .53, tq2).clone() : ORIGIN;
    const centerScale = expandedCenter && centerGal.kind === 'team'
      ? Math.max(.9, (2600 * Math.tan(THREE.MathUtils.degToRad(16)) * .32) / centerGal.Rb) : 1;
    let ti = 0;
    for (const g of GAL) {
      const gr = g.grp;
      if (g.kind === 'team') {
        if (layoutChanged) { const selected = expandedCenter && g === centerGal; g.mv = { from: gr.position.clone(), to: selected ? centerWorld.clone() : g.home.clone(), s0: gr.scale.x, ts: selected ? centerScale : (exp ? .16 : 1), t0: now + ti * 90, dur: selected ? 1250 : 950 }; }
        const mv = g.mv, target = expandedCenter && g === centerGal ? centerWorld : g.home, ts = expandedCenter && g === centerGal ? centerScale : exp ? .16 : 1;
        if (mv) { const u = Math.max(0, Math.min(1, (now - mv.t0) / mv.dur)), e = smoother(u); gr.position.copy(mv.from).lerp(mv.to || target, e); gr.scale.setScalar(mv.s0 + ((mv.ts == null ? ts : mv.ts) - mv.s0) * e); if (u >= 1) g.mv = null; }
        else { gr.position.copy(target); gr.scale.setScalar(ts); }
        gr.visible = gr.scale.x > .012; gr.userData.body.rotation.y = t * .04 + hashf(g.id) * 6; ti++;
      } else {
        if (layoutChanged) g.mv = { from: gr.position.clone(), to: g.home.clone(), s0: gr.scale.x, ts: exp ? .001 : 1, t0: now, dur: 1050 };
        const mv = g.mv, ts = exp ? .001 : 1;
        if (mv) { const u = Math.max(0, Math.min(1, (now - mv.t0) / mv.dur)), e = smoother(u); gr.position.copy(mv.from).lerp(mv.to || g.home, e); gr.scale.setScalar(mv.s0 + (ts - mv.s0) * e); if (u >= 1) g.mv = null; }
        else { gr.position.copy(g.home); gr.scale.setScalar(ts); }
        gr.visible = gr.scale.x > .012;
      }
    }
    if (expandedCenter && centerGal.kind === 'core') {
      const dp = ensureDetailGalaxy(), targetR = 2600 * Math.tan(THREE.MathUtils.degToRad(16)) * .32;
      dp.visible = true; dp.position.copy(centerWorld); dp.scale.setScalar(targetR * 1.8 / GAL_R); dp.material.uniforms.uFlare.value = sunFlare * 1.6; core.visible = false;
    } else { clearDetailGalaxy(); core.visible = true; }
    if (!exp) clearDetailGalaxy();
    if (coreOrbits) coreOrbits.visible = !exp || (expandedCenter && centerGal.kind === 'core');
    // 星云：聚焦后那团刚到站时亮一下
    for (const g of GAL) if (g.kind === 'team' && g.bodyMaterial) g.bodyMaterial.uniforms.uFlare.value = g.reveal ? Math.exp(-(now - g.reveal) / 900) * 1.2 : 0;
    // 卫星沿轨道转；星联网络的中心跟着卫星走
    for (const G of groups) { const o = G.cl.orbit; if (o) { o.spin.rotation.y = o.ph + t * o.w; o.spin.updateMatrixWorld(true); o.moon.getWorldPosition(G.cl.home); } }
    // 星联网络：总览跟随真实卫星；expanded 围绕选中行星排布，同团队星链可见，其他团队淡出
    const focus = st.hover || st.sel;
    const expandedGroups = expandedCenter ? groups.filter(G => G.cl.galObj === centerGal) : [];
    if (layoutChanged) groups.forEach((G, i) => {
      const sameTeam = expandedCenter && G.cl.galObj === centerGal;
      let target = G.cl.home, scale = 1;
      if (exp) {
        if (sameTeam) {
          const ix = expandedGroups.indexOf(G), count = Math.max(1, expandedGroups.length), a = ix / count * TAU - Math.PI * .5;
          const rr = Math.min(Hpx * .27, Wpx * .18) + (ix % 3) * Math.min(48, Hpx * .045);
          const sx = Wpx * .5 + Math.cos(a) * rr, sy = Hpx * .53 + Math.sin(a) * rr * .72;
          target = screenToWorld(sx, sy, tq);
          if (G.cl.id === st.focusCluster) target = screenToWorld(Wpx * .5 + Math.min(Wpx * .22, Hpx * .25), Hpx * .34, tq);
          scale = G.cl.id === st.focusCluster ? .9 : .72;
        } else scale = .18;
      }
      G.mv = { from: G.pos.clone(), to: target.clone(), s0: G.scale, ts: scale, t0: now + i * 45, dur: sameTeam ? 1150 : 900 };
    });
    groups.forEach(G => {
      const sameTeam = expandedCenter && G.cl.galObj === centerGal;
      let tp = G.cl.home, ts = 1;
      if (exp && sameTeam) {
        const ix = expandedGroups.indexOf(G), count = Math.max(1, expandedGroups.length), a = ix / count * TAU - Math.PI * .5;
        const rr = Math.min(Hpx * .27, Wpx * .18) + (ix % 3) * Math.min(48, Hpx * .045);
        tp = screenToWorld(Wpx * .5 + Math.cos(a) * rr, Hpx * .53 + Math.sin(a) * rr * .72, tq);
        if (G.cl.id === st.focusCluster) tp = screenToWorld(Wpx * .5 + Math.min(Wpx * .22, Hpx * .25), Hpx * .34, tq);
        ts = G.cl.id === st.focusCluster ? .9 : .72;
      } else if (exp) ts = .18;
      if (G.mv) { const u = Math.max(0, Math.min(1, (now - G.mv.t0) / G.mv.dur)), e = smoother(u); G.pos.copy(G.mv.from).lerp(G.mv.to || tp, e).addScaledVector(up, Math.sin(Math.PI * e) * (sameTeam ? 55 : 20)); G.scale = G.mv.s0 + ((G.mv.ts == null ? ts : G.mv.ts) - G.mv.s0) * e; if (u >= 1) G.mv = null; }
      else { G.pos.copy(tp); G.scale = ts; }
      if (!exp || sameTeam) {
        const orbit=G.cl.orbit;
        const bodyRadius=orbit ? orbit.mR * G.cl.galObj.grp.scale.x : (exp ? 2600*Math.tan(Math.PI*16/180)*.32 : G.cl.galObj.Rb);
        const radius=Math.max(55,bodyRadius*(orbit ? 2.8 : 1.4));
        if(orbit) orbit.moon.getWorldPosition(G.pos); else if(exp) G.pos.copy(centerWorld); else G.cl.galObj.grp.getWorldPosition(G.pos);
        G.scale = 1; G.mv = null; G.g.quaternion.identity();
        const positions = G.stars.geometry.attributes.position;
        const n = G.cl.cards.length;
        for (let i = 0; i < n; i++) {
          const y=1-2*(i+.5)/n, a=i*2.399963229728653+hashf(G.cl.id)*TAU;
          const w=Math.sqrt(1-y*y);
          positions.setXYZ(i,Math.cos(a)*w*radius,y*radius,Math.sin(a)*w*radius);
        }
        positions.needsUpdate = true; G.stars.frustumCulled = false;
      } else {
        G.stars.geometry.attributes.position.array.set(G.basePositions);
        G.stars.geometry.attributes.position.needsUpdate = true;
        G.g.quaternion.copy(camera.quaternion);
      }
      const visibleCount = overviewVisibleCount(G.cl.cards.length, exp && sameTeam);
      G.stars.geometry.setDrawRange(0, visibleCount);
      G.stars.userData.visibleCount = visibleCount;
      G._visibleCount = visibleCount;
      if (G.lines) {
        const p = G.stars.geometry.attributes.position, linePos = G.lines.geometry.attributes.position;
        G.edges.forEach(([a,b],i)=>{ linePos.setXYZ(i*2,p.getX(a),p.getY(a),p.getZ(a)); linePos.setXYZ(i*2+1,p.getX(b),p.getY(b),p.getZ(b)); });
        linePos.needsUpdate = true; G.lines.frustumCulled = false;
        const visibleEdges = visibleCount === G.stars.userData.nodeCount ? G.edges.length : G.stars.userData.overviewEdgeCount;
        G.lines.geometry.setDrawRange(0, exp ? G.edges.length * 2 : visibleEdges * 2);
        // In detail only real memory relationships are drawn; constellation scaffolding is overview-only.
        G.lines.visible = !exp;
      }
      G.g.position.copy(G.pos); G.g.scale.setScalar(G.scale);
      G.g.visible = !exp || sameTeam;
      const chosen = st.highlightCluster === G.cl.id;
      const dim = exp ? (sameTeam ? (st.highlightCluster ? (chosen ? 2.4 : .14) : 1) : 0) : st.focusCluster && st.focusCluster !== G.cl.id ? .6 : 1;
      if (G.cl.orbit?.halo) G.cl.orbit.halo.visible=false;   // 点击身份卡不再显示黄色选中线框球体（星链轮廓），省资源
      G.lv += (dim - G.lv) * ease(6);
      if (G.cl.orbit) { G.cl.orbit.mm.uniforms.uLevel.value = (.35 + .65 * G.lv) * Math.min(1, Math.sqrt(500 / Math.max(1, G.cl.cards.length))); const tm = G.cl.orbit.tm, gg = G.cl.galObj; if (tm) { tm.uniforms.uLevel.value = .35 + .65 * G.lv; tm.uniforms.uGlow.value = gg && gg.reveal ? Math.exp(-(now - gg.reveal) / 900) : 0; } }
      G.stars.material.uniforms.uTime.value = t; G.stars.material.uniforms.uScale.value = Hpx * .9; G.stars.material.uniforms.uLevel.value = G.lv * Math.max(.25, Math.min(1, Math.sqrt(400 / Math.max(1, G.cl.cards.length))));   // 大团队的星点按数量归一，不糊成白团
      const hi = G.stars.geometry.attributes.aHi; let dirty = false;
      for (const s of cardStar.values()) if (s.grp === G) {
        let want = focus && s.card.id === focus ? 1.7 : 1;
        const ar = s.card.arrive;
        if (ar && now < ar + 4600) { const tl = now - (ar + 2050); want = tl < 0 ? .12 : 1 + 1.8 * Math.exp(-tl / 450); }   // 落地前暗、落地瞬间亮一下
        if (Math.abs(hi.array[s.i] - want) > .01) { hi.array[s.i] += (want - hi.array[s.i]) * (ar && now < ar + 4600 ? ease(30) : ease(12)); dirty = true; }
      }
      if (dirty) hi.needsUpdate = true;
    });
    // 管线：只在总览时
    const rl = exp ? 0 : 1;
    routeMat.uniforms.uLevel.value += (rl - routeMat.uniforms.uLevel.value) * ease(5); pipeMat.uniforms.uLevel.value = routeMat.uniforms.uLevel.value;
    for (const m of dyn.userData.routeMeshes || []) m.visible = routeMat.uniforms.uLevel.value > .02;
    // 气流：总览时常亮一层暗的；悬停 / 选中 / 飞到的那团星云（和它的卫星）那股更亮；展开时收起
    const hotCl = (st.hover && cardStar.get(st.hover)?.cl) || (st.sel && cardStar.get(st.sel)?.cl) || (st.focusCluster && groups.find(G => G.cl.id === st.focusCluster)?.cl) || null;
    const hotGal = hotCl ? hotCl.galObj : (focusGid && GAL.find(x => x.id === focusGid));
    const flowGal = new Map(), flowCl = new Map();   // 正在飞的流星经过哪团星云 / 哪颗卫星 → 点亮强度
    for (const m of meteors) { const tau = (now - m.t0) / m.dur; if (tau < 0 || tau > 1.6) continue; const k = Math.sin(Math.PI * Math.min(1, tau)) * .5 + .5;
      const cl = m.s.cl, g = cl.galObj; flowCl.set(cl, Math.max(flowCl.get(cl) || 0, k)); if (g) flowGal.set(g, Math.max(flowGal.get(g) || 0, k)); }
    for (const g of GAL) if (g.stream) {
      const want = exp ? 0 : (hotGal === g ? 1.1 : hotGal ? .35 : .7) + (flowGal.get(g) || 0) * 1.4; g.stream.lv += (want - g.stream.lv) * ease(4);
      updateStream(g.stream, g.grp.position, core.position, -1, g.stream.lv, t, Hpx * .9, GAL_R * .78);
    }
    for (const G of groups) { const o = G.cl.orbit; if (!o || !o.stream) continue;
      const want = exp ? 0 : (hotCl === G.cl ? 1.1 : hotGal === G.cl.galObj ? .55 : .3) + (flowCl.get(G.cl) || 0) * 1.4; o.stream.lv += (want - o.stream.lv) * ease(4);
      o.moon.getWorldPosition(tq3); updateStream(o.stream, tq3, G.cl.galObj.grp.position, 1, o.stream.lv * (G.cl.galObj.grp.visible ? 1 : 0), t, Hpx * .9);
    }
    lineMat.uniforms.uLevel.value = exp ? .75 : .06; linkMat.uniforms.uLevel.value = focus ? 1 : exp ? 0 : (st.focusCluster ? .5 : .1);   // 关联只在悬停 / 选中记忆时亮出来，平时由气流表现；星座连线只做一层很淡的底
    updateLinks(focus, true, exp ? st.highlightCluster : null, exp, centerWorld);
    updateIngestion(now);
    // 刚沉淀的记忆：流星，2.1 秒落到星位（和页面上星座数字的闪光对上），管线余辉再亮 1.4 秒；流星出发时恒星边缘一次小耀斑
    for (const s of cardStar.values()) {
      const a = s.card.arrive; if (!s.grp.g.visible || !a || now < a || now - a > 2400 || s._comet) continue;
      s._comet = true; launchMeteor(s, now, false);
    }
    updateMeteors(now);
    // 跃迁：径向拖影的中心 = 正飞去的那一点；迎面的星线按飞行速度拉长
    warp.enabled = warpAmt > .003; warp.uniforms.uAmt.value = warpAmt * .16;
    if (flight) { tq.copy(flight.q1).project(camera); warp.uniforms.uC.value.set((tq.x + 1) / 2, (tq.y + 1) / 2); }
    wLines.visible = warpAmt > .01;
    if (wLines.visible) {
      wLines.material.opacity = Math.min(1, warpAmt * 1.4); const L = 30 + 700 * warpAmt;
      for (let i = 0; i < WS; i++) { const s2 = wStar[i]; s2.z += dt * 2600 * warpAmt; if (s2.z > -60) s2.z -= 3900; wPos.set([s2.x, s2.y, s2.z, s2.x, s2.y, s2.z - L], i * 6); wCol.set([s2.b * .75, s2.b * .88, s2.b * 1.1, 0, 0, 0], i * 6); }
      wGeo.attributes.position.needsUpdate = true; wGeo.attributes.color.needsUpdate = true;
    }
    librarian.update(t, dt);
    updateTurbine(now, librarian.group.userData.librarianLevel || 0);
    composer.render();
    declutter(exp);
    // 屏幕坐标回填
    const o = { x: 0, y: 0, z: 0 }, w = new V();
    for (const s of cardStar.values()) {
      starWorld(s, w); project(w, o);
      const visible = s.grp.g.visible && s.i < s.grp._visibleCount;
      s.card._p = visible && o.z > -1 && o.z < 1 ? { x: o.x, y: o.y, z: o.z, rr: Math.max(6, 11 * s.grp.scale * pxPerUnit(w) * 2) } : null;
    }
    for (const G of groups) {
      project(G.pos, o); G.cl.screen = G.g.visible && o.z > -1 && o.z < 1 ? { x: o.x, y: o.y, r: G.R * G.scale * pxPerUnit(G.pos) } : null;
      G.cl.moonScreen = null;
      if (G.cl.orbit && G.g.visible) { G.cl.orbit.moon.getWorldPosition(w); project(w,o); if(o.z > -1 && o.z < 1) G.cl.moonScreen={x:o.x,y:o.y,r:Math.max(12,G.cl.orbit.mR*pxPerUnit(w)*G.cl.galObj.grp.scale.x)}; }
      if (exp && G.cl.orbit) G.cl.screen = G.cl.moonScreen;
    }
    for (const g of GAL) { project(g.grp.position, o); g.screen = o.z < 1 && g.grp.visible ? { x: o.x, y: o.y, r: g.R * g.grp.scale.x * pxPerUnit(g.grp.position) } : null; }
  }
  // 标签避让：页面每帧按 g.screen 摆好星系 / 星云名牌（.uv-gal，transform）和星座卡片（.uv-card）；这里读上一帧的盒子，
  // 用独立的 CSS translate 把名牌从卡片和别的名牌上推开（迭代推挤 + 缓动，不抖）；推开后副标题行仍压着就先藏起来（带滞后）
  const CAND = [[0, 0]]; for (const r of [14, 28, 42, 56, 70]) CAND.push([0, r], [0, -r]); for (const x of [60, -60]) for (const y of [0, 20, -20]) CAND.push([x, y]);
  const CANDG = CAND.filter(([x, y]) => Math.hypot(x, y) <= 42);   // 团队名牌：只在锚点附近小范围推开（最大 42px）
  function declutter(exp) {
    const gals = host.querySelectorAll('.uv-gal'), cards = [...host.querySelectorAll('.uv-card')]; if (!gals.length && !cards.length) return;
    if (exp) { for (const el of [...gals, ...cards]) if (el._dx || el._dy) { el.style.translate = ''; el._dx = el._dy = 0; } return; }
    const hr = host.getBoundingClientRect(), box = (el, dx = 0, dy = 0) => { const r = el.getBoundingClientRect(); return { x: r.left - hr.left - dx, y: r.top - hr.top - dy, w: r.width, h: r.height }; };
    const hit = (a, b, m) => a.x < b.x + b.w + m && a.x + a.w + m > b.x && a.y < b.y + b.h + m && a.y + a.h + m > b.y;
    // 卡片的盒子只算看得见的文字（数字 + 名字），不算透明的 156px 底板
    const textBox = (el, dx, dy) => { let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const c of el.children) { if (!c.offsetWidth) continue; const r = c.getBoundingClientRect(); x0 = Math.min(x0, r.left); y0 = Math.min(y0, r.top); x1 = Math.max(x1, r.left + Math.min(r.width, (c.scrollWidth || r.width) + 4)); y1 = Math.max(y1, r.bottom); }
      return { x: x0 - hr.left - dx, y: y0 - hr.top - dy, w: Math.max(0, x1 - x0), h: Math.max(0, y1 - y0) }; };
    const obst = [], placed = [];
    { const hint = document.getElementById('uniHint'); if (hint && hint.offsetWidth) { const b0 = hint.getBoundingClientRect(); obst.push({ x: b0.left - hr.left, y: b0.top - hr.top, w: b0.width, h: b0.height }); } }   // 底部提示条是障碍
    // 先排卡片：按屏幕高度从上往下，每张找一个不压前面卡片的候选位置（页面自己的避让只管竖直方向的整张底板）
    const live = cards.filter(el => el.offsetWidth > 0 && !el.classList.contains('off')).map(el => ({ el, b: textBox(el, el._dx || 0, el._dy || 0) })).sort((p, q) => p.b.y - q.b.y);
    for (const { el, b } of live) {
      let best = null;
      for (const [cx, cy] of CAND) { const a = { x: b.x + cx, y: b.y + cy, w: b.w, h: b.h }, cost = Math.abs(cx) * 1.6 + Math.abs(cy);
        let ov = 0; for (const o of obst) if (hit(a, o, 3)) ov += (Math.min(a.x + a.w, o.x + o.w) - Math.max(a.x, o.x) + 6) * (Math.min(a.y + a.h, o.y + o.h) - Math.max(a.y, o.y) + 6);
        const sc = ov * 50 + cost; if (!best || sc < best.s) best = { s: sc, cx, cy, a }; if (!ov && cost < 1) break; }
      const dx0 = el._dx || 0, dy0 = el._dy || 0; el._dx = dx0 + (best.cx - dx0) * .18; el._dy = dy0 + (best.cy - dy0) * .18;
      el.style.translate = Math.abs(el._dx) + Math.abs(el._dy) < .5 ? '' : Math.round(el._dx) + 'px ' + Math.round(el._dy) + 'px';
      obst.push(best.a);
    }
    for (const el of gals) {
      if (el.style.visibility === 'hidden') continue;
      const dx0 = el._dx || 0, dy0 = el._dy || 0, base = box(el, dx0, dy0), sp = el.querySelector('span'), nm = el.querySelector('b');
      const nameH = nm ? nm.offsetHeight : base.h, full = el._spanOff ? base.h + (sp ? sp.offsetHeight + 3 : 0) : base.h;
      let dx = 0, dy = 0;
      // 候选位置：原位、上下若干档、左右两档；取第一个不压任何东西的（代价最小），都压就取压得最少的
      const solve = h => { let best = null;
        for (const [cx, cy] of CANDG) { const a = { x: base.x + cx, y: base.y + cy, w: base.w, h }, cost = Math.abs(cx) * 1.6 + Math.abs(cy);
          let ov = 0; for (const b of obst.concat(placed)) if (hit(a, b, 4)) ov += (Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) + 8) * (Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) + 8);
          const score = ov * 50 + cost; if (!best || score < best.s) best = { s: score, cx, cy, ov }; if (!ov && cost < 1) break; }
        dx = best.cx; dy = best.cy; return { x: base.x + dx, y: base.y + dy, w: base.w, h }; };
      let a = solve(full);
      const blocked = obst.concat(placed).some(b => hit(a, b, el._spanOff ? 10 : 2)) || Math.hypot(dx, dy) > 42;
      if (sp) { if (blocked && !el._spanOff) { el._spanOff = true; sp.style.display = 'none'; } else if (!blocked && el._spanOff && Math.hypot(dx, dy) < 35) { el._spanOff = false; sp.style.display = ''; } }
      if (el._spanOff) a = solve(nameH);
      el._dx = dx0 + (dx - dx0) * .18; el._dy = dy0 + (dy - dy0) * .18;
      el.style.translate = Math.round(el._dx) + 'px ' + Math.round(el._dy) + 'px';
      placed.push(a);
    }
  }
  // 初始机位：水平方向（按屏幕宽高比）和竖直方向都能装下 RFIT × 1.08
  function fitHome() {
    const aspect = Wpx / Hpx > 0 ? Wpx / Hpx : 1.78, k = Math.max(1 / (.2867 * aspect), 1.9);
    HOME.pos.copy(HOME0).normalize().multiplyScalar(RFIT * 1.08 * k);
  }
  function resize(w, h, dpr) {
    Wpx = w; Hpx = h; const pr = Math.min(dpr || 1, 1.75);
    renderer.setPixelRatio(pr); renderer.setSize(w, h, false); composer.setPixelRatio(pr); composer.setSize(w, h);
    fxaa.material.uniforms.resolution.value.set(1 / (w * pr), 1 / (h * pr));
    camera.aspect = w / h; camera.updateProjectionMatrix(); refCam.aspect = w / h; refCam.updateProjectionMatrix(); placeRef(); fitHome();
  }
  // 页面已经给每张卡设好 arrive（错峰的未来时间），这里清掉「已经飞过」的标记，并让所有线路在这段时间里全线传输
  function replay(ms) { for (const s2 of cardStar.values()) s2._comet = false; boostUntil = performance.now() + ms; }
  function resetView() { saved = null; focusGid = null; startFlight(HOME.pos, HOME.tgt, 1800, .7); }
  function dispose() { clearIngestion(); librarian.dispose(); controls.dispose(); renderer.dispose(); glc.remove(); }
  return { setData, notifyIngest, render, resize, resetView, replay, dispose, focusGal, canvas: glc, controls, get focused() { return focusGid; } };
}
