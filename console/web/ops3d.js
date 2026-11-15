// 作战地图 · 三维 harness 可视化（three.js）
//
// 一个冷色系（青绿 → 青 → 蓝 → 蓝紫），层次靠明度和远近拉开，特效克制；原来的版式 + 神经星云质感 + 行星 / 卫星环绕：
//   背景：sky3d.js 的暗星空（着色器星云 + 均匀淡星，怎么转都是星空）
//   核心：记忆网关——一团最密最亮的白青色神经星云（致密的胞体团 + 往外放射的树突 + 内光 + 两道细环 + 点云网环），慢慢转；
//     有记忆沉淀进来 / 被点中时从中心往外推出一圈放电波，沿途的神经元依次闪亮
//   行星：每个 agent 一颗 HUD 玻璃行星（同一套刻度 / 虚线 / 弧段图层各自转）裹在自己颜色的发光神经星云里
//   对话节点：每段对话是一个细胞样的发光节点（会动的细胞膜 + 细胞核 + 绕着转的细胞器 + 膜外的短突起），
//     按状态排在同一个轨道面上（在跑 / 活跃内圈、空闲中圈、结束外圈），整团跟着行星慢慢转；
//     连线有逻辑：行星 → 最里一圈每个节点一根支脉；外圈节点接到里面一圈离它最近的节点；同一圈相邻节点之间一段弧——
//     每根线里都有一串光点在流（跑马灯），在跑的流得快又亮、结束的慢而暗；节点旁的小光点是它产出的文件 / 记忆
//   管线：行星 → 太阳的主干、行星 → 卫星的支线、相邻行星之间的星联细线；平时只偶尔走一道暗光，
//     后端真的有事件时（提问 / 回复 / 工具 / 存记忆）才有流星沿管线飞，管线被它点亮后慢慢衰减
//   外圈：分段派单环——每个 agent 一个扇区，每格一段对话，亮几条 = 工具调用量，在跑 / 活跃的顶上一条亮成 agent 色；
//     每来一个真实事件，卫星朝它的格子打出一道光束，格子闪亮并沿环推出一圈能量波；在跑的格子呼吸，一道很淡的扫描光绕环转
//   代码飞轮：环外一圈文字带，滚动显示各 agent 最近真实执行的命令 / 改的文件（来自本机会话记录，密钥已打码），有事件时转快
//   交互：悬停 / 选中的行星放大、星云和光晕变亮、图层转快、它在外圈的扇区跟着亮；点太阳 / 行星镜头飞过去放大（点空白 / Esc 飞回）；
//     选中的卫星套上瞄准环并周期性发出一圈波纹
//   涡轮：核心外面一套分层的涡轮（定子刻度环 / 转子叶片 / 缓冲泡环 / 星联网），每个 agent 自己也有一圈转子；
//     转速跟真实事件走：提问 / 工具 / 协作一来，那台「发动机」就转快，过几秒慢下来；全局事件推核心的转子
//   爆炸视图：点 agent（或核心）= 镜头飞过去并把它沿自转轴拆开：神经星云 / 转子 / 核心 / 每一圈对话节点 / 产出各占一层，
//     层间留出空隙、连线跟着拉伸，旁边标注每层是什么；再点一次合并（很快），Esc / 点空白飞回。悬停的节点 / agent 会亮起来
// 镜头：拖动 360° 环绕（倾角限幅不翻转）、右键平移、滚轮缩放、闲置自转；飞行按时间 smootherstep 缓动；画面居中在左右两栏之间。
// 点选 / 悬停 / 对话窗口由看板里的 OpsMap 做：这里每帧把节点投到屏幕上，回填 o._q（卫星会动，o.x / o.y / o.z 也每帧更新；环上的格子回填 o._rq）。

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

const TAU = Math.PI * 2;
const V = THREE.Vector3;
const hashf = (s, k = 0) => { let h = 2166136261 ^ k; s = String(s); for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } h ^= h >>> 15; h = Math.imul(h, 2246822507); h ^= h >>> 13; return (h >>> 0) / 4294967296; };
const gauss = r => { let s = 0; for (let i = 0; i < 4; i++) s += r(); return (s - 2) / 1.15; };
function rng(seed) { let x = (seed * 4294967296) >>> 0 || 1; return () => { x ^= x << 13; x >>>= 0; x ^= x >> 17; x ^= x << 5; x >>>= 0; return x / 4294967296; }; }
const polar = (a, r, y = 0) => new V(Math.cos(a) * r, y, Math.sin(a) * r);
const WHITE = new THREE.Color(1, 1, 1), ICE = new THREE.Color(.82, .94, 1.05);
const CODE = { 'claude-code': 'CC', codex: 'CX', workbuddy: 'WB', codebuddy: 'CB', antigravity: 'GE', openclaw: 'OP', kimi: 'KI', hermes: 'HE', dsh: 'DS', 'gemini-cli': 'GC', 'claude-desktop': 'CD' };
// 外圈派单环（世界单位）：行星系统在 ~600 以内
const RING = { inner: 640, bar0: 652, barStep: 8, bars: 6, bracket: 712, outer: 724, slots: 96 };
const SUN_R = 64;

/* ---------------- 着色器 ---------------- */
// 高亮表：R = 聚焦时压暗（1 = 正常），G = 悬停 / 选中时提亮（0 → 1）
// B = 爆炸视图的展开量（0 合拢 → 1 拆开），顶点按自己的层号 aLay 沿局部 y 抬高 aLay × uExH × 展开量
const HI = `uniform sampler2D uHi; uniform float uHiN, uExH;
  float hiOf(float k){ if (k < 0.0) return 1.0; vec2 h = texture2D(uHi, vec2((k + 0.5) / uHiN, 0.5)).rg; return h.x * (1.0 + h.y * 1.6); }
  float exOf(float k){ if (k < 0.0) return 0.0; return texture2D(uHi, vec2((k + 0.5) / uHiN, 0.5)).b; }`;
const EXH = 84;
// 神经元：高斯圆点；按所属 agent 的活跃度零星放电（变亮、偏白、略放大）
function neuronMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, uHi: { value: null }, uHiN: { value: 1 }, uExH: { value: EXH }, uFire: { value: 1 }, uWave: { value: new THREE.Vector2(-99, 0) }, uGain: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aAct; attribute float aKey; attribute float aLay;
      uniform float uScale, uTime, uFire, uGain; uniform vec2 uWave; ${HI} varying vec3 vC;
      void main(){ vec3 P = position; P.y += aLay * uExH * exOf(aKey); vec4 mv = modelViewMatrix * vec4(P, 1.0);
        float cyc = uTime * 0.6 + aPhase * 17.0, k = floor(cyc), f = fract(cyc);
        float r = fract(sin(k * 12.9898 + aPhase * 78.233) * 43758.5453);
        float spike = r < aAct * uFire ? pow(1.0 - f, 5.0) : 0.0;
        float age = uTime - uWave.x;                      // 放电波：从核心往外推的一圈（世界坐标的半径）
        if (age > 0.0 && age < 2.6) { float dd = length((modelMatrix * vec4(P, 1.0)).xyz); spike = max(spike, exp(-pow((dd - age * 175.0) / 16.0, 2.0)) * uWave.y * (1.0 - age / 2.6)); }
        float tw = 0.86 + 0.14 * sin(uTime * 1.3 + aPhase * 40.0);
        vC = mix(aColor * tw, vec3(0.95, 0.99, 1.0) * 1.3, spike * 0.75) * (1.0 + spike * 1.6) * hiOf(aKey) * uGain;
        gl_PointSize = aSize * (1.0 + spike * 0.9) * uScale / max(1.0, -mv.z); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
      gl_FragColor = vec4(vC * (exp(-r2 * 8.0) * 1.6 + exp(-r2 * 2.2) * 0.26), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 神经元之间的近邻细线
function lineMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uHi: { value: null }, uHiN: { value: 1 }, uExH: { value: EXH }, uGain: { value: 1 } },
    vertexShader: `attribute vec3 aColor; attribute float aKey; attribute float aLay; uniform float uGain; ${HI} varying vec3 vC;
      void main(){ vC = aColor * hiOf(aKey) * uGain; vec3 P = position; P.y += aLay * uExH * exOf(aKey); gl_Position = projectionMatrix * modelViewMatrix * vec4(P, 1.0); }`,
    fragmentShader: `varying vec3 vC; void main(){ gl_FragColor = vec4(vC, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 对话节点：一个细胞——会动的细胞膜（干活时一点亮光沿膜绕圈）+ 细胞质纹理 + 漂移的细胞核 + 绕着转的细胞器 + 膜外几根短突起；
// 在跑 / 活跃的节点里还有一道旋转的内光。一个点画出来，整圈节点一次绘制
function satMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, uHi: { value: null }, uHiN: { value: 1 }, uExH: { value: EXH }, uGain: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aKey; attribute float aLive; attribute float aLay; uniform float uScale, uTime, uGain; ${HI}
      varying vec3 vC; varying float vLive; varying float vPh;
      void main(){ vec3 P = position; P.y += aLay * uExH * exOf(aKey); vec4 mv = modelViewMatrix * vec4(P, 1.0); float hi = hiOf(aKey);
        vC = aColor * hi * uGain; vLive = aLive; vPh = aPhase;
        gl_PointSize = aSize * (0.9 + 0.12 * min(hi, 2.4)) * uScale / max(1.0, -mv.z); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `uniform float uTime; varying vec3 vC; varying float vLive; varying float vPh;
      void main(){ vec2 d = (gl_PointCoord - 0.5) * 2.0; float r = length(d); if (r > 1.0) discard;
        float a = atan(d.y, d.x), work = step(1.5, vLive), run = step(2.5, vLive), alive = step(0.5, vLive), T = uTime * (0.35 + 0.65 * alive), P = vPh * 6.2832;
        float rm = 0.6 + 0.035 * sin(a * 5.0 + T * 1.3 + P) + 0.022 * sin(a * 9.0 - T * 2.1 + P * 0.5);
        float march = work * pow(0.5 + 0.5 * cos(a - uTime * (run > 0.5 ? 3.4 : 1.7) - P), 12.0);
        float mem = exp(-pow((r - rm) / 0.05, 2.0)) * (0.7 + 0.35 * alive) * (1.0 + march * 2.4);
        float inside = smoothstep(rm + 0.02, rm - 0.1, r);
        float cyto = inside * (0.14 + 0.07 * sin(a * 3.0 + r * 13.0 - T * 1.7 + P * 1.4));
        vec2 nc = 0.1 * vec2(cos(T * 0.5 + P), sin(T * 0.4 + P * 0.7)); float nr = length(d - nc);
        float nuc = exp(-nr * nr * 30.0) * (1.2 + run * 0.8 * (0.5 + 0.5 * sin(uTime * 5.0 + P))) + exp(-nr * nr * 170.0) * 0.8;
        float org = 0.0;
        for (int i = 0; i < 4; i++) { float fi = float(i), oa = P + fi * 1.7 + T * (0.35 + fi * 0.12); vec2 q = d - vec2(cos(oa), sin(oa)) * (0.25 + 0.065 * fi); org += exp(-dot(q, q) * 360.0); }
        float swirl = work * inside * pow(0.5 + 0.5 * sin(a * 2.0 - r * 11.0 + uTime * (run > 0.5 ? 5.0 : 2.6)), 6.0) * 0.6;
        float spk = pow(0.5 + 0.5 * cos(a * 6.0 + P * 2.0 + sin(T * 0.6) * 0.3), 22.0) * smoothstep(rm, rm + 0.03, r) * exp(-(r - rm) * 9.0) * 0.75;
        float halo = exp(-r * r * 3.0) * 0.13;
        gl_FragColor = vec4(vC * (nuc + cyto + org * inside * 0.55 + swirl + mem + spk + halo), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 圆形高斯光点（产出、流星尾巴、管线接头）
function pointsMaterial(hi = false) {
  return new THREE.ShaderMaterial({
    uniforms: { uScale: { value: 1 }, uTime: { value: 0 }, ...(hi ? { uHi: { value: null }, uHiN: { value: 1 }, uExH: { value: EXH } } : {}) },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; uniform float uScale, uTime; varying vec3 vC;
      ${hi ? 'attribute float aKey; attribute float aLay; ' + HI : ''}
      void main(){ vec3 P = position; ${hi ? 'P.y += aLay * uExH * exOf(aKey);' : ''} vec4 mv = modelViewMatrix * vec4(P, 1.0);
        vC = aColor * (0.85 + 0.15 * sin(uTime * 1.6 + aPhase * 6.283));
        gl_PointSize = aSize * uScale / max(1.0, -mv.z); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
      gl_FragColor = vec4(vC * (exp(-r2 * 14.0) * 1.8 + exp(-r2 * 3.0) * 0.3), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 呼吸星点：每颗有自己的节律，亮的时候亮、暗下去几乎看不见（uFixed=1 时按像素大小画，远处星空用）
function twinkleMaterial(fixed = false) {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uScale: { value: 1 }, uPx: { value: 1 } },
    vertexShader: `attribute float aSize; attribute vec3 aColor; attribute float aPhase; attribute float aRate; uniform float uTime, uScale, uPx; varying vec3 vC;
      void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0);
        float b = 0.5 + 0.5 * sin(uTime * aRate + aPhase * 6.283);
        vC = aColor * (0.12 + 0.88 * b * b * b);
        gl_PointSize = ${fixed ? 'aSize * uPx' : 'aSize * uScale / max(1.0, -mv.z)'} * (0.75 + 0.35 * b);
        gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vC; void main(){ vec2 d = gl_PointCoord - 0.5; float r2 = dot(d, d) * 4.0; if (r2 > 1.0) discard;
      gl_FragColor = vec4(vC * (exp(-r2 * 12.0) * 1.6 + exp(-r2 * 3.0) * 0.25), 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 静止的环线，上面有光沿着走（环本身不转）：aA = 这个顶点的角度
function ringFlowMaterial(col, base, waves) {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uCol: { value: new THREE.Color(col) }, uBase: { value: base } },
    vertexShader: `attribute float aA; varying float vA; void main(){ vA = aA; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uTime, uBase; uniform vec3 uCol; varying float vA;
      float w(float c, float k){ float d = mod(vA - c + 3.14159, 6.28318) - 3.14159; return exp(-d * d / k); }
      void main(){ float g = uBase ${waves.map(([a, sp, ph, k]) => `+ ${a.toFixed(3)} * w(uTime * ${sp.toFixed(3)} + ${ph.toFixed(3)}, ${k.toFixed(3)})`).join(' ')};
        gl_FragColor = vec4(uCol * g, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 管线上的环境流光：每条线按自己的周期间歇传输（aDuty = 传输时间占比），很暗；真的有事件时由 trail 点亮
function flowMaterial(base, speed, period, gain = 1.4) {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uBase: { value: base }, uSpeed: { value: speed }, uPeriod: { value: period }, uBoost: { value: 0 }, uGain: { value: gain }, uHi: { value: null }, uHiN: { value: 1 } },
    vertexShader: `attribute float aU; attribute float aLen; attribute float aSeed; attribute vec3 aColor; attribute float aDuty; attribute float aKey; ${HI}
      varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vDuty; varying float vHi;
      void main(){ vU = aU; vLen = aLen; vSeed = aSeed; vC = aColor; vDuty = aDuty; vHi = hiOf(aKey);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform float uTime, uBase, uSpeed, uPeriod, uBoost, uGain;
      varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vDuty; varying float vHi;
      void main(){
        float cyc = fract(uTime / (uPeriod * (0.8 + vSeed * 0.5)) + vSeed * 7.13);
        float env = max(cyc < vDuty ? sin(3.14159 * cyc / vDuty) : 0.0, uBoost);
        const float S = 170.0; float d = mod(uTime * uSpeed - vU * vLen + vSeed * S, S);
        float s = exp(-d / 11.0) + 0.3 * exp(-d / 40.0);
        gl_FragColor = vec4(vC * (uBase + s * uGain * env) * vHi, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 节点连线：一串光点沿线一直往外流（跑马灯），aDuty 是这根线的活跃度：越活跃流得越快、越亮
function streamMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uBoost: { value: 0 }, uHi: { value: null }, uHiN: { value: 1 }, uExH: { value: EXH } },
    vertexShader: `attribute float aU; attribute float aLen; attribute float aSeed; attribute vec3 aColor; attribute float aDuty; attribute float aKey; attribute float aLay; attribute float aLay1; ${HI}
      varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vI; varying float vHi;
      void main(){ vU = aU; vLen = aLen; vSeed = aSeed; vC = aColor; vI = aDuty; vHi = hiOf(aKey);
        vec3 P = position; P.y += mix(aLay, aLay1, aU) * uExH * exOf(aKey); gl_Position = projectionMatrix * modelViewMatrix * vec4(P, 1.0); }`,
    fragmentShader: `uniform float uTime, uBoost; varying float vU; varying float vLen; varying float vSeed; varying vec3 vC; varying float vI; varying float vHi;
      void main(){
        const float GAP = 32.0; float d = mod(uTime * (22.0 + vI * 78.0) - vU * vLen + vSeed * GAP, GAP);
        float s = exp(-d / (3.5 + vI * 5.0)) * (0.5 + vI * 1.2) + exp(-d / 13.0) * 0.16 * vI;
        float edge = smoothstep(0.0, 0.06, vU) * smoothstep(1.0, 0.94, vU);
        gl_FragColor = vec4(vC * (0.09 + 0.2 * vI + s * edge * (1.0 + uBoost)) * vHi, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 事件点亮管线：头部最亮，身后沿管线指数衰减；流星过去后整条再慢慢熄灭
function trailMaterial(col) {
  return new THREE.ShaderMaterial({
    uniforms: { uHead: { value: 0 }, uFade: { value: 1 }, uLen: { value: 100 }, uRev: { value: 0 }, uC: { value: col }, uL0: { value: 0 }, uL1: { value: 0 }, uEx: { value: 0 } },
    vertexShader: `attribute float aU; uniform float uL0, uL1, uEx; varying float vU; void main(){ vU = aU; vec3 P = position; P.y += mix(uL0, uL1, aU) * uEx; gl_Position = projectionMatrix * modelViewMatrix * vec4(P, 1.0); }`,
    fragmentShader: `uniform float uHead, uFade, uLen, uRev; uniform vec3 uC; varying float vU;
      void main(){ float u = uRev > 0.5 ? 1.0 - vU : vU, d = (uHead - u) * uLen;
        float a = d < 0.0 ? 0.0 : exp(-d / 70.0) * 1.4 + exp(-d / 280.0) * 0.3;
        gl_FragColor = vec4(uC * a * uFade, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false,
  });
}
// 外圈格子：底色是数据（亮几条 / 在跑的顶格）；叠加最多 8 道能量波（从被击中的格子沿环往两边推开）、在跑格子的呼吸、一道慢慢绕环的扫描光
function ringBarMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uRip: { value: Array.from({ length: 8 }, () => new THREE.Vector4(0, -99, 0, 0)) }, uHi: { value: null }, uHiN: { value: 1 } },
    vertexShader: `attribute vec3 aColor; attribute float aAng; attribute float aLive; attribute float aKey; uniform float uTime; uniform vec4 uRip[8]; ${HI} varying vec3 vC;
      float wrapd(float x){ return abs(mod(x + 3.14159265, 6.2831853) - 3.14159265); }
      void main(){
        float add = 0.0;
        for (int i = 0; i < 8; i++) { vec4 r = uRip[i]; float age = uTime - r.y; if (age < 0.0 || age > 2.6) continue;
          float da = wrapd(aAng - r.x), front = age * 1.15;
          add += (exp(-pow((da - front) * 11.0, 2.0)) * (1.0 - age / 2.6) + exp(-da * 16.0) * exp(-age * 2.4) * 1.8) * r.z; }
        float sweep = exp(-pow(wrapd(aAng - uTime * 0.21) * 6.0, 2.0)) * 0.5;
        float pulse = aLive > 0.5 ? 0.75 + 0.35 * sin(uTime * 4.0 + aAng * 9.0) : 1.0;
        vC = aColor * pulse * (1.0 + sweep) * hiOf(aKey) + vec3(0.55, 0.82, 1.0) * (add * 0.95 + sweep * 0.025);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `varying vec3 vC; void main(){ gl_FragColor = vec4(vC, 1.0); }`,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, side: THREE.DoubleSide,
  });
}
// 平面圆环带，UV 按角度展开（u = 角度 / 2π，v = 内 → 外），给代码飞轮贴文字
function bandGeometry(r0, r1, n = 512) {
  const P = [], U = [], I = [];
  for (let i = 0; i <= n; i++) { const a = i / n * TAU, c = Math.cos(a), s = Math.sin(a); P.push(c * r0, 0, s * r0, c * r1, 0, s * r1); U.push(i / n, 0, i / n, 1); }
  for (let i = 0; i < n; i++) { const k = i * 2; I.push(k, k + 2, k + 1, k + 1, k + 2, k + 3); }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(P, 3)); g.setAttribute('uv', new THREE.Float32BufferAttribute(U, 2)); g.setIndex(I); return g;
}
function glowTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 128; const x = c.getContext('2d');
  const g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
  g.addColorStop(0, 'rgba(255,255,255,1)'); g.addColorStop(.16, 'rgba(255,255,255,.45)'); g.addColorStop(.45, 'rgba(255,255,255,.09)'); g.addColorStop(1, 'rgba(255,255,255,0)');
  x.fillStyle = g; x.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}
/* ---------------- HUD 行星贴图（按看板里二维全息球的画法拆成几层，各自转） ---------------- */
const HR = 80;                                         // 256 画布上球的半径
function canvasTex(draw) {
  const c = document.createElement('canvas'); c.width = c.height = 256; const x = c.getContext('2d'); draw(x, 128, 128, HR);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t;
}
const rgbOf = h => { const n = parseInt(h.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; };
function hudBase(col, code) {                          // 玻璃球体 + 清晰的外缘 + 内环 + 亮核 + 左上高光 + 底部反光 + 代号
  const [r, g, b] = rgbOf(col), A = a => `rgba(${r},${g},${b},${a})`;
  return canvasTex((c, x, y, R) => {
    const sg = c.createRadialGradient(x - R * .22, y - R * .26, R * .04, x, y, R);
    sg.addColorStop(0, A(.2)); sg.addColorStop(.55, A(.05)); sg.addColorStop(.88, A(.12)); sg.addColorStop(1, A(.4));
    c.fillStyle = sg; c.beginPath(); c.arc(x, y, R, 0, TAU); c.fill();
    c.lineWidth = 3; c.strokeStyle = A(.95); c.beginPath(); c.arc(x, y, R, 0, TAU); c.stroke();
    c.lineWidth = 1.2; c.strokeStyle = 'rgba(235,246,255,.7)'; c.beginPath(); c.arc(x, y, R - 2.5, Math.PI * 1.05, Math.PI * 1.6); c.stroke();
    c.lineWidth = 3.4; c.strokeStyle = A(1); c.beginPath(); c.arc(x, y, R * .36, 0, TAU); c.stroke();
    const cg = c.createRadialGradient(x, y, 0, x, y, R * .34); cg.addColorStop(0, 'rgba(255,255,255,.95)'); cg.addColorStop(.3, A(.65)); cg.addColorStop(1, A(.05));
    c.fillStyle = cg; c.beginPath(); c.arc(x, y, R * .34, 0, TAU); c.fill();
    const hl = c.createRadialGradient(x - R * .42, y - R * .5, 0, x - R * .42, y - R * .5, R * .3); hl.addColorStop(0, 'rgba(255,255,255,.75)'); hl.addColorStop(1, 'rgba(255,255,255,0)');
    c.fillStyle = hl; c.beginPath(); c.ellipse(x - R * .42, y - R * .5, R * .3, R * .18, -.6, 0, TAU); c.fill();
    const rf = c.createRadialGradient(x + R * .2, y + R * .62, 0, x + R * .2, y + R * .62, R * .3); rf.addColorStop(0, A(.5)); rf.addColorStop(1, A(0));
    c.fillStyle = rf; c.beginPath(); c.ellipse(x + R * .2, y + R * .62, R * .3, R * .12, .35, 0, TAU); c.fill();
    if (code) { c.textAlign = 'center'; c.textBaseline = 'middle'; c.font = `600 ${Math.round(R * .3)}px Bahnschrift, "DIN Alternate", sans-serif`; c.shadowColor = A(1); c.shadowBlur = 12; c.fillStyle = '#fff'; c.fillText(code, x, y + 1); }
  });
}
// 涡轮图层（512 画布，半径 240）：定子 / 转子叶片 / 缓冲泡环 / 细环，白色线条，材质再染色
function canvasTex512(draw) {
  const c = document.createElement('canvas'); c.width = c.height = 512; const x = c.getContext('2d'); draw(x, 256, 256, 240);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8; return t;
}
const TURB = {
  stator: () => canvasTex512((c, x, y, R) => {
    c.strokeStyle = 'rgba(255,255,255,.75)'; c.lineWidth = 2; c.beginPath(); c.arc(x, y, R * .97, 0, TAU); c.stroke();
    c.lineWidth = 1.4; c.beginPath(); for (let i = 0; i < 120; i++) { const a = i / 120 * TAU, l = i % 10 ? R * .025 : R * .06; c.moveTo(x + Math.cos(a) * R * .95, y + Math.sin(a) * R * .95); c.lineTo(x + Math.cos(a) * (R * .95 - l), y + Math.sin(a) * (R * .95 - l)); } c.stroke();
    c.strokeStyle = 'rgba(255,255,255,.95)'; c.lineWidth = 6; for (let k = 0; k < 8; k++) { const a0 = k * TAU / 8 + .12; c.beginPath(); c.arc(x, y, R * .88, a0, a0 + .38); c.stroke(); }
    c.strokeStyle = 'rgba(255,255,255,.45)'; c.lineWidth = 1.6; c.setLineDash([R * .03, R * .02]); c.beginPath(); c.arc(x, y, R * .82, 0, TAU); c.stroke(); c.setLineDash([]); }),
  rotor: () => canvasTex512((c, x, y, R) => {
    c.strokeStyle = 'rgba(255,255,255,.9)'; c.lineWidth = 2.4;
    for (let i = 0; i < 44; i++) { const a = i / 44 * TAU; c.beginPath(); for (let k = 0; k <= 10; k++) { const s2 = k / 10, r = R * (.6 + .34 * s2), aa = a + s2 * s2 * .34; const px = x + Math.cos(aa) * r, py = y + Math.sin(aa) * r; k ? c.lineTo(px, py) : c.moveTo(px, py); } c.stroke(); }
    c.lineWidth = 3; c.beginPath(); c.arc(x, y, R * .58, 0, TAU); c.stroke(); c.lineWidth = 1.6; c.beginPath(); c.arc(x, y, R * .95, 0, TAU); c.stroke();
    c.fillStyle = 'rgba(255,255,255,.9)'; for (let i = 0; i < 4; i++) { const a = i * TAU / 4; c.beginPath(); c.arc(x + Math.cos(a) * R * .58, y + Math.sin(a) * R * .58, 5, 0, TAU); c.fill(); } }),
  bubbles: () => canvasTex512((c, x, y, R) => {
    c.strokeStyle = 'rgba(255,255,255,.4)'; c.lineWidth = 1.4; c.beginPath(); c.arc(x, y, R * .82, 0, TAU); c.stroke();
    for (let i = 0; i < 14; i++) { const a = i / 14 * TAU, cx = x + Math.cos(a) * R * .82, cy = y + Math.sin(a) * R * .82, rr = R * (i % 2 ? .06 : .085);
      c.strokeStyle = 'rgba(255,255,255,.95)'; c.lineWidth = 2.6; c.beginPath(); c.arc(cx, cy, rr, 0, TAU); c.stroke();
      c.lineWidth = 1.2; c.beginPath(); c.arc(cx, cy, rr * .6, 0, TAU); c.stroke(); c.fillStyle = 'rgba(255,255,255,.95)'; c.beginPath(); c.arc(cx, cy, 2.6, 0, TAU); c.fill(); } }),
  fine: () => canvasTex512((c, x, y, R) => {
    for (const [r, w, a] of [[.95, 2, .8], [.86, 1, .5], [.74, 3, .9], [.62, 1, .45], [.5, 1.6, .7]]) { c.strokeStyle = `rgba(255,255,255,${a})`; c.lineWidth = w; c.beginPath(); c.arc(x, y, R * r, 0, TAU); c.stroke(); }
    c.fillStyle = 'rgba(255,255,255,.9)'; for (let i = 0; i < 8; i++) { const a = i / 8 * TAU; c.beginPath(); c.arc(x + Math.cos(a) * R * .74, y + Math.sin(a) * R * .74, 4, 0, TAU); c.fill(); } }),
};
const HUD = {
  ticks: () => canvasTex((c, x, y, R) => { c.strokeStyle = 'rgba(255,255,255,.85)'; c.lineWidth = 2.4; c.beginPath();
    for (let i = 0; i < 72; i++) { const a = i / 72 * TAU, l = i % 6 ? R * .05 : R * .11; c.moveTo(x + Math.cos(a) * R * .87, y + Math.sin(a) * R * .87); c.lineTo(x + Math.cos(a) * (R * .87 - l), y + Math.sin(a) * (R * .87 - l)); }
    c.stroke(); }),
  dash: () => canvasTex((c, x, y, R) => { c.strokeStyle = 'rgba(255,255,255,.7)'; c.lineWidth = 2.4; c.setLineDash([R * .07, R * .05]); c.beginPath(); c.arc(x, y, R * .68, 0, TAU); c.stroke(); c.setLineDash([]);
    c.strokeStyle = 'rgba(255,255,255,.4)'; c.lineWidth = 2; c.beginPath(); for (let i = 0; i < 16; i++) { const a = i / 16 * TAU; c.moveTo(x + Math.cos(a) * R * .4, y + Math.sin(a) * R * .4); c.lineTo(x + Math.cos(a) * R * .6, y + Math.sin(a) * R * .6); } c.stroke(); }),
  arcs: () => canvasTex((c, x, y, R) => { c.strokeStyle = 'rgba(255,255,255,.95)'; c.lineWidth = 5; c.lineCap = 'butt';
    for (let k = 0; k < 3; k++) { const a0 = k * TAU / 3; c.beginPath(); c.arc(x, y, R * 1.12, a0, a0 + .62); c.stroke(); }
    c.strokeStyle = 'rgba(255,255,255,.42)'; c.lineWidth = 2; c.beginPath(); c.arc(x, y, R * 1.24, .3, .3 + 4.1); c.stroke();
    c.fillStyle = 'rgba(255,255,255,.9)'; for (const a of [.3, .3 + 4.1]) { c.beginPath(); c.arc(x + Math.cos(a) * R * 1.24, y + Math.sin(a) * R * 1.24, 3, 0, TAU); c.fill(); } }),
  reticle: () => canvasTex((c, x, y, R) => { c.strokeStyle = 'rgba(255,255,255,.55)'; c.lineWidth = 2.4; c.beginPath(); c.arc(x, y, R * .9, 0, TAU); c.stroke();
    c.strokeStyle = 'rgba(255,255,255,.95)'; c.lineWidth = 4.5; for (let i = 0; i < 3; i++) { c.beginPath(); c.arc(x, y, R * 1.08, i * TAU / 3, i * TAU / 3 + .6); c.stroke(); }
    c.lineWidth = 2.4; for (let i = 0; i < 4; i++) { const a = i * TAU / 4 + .785; c.beginPath(); c.moveTo(x + Math.cos(a) * R * 1.2, y + Math.sin(a) * R * 1.2); c.lineTo(x + Math.cos(a) * R * 1.36, y + Math.sin(a) * R * 1.36); c.stroke(); } }),
  ping: () => canvasTex((c, x, y, R) => { c.strokeStyle = 'rgba(255,255,255,.9)'; c.lineWidth = 3; c.beginPath(); c.arc(x, y, R * 1.2, 0, TAU); c.stroke(); }),
  // 四角星光：零星几颗在行星边缘一闪
  glint: () => canvasTex((c, x, y) => { const g = c.createRadialGradient(x, y, 0, x, y, 30); g.addColorStop(0, 'rgba(255,255,255,1)'); g.addColorStop(1, 'rgba(255,255,255,0)'); c.fillStyle = g; c.fillRect(x - 30, y - 30, 60, 60);
    c.fillStyle = 'rgba(255,255,255,.9)'; c.beginPath(); c.moveTo(x - 110, y); c.lineTo(x, y - 2.2); c.lineTo(x + 110, y); c.lineTo(x, y + 2.2); c.closePath(); c.fill();
    c.beginPath(); c.moveTo(x, y - 110); c.lineTo(x - 2.2, y); c.lineTo(x, y + 110); c.lineTo(x + 2.2, y); c.closePath(); c.fill(); }),
};
function tag(g, attrs) {
  const n = g.attributes.position.count;
  if (g.attributes.uv) { const uv = g.attributes.uv, a = new Float32Array(n); for (let i = 0; i < n; i++) a[i] = uv.getX(i); g.setAttribute('aU', new THREE.BufferAttribute(a, 1)); }
  for (const [k, v] of Object.entries(attrs)) {
    const sz = Array.isArray(v) ? v.length : 1, arr = new Float32Array(n * sz);
    for (let i = 0; i < n; i++) for (let j = 0; j < sz; j++) arr[i * sz + j] = Array.isArray(v) ? v[j] : v;
    g.setAttribute(k, new THREE.BufferAttribute(arr, sz));
  }
  return g;
}
function attrs(g, map) { for (const [k, [arr, sz]] of Object.entries(map)) g.setAttribute(k, new THREE.Float32BufferAttribute(arr, sz)); return g; }
// 一根弯弯曲曲的纤维：A → B，三阶正弦扰动（盘面内摆幅大、上下摆幅小），按 step 取样
function filament(r, A, B, step = 5, wig = .17) {
  const L = A.distanceTo(B), dir = B.clone().sub(A).normalize();
  const up = Math.abs(dir.y) < .9 ? new V(0, 1, 0) : new V(1, 0, 0);
  const p1 = new V().crossVectors(dir, up).normalize(), p2 = new V().crossVectors(dir, p1).normalize();
  const c = [1, 2, 3].map(k => [(r() * 2 - 1) * L * wig / k, (r() * 2 - 1) * L * wig * .45 / k]);
  const n = Math.max(2, Math.ceil(L / step)), out = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n, p = A.clone().lerp(B, u);
    c.forEach(([a, b], k) => { const s = Math.sin((k + 1) * Math.PI * u); p.addScaledVector(p1, a * s).addScaledVector(p2, b * s); });
    out.push(p);
  }
  return out;
}
const curveOf = pts => new THREE.CatmullRomCurve3(pts.filter((_, i) => i % 3 === 0 || i === pts.length - 1));
// 一组神经元（某个坐标系里）：攒点，最后连近邻细线、一起建 Points
function neuronSet() {
  const S = { P: [], C: [], Z: [], PH: [], A: [], K: [], L: [] };
  S.add = (p, col, size, act, key, r, lay = 0) => { S.P.push(p.x, p.y, p.z); S.C.push(col.r, col.g, col.b); S.Z.push(size); S.PH.push(r()); S.A.push(act); S.K.push(key); S.L.push(lay); };
  S.build = (parent, NEU, NLINE) => {
    const NP = S.P, N = NP.length / 3; if (!N) return;
    const CELL = 13, grid = new Map(), keyc = (x, y, z) => ((x * 73856093) ^ (y * 19349663) ^ (z * 83492791)) | 0;
    const cell = i => [Math.floor(NP[i * 3] / CELL), Math.floor(NP[i * 3 + 1] / CELL), Math.floor(NP[i * 3 + 2] / CELL)];
    for (let i = 0; i < N; i++) { const k = keyc(...cell(i)); let a = grid.get(k); if (!a) grid.set(k, a = []); a.push(i); }
    const LP = [], LC = [], LK = [], LL = [], seen = new Set();
    for (let i = 0; i < N; i++) {
      const [x, y, z] = cell(i); let b1 = -1, d1 = 1e9, b2 = -1, d2 = 1e9;
      for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
        const a = grid.get(keyc(x + dx, y + dy, z + dz)); if (!a) continue;
        for (const j of a) { if (j === i) continue; const ex = NP[j * 3] - NP[i * 3], ey = NP[j * 3 + 1] - NP[i * 3 + 1], ez = NP[j * 3 + 2] - NP[i * 3 + 2], dd = ex * ex + ey * ey + ez * ez;
          if (dd < d1) { b2 = b1; d2 = d1; b1 = j; d1 = dd; } else if (dd < d2) { b2 = j; d2 = dd; } }
      }
      for (const [j, dd] of [[b1, d1], [b2, d2]]) {
        if (j < 0 || dd > 160 || dd < 9) continue; const pk = i < j ? i * N + j : j * N + i; if (seen.has(pk)) continue; seen.add(pk);
        for (const v of [i, j]) { LP.push(NP[v * 3], NP[v * 3 + 1], NP[v * 3 + 2]); LC.push(S.C[v * 3] * .36, S.C[v * 3 + 1] * .36, S.C[v * 3 + 2] * .36); LK.push(S.K[v]); LL.push(S.L[v]); }
      }
    }
    const lines = new THREE.LineSegments(attrs(new THREE.BufferGeometry(), { position: [LP, 3], aColor: [LC, 3], aKey: [LK, 1], aLay: [LL, 1] }), NLINE); lines.frustumCulled = false; parent.add(lines);
    const pts = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [NP, 3], aColor: [S.C, 3], aSize: [S.Z, 1], aPhase: [S.PH, 1], aAct: [S.A, 1], aKey: [S.K, 1], aLay: [S.L, 1] }), NEU); pts.frustumCulled = false; parent.add(pts);
  };
  return S;
}
const tint = (col, r, lv) => col.clone().multiplyScalar(lv * (.35 + Math.pow(r(), 1.6) * .75) * (r() < .04 ? 1.7 : 1));
// 纤维上撒神经元（every：隔几个点撒一次，per：每次几个），偶尔长出一根细枝
function sow(S, r, pts, colAt, lv, act, key, { twig = .1, fuzz = 2.4, every = 1, per = 2 } = {}) {
  pts.forEach((p, i) => {
    if (i % every) return;
    const col = colAt(i / (pts.length - 1 || 1));
    for (let k = 0; k < per; k++) S.add(p.clone().add(new V(gauss(r) * fuzz, gauss(r) * fuzz * .6, gauss(r) * fuzz)), tint(col, r, lv), 3.6 + r() * 3.6, act, key, r);
    if (r() < twig) {
      const d = new V(r() * 2 - 1, (r() * 2 - 1) * .4, r() * 2 - 1).normalize().multiplyScalar(10 + r() * 26);
      filament(r, p, p.clone().add(d), 4, .25).forEach(q => S.add(q.add(new V(gauss(r) * 1.4, gauss(r), gauss(r) * 1.4)), tint(col, r, lv * .8), 3 + r() * 2.6, act, key, r));
    }
  });
}

/* ================================================================== */
export async function createOps3D({ host, input }) {
  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance' });
  if (!renderer.capabilities.isWebGL2) throw new Error('需要 WebGL2');
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.outputColorSpace = THREE.SRGBColorSpace;
  const glc = renderer.domElement; glc.className = 'ops-gl'; host.insertBefore(glc, host.firstChild);
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0x01030a);
  const camera = new THREE.PerspectiveCamera(36, 1, 5, 40000);
  // 不开 MSAA：这台机器上多重采样的半浮点目标会让辉光整帧变黑
  const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType }));
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), .62, .45, .8); composer.addPass(bloom);
  composer.addPass(new OutputPass());
  const fxaa = new ShaderPass(FXAAShader); composer.addPass(fxaa);
  // 原画皮肤：背景、环盘、节点用 image-2 生成的原画（web/art/），程序画的装饰环和核心星云收起；
  // 数据层（行星、会话节点、派单环、分区环、团队环、代码飞轮）照旧。看板里「原画」按钮切换，记在 mg.ops.art（默认开）
  const ART = (() => { try { return localStorage.getItem('mg.ops.art') !== '0'; } catch { return true; } })();
  const ART_R = 830, ANISO = renderer.capabilities.getMaxAnisotropy();
  if (ART) { bloom.strength = .5; bloom.radius = .34; bloom.threshold = .8; }   // 原画模式：ACES 电影色调（高光自然发白，不像塑料），辉光收紧
  const artTex = url => { const t = new THREE.TextureLoader().load(url); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = ANISO; return t; };
  const GLOW = glowTexture(), TX = { ticks: HUD.ticks(), dash: HUD.dash(), arcs: HUD.arcs(), reticle: HUD.reticle(), ping: HUD.ping(), glint: HUD.glint() };
  const sprite = (map, col, op, scale, parent) => { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map, color: col, blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, opacity: op })); s.scale.setScalar(scale); if (parent) parent.add(s); return s; };

  const controls = new OrbitControls(camera, input);
  Object.assign(controls, { enableDamping: true, dampingFactor: .07, rotateSpeed: .5, zoomSpeed: .8, panSpeed: .7,
    minPolarAngle: .45, maxPolarAngle: 1.3, minDistance: 300, maxDistance: 12000, screenSpacePanning: false, autoRotate: false, autoRotateSpeed: .2 });
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
  const HOME = { pos: ART ? new V(0, 3420, 700) : new V(0, 985, 1610), target: new V(0, -10, 0) };   // 原画模式接近正俯视（参考图的角度）
  controls.minPolarAngle = .02; controls.maxPolarAngle = Math.PI - .02;   // 能整圈绕着看：斜着 30°、轴测角、侧面、翻到盘面下方都行
  camera.position.set(0, 1700, 2900); controls.target.copy(HOME.target);
  let intro = true, lastTouch = -1e9;
  controls.addEventListener('start', () => { controls.autoRotate = false; intro = false; lastTouch = performance.now(); });
  controls.addEventListener('end', () => { lastTouch = performance.now(); });
  // 3ds Max 式视角：Alt + 左键 = 绕视点自由旋转（全轴，可以翻过头顶）；Ctrl + 左键 = 绕鼠标下那一点旋转。
  // 自由视角期间不让 OrbitControls 接管（它会把俯仰角夹回 0.45~1.3），滚轮自己处理；普通拖动或飞行时回到常规视角。
  let freeCam = false, frag = null;
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2(), ground = new THREE.Plane(new V(0, 1, 0), 0), qa = new THREE.Quaternion(), qb = new THREE.Quaternion(), ax = new V(), pv = new V();
  function exitFree() { if (!freeCam) return; freeCam = false; camera.up.set(0, 1, 0); camera.lookAt(controls.target); }
  function pivotAt(e) {                               // 鼠标下的点：先看地面（盘面 y=0），打不到就用当前视点
    const b = input.getBoundingClientRect(); ndc.set((e.clientX - b.left) / b.width * 2 - 1, -(e.clientY - b.top) / b.height * 2 + 1);
    ray.setFromCamera(ndc, camera); const hit = ray.ray.intersectPlane(ground, new V());
    return hit && hit.distanceTo(camera.position) < camera.far * .5 ? hit : controls.target.clone();
  }
  host.addEventListener('pointerdown', e => {
    if (e.button !== 0) { exitFree(); return; }
    if (!e.altKey && !e.ctrlKey) { exitFree(); return; }      // 普通拖动交回 OrbitControls
    e.stopPropagation();                               // 不让 OrbitControls 收到（它把 Ctrl+左键当平移）
    fly = null; controls.autoRotate = false; intro = false; lastTouch = performance.now();
    if (!freeCam) { freeCam = true; camera.lookAt(controls.target); }
    frag = { x: e.clientX, y: e.clientY, pivot: e.ctrlKey ? pivotAt(e) : controls.target.clone(), id: e.pointerId };
    try { input.setPointerCapture(e.pointerId); } catch {}   // 拖出画布也继续转
  }, true);
  addEventListener('pointermove', e => {
    if (!frag || e.pointerId !== frag.id) return;
    const dx = e.clientX - frag.x, dy = e.clientY - frag.y; frag.x = e.clientX; frag.y = e.clientY;
    const k = .006;
    qa.setFromAxisAngle(ax.set(0, 1, 0), -dx * k);               // 左右：绕世界竖轴
    qb.setFromAxisAngle(ax.set(1, 0, 0).applyQuaternion(camera.quaternion), -dy * k);   // 上下：绕镜头自己的横轴，能翻过头顶
    qa.multiply(qb);
    pv.copy(camera.position).sub(frag.pivot).applyQuaternion(qa); camera.position.copy(frag.pivot).add(pv);
    pv.copy(controls.target).sub(frag.pivot).applyQuaternion(qa); controls.target.copy(frag.pivot).add(pv);
    camera.quaternion.premultiply(qa); camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion);
  });
  addEventListener('pointerup', e => { if (frag && e.pointerId === frag.id) { frag = null; lastTouch = performance.now(); } });
  host.addEventListener('wheel', e => {                  // 自由视角下的滚轮：沿视线推拉
    if (!freeCam) return; e.stopPropagation(); e.preventDefault();
    const f = Math.exp(e.deltaY * .0012); pv.copy(camera.position).sub(controls.target);
    const d = Math.max(controls.minDistance, Math.min(controls.maxDistance, pv.length() * f)); camera.position.copy(controls.target).add(pv.setLength(d));
  }, { capture: true, passive: false });

  /* ---------- 天球：着色器算的暗星云 + 均匀淡星（见 sky3d.js），怎么转都是星空 ---------- */
  const skyK0 = scene.children.length;
  const SKY = createSky(scene, { level: 1.0, seed: 311, palette: [[.03, .06, .14], [.07, .035, .12], [.02, .08, .1]] });
  const nebTex = seed => { const c = document.createElement('canvas'); c.width = c.height = 256; const x = c.getContext('2d'), r = rng(seed);
    for (let i = 0; i < 46; i++) { const cx = 128 + gauss(r) * 40, cy = 128 + gauss(r) * 30, R = 30 + r() * 70, g = x.createRadialGradient(cx, cy, 0, cx, cy, R);
      const a = .05 + r() * .07; g.addColorStop(0, `rgba(255,255,255,${a})`); g.addColorStop(1, 'rgba(255,255,255,0)'); x.fillStyle = g; x.fillRect(0, 0, 256, 256); }
    const m = x.createRadialGradient(128, 128, 60, 128, 128, 128); m.addColorStop(0, 'rgba(0,0,0,0)'); m.addColorStop(1, 'rgba(0,0,0,1)');   // 边缘收到 0：不出方框
    x.globalCompositeOperation = 'destination-out'; x.fillStyle = m; x.fillRect(0, 0, 256, 256);
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t; };
  const NEB = [];
  for (const [i, dir, col, size, op] of [[0, [-.7, .32, -1], [.25, .4, 1], 14000, .24], [1, [.9, .18, -.8], [.55, .3, .95], 12000, .2], [2, [.1, .55, -1], [.2, .75, .85], 10000, .15],
    [3, [-1, -.05, .3], [.35, .3, .9], 11000, .17], [4, [.8, .05, .7], [.2, .5, .9], 9000, .14]]) {
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: nebTex(.13 + i * .21), color: new THREE.Color(...col), transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false }));
    sp.position.set(...dir).normalize().multiplyScalar(16000); sp.scale.setScalar(size); sp.material.rotation = i * 1.3; sp.renderOrder = -18; scene.add(sp); NEB.push({ sp, op, ph: i * 1.7 });
  }
  const FARM = twinkleMaterial(true);
  {
    const r = rng(.517), n = 1800, P = [], C = [], S = [], PH = [], RT = [];
    for (let i = 0; i < n; i++) {
      const u = r() * 2 - 1, t = r() * TAU, q = Math.sqrt(1 - u * u), R = 3000 + r() * 9000;
      P.push(q * Math.cos(t) * R, u * R * .7 + 400, q * Math.sin(t) * R);
      const big = r() < .025, b = big ? .55 + r() * .2 : .16 + r() * .24, warm = r() < .18;   // 远处星空：压暗、亮星更少
      C.push(...(warm ? [b, b * .86, b * .66] : [b * .78, b * .9, b * 1.05])); S.push(big ? 3.4 + r() * 2 : 1.4 + r() * 1.4); PH.push(r()); RT.push(.4 + r() * 1.8);
    }
    const fs = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [P, 3], aColor: [C, 3], aSize: [S, 1], aPhase: [PH, 1], aRate: [RT, 1] }), FARM);
    fs.frustumCulled = false; fs.renderOrder = -17; scene.add(fs);
  }
  const skyObjs = scene.children.slice(skyK0, skyK0 + 2);   // createSky 加的天幕和星点
  let artBg = null;
  if (ART) {                                           // 背景原画贴在镜头后面：不随场景转，只随视角轻轻错位
    artBg = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ map: artTex('/art/bg-nebula.jpg'), depthTest: false, depthWrite: false, color: new THREE.Color(.42, .45, .55) }));
    artBg.renderOrder = -100; artBg.frustumCulled = false; camera.add(artBg); scene.add(camera);
    for (const o of skyObjs) o.visible = false; for (const n of NEB) n.sp.visible = false;
  }
  const skyKids = new Set(scene.children);
  // 盘面上的细尘：网关和行星之间那片空地上稀稀拉拉的小光点，一会儿亮一会儿暗
  const DUSTM = twinkleMaterial(false);
  {
    const r = rng(.293), n = 2200, P = [], C = [], S = [], PH = [], RT = [];
    for (let i = 0; i < n; i++) {
      const a = r() * TAU, R = 90 + Math.sqrt(r()) * 600, b = .1 + Math.pow(r(), 2.5) * .32;   // 盘面细尘：只做底纹，不抢 agent 节点
      P.push(Math.cos(a) * R, gauss(r) * 26, Math.sin(a) * R); C.push(b * .7, b * .86, b * 1.05);
      S.push(r() < .015 ? 11 + r() * 6 : 4 + r() * 5); PH.push(r()); RT.push(.5 + r() * 2.2);
    }
    const ds = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [P, 3], aColor: [C, 3], aSize: [S, 1], aPhase: [PH, 1], aRate: [RT, 1] }), DUSTM);
    ds.frustumCulled = false; scene.add(ds);
  }

  const decoK0 = scene.children.length;
  /* ---------- 仪表细环（很淡）+ 外圈派单环的环体、细线和刻度 ---------- */
  {
    const P = [], C = [];
    const seg = (a, b, k) => { P.push(a.x, a.y, a.z, b.x, b.y, b.z); C.push(k * .72, k * .9, k, k * .72, k * .9, k); };
    const ring = (R, k, y = 0, n = 360) => { for (let i = 0; i < n; i++) seg(polar(i / n * TAU, R, y), polar((i + 1) / n * TAU, R, y), k); };
    ring(400, .1, -2);
    ring(RING.inner, .42); ring(RING.bar0 + RING.barStep * RING.bars + 4, .2); ring(RING.outer, .34);
    scene.add(new THREE.LineSegments(attrs(new THREE.BufferGeometry(), { position: [P, 3], color: [C, 3] }), new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false })));
    const body = new THREE.Mesh(new THREE.RingGeometry(RING.inner - 4, RING.outer, 256, 1), new THREE.MeshBasicMaterial({ color: 0x02060d, transparent: true, opacity: .62, depthWrite: false, side: THREE.DoubleSide }));
    body.rotation.x = -Math.PI / 2; body.position.y = -3; body.renderOrder = -5; scene.add(body);
  }

  const RFM = [];
  {
    const seg = (arr, A, a0, a1, R, y) => { arr.push(Math.cos(a0) * R, y, Math.sin(a0) * R, Math.cos(a1) * R, y, Math.sin(a1) * R); A.push(a0, a1); };
    const mk = (fill, col, base, waves) => { const P = [], A = []; fill(P, A); const m = ringFlowMaterial(col, base, waves); RFM.push(m);
      const l = new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)).setAttribute('aA', new THREE.Float32BufferAttribute(A, 1)), m); l.frustumCulled = false; scene.add(l); };
    // 派单环的圆柱框：上下两道细圈 + 竖筋，让环有厚度
    mk((P, A) => { for (const y of [-12, 12]) for (let i = 0; i < 360; i++) seg(P, A, i / 360 * TAU, (i + 1) / 360 * TAU, RING.outer + 6, y);
      for (let i = 0; i < 120; i++) { const a = i / 120 * TAU; P.push(Math.cos(a) * (RING.outer + 6), -12, Math.sin(a) * (RING.outer + 6), Math.cos(a) * (RING.outer + 6), 12, Math.sin(a) * (RING.outer + 6)); A.push(a, a); } },
      0x9fc8ff, .14, [[.35, .3, 0, .08]]);
    // 内圈雷达扫描弧：一道渐亮的弧绕着内圈扫（弧在走，环不动）
    mk((P, A) => { for (let i = 0; i < 720; i++) seg(P, A, i / 720 * TAU, (i + 1) / 720 * TAU, RING.inner - 8, .5); }, 0xa8e8ff, .02, [[.9, .55, 0, .05], [.4, -.31, 2.4, .12]]);
    // 团队环外：虚线轨（随机长短的短划）
    mk((P, A) => { const r = rng(.61); let a = 0; while (a < TAU) { const w = .004 + r() * .03, gap = .003 + r() * .018; if (r() < .82) for (let q = 0; q < 3; q++) seg(P, A, a + w * q / 3, a + w * (q + 1) / 3, 874, 0); a += w + gap; } },
      0xcfe2ff, .22, [[.6, .18, 1, .3], [.45, -.12, 4, .2]]);
  }
  // 最外圈 agent 分区环（参考神经星环的扇区环）：每个 agent 一段，彩色括号 + 名字 + 会话数 / 状态 + 进度条；环不转
  const SB = { r0: 882, r1: 944, W: 4096, H: 128 };
  const sbC = document.createElement('canvas'); sbC.width = SB.W; sbC.height = SB.H;
  const sbTex = new THREE.CanvasTexture(sbC); sbTex.colorSpace = THREE.SRGBColorSpace; sbTex.anisotropy = 8;
  {
    const seg = 512, pos = [], uv = [], idx = [];
    for (let i = 0; i <= seg; i++) { const t = i / seg * TAU; pos.push(Math.cos(t) * SB.r0, 0, Math.sin(t) * SB.r0, Math.cos(t) * SB.r1, 0, Math.sin(t) * SB.r1); uv.push(i / seg, 0, i / seg, 1); }
    for (let i = 0; i < seg; i++) { const a = i * 2; idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2)); g.setIndex(idx);
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map: sbTex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
    m.frustumCulled = false; scene.add(m);
  }
  let sbFlash = new Map();
  function drawSectorBand(t = 0) {
    const c = sbC.getContext('2d'), W2 = SB.W, H2 = SB.H; c.clearRect(0, 0, W2, H2);
    c.fillStyle = 'rgba(200,225,255,.22)'; for (let x = 0; x < W2; x += 16) c.fillRect(x, H2 - 11, 1.5, x % 128 === 0 ? 9 : 4);   // 外沿刻度
    c.fillRect(0, H2 - 2, W2, 1); c.fillRect(0, 1, W2, 1);
    if (!W) { sbTex.needsUpdate = true; return; }
    const hubs = W.hubs, n = Math.max(1, hubs.length), maxS = Math.max(1, ...hubs.map(h => h.a.sessions || 0));
    hubs.forEach(h => {
      const a = h.ang0 ?? h.ang, u = (((a / TAU) % 1) + 1) % 1, w = W2 / n * .9, flip = Math.sin(a) > 0, on = !!(h.a.running || h.a.active), f = sbFlash.get(h.id) || 0;
      for (const xx of [u * W2, u * W2 - W2, u * W2 + W2]) {
        if (xx < -w || xx > W2 + w) continue;
        c.save(); c.translate(xx, H2 / 2); if (flip) c.rotate(Math.PI);
        const x0 = -w / 2, col = h.col;
        if (ART) {   // 参考图 3/4 的分区面板：底色透一点 agent 颜色，左侧一道彩色竖条，外沿一道细白线
          c.globalAlpha = (on ? .12 : .06) + .12 * f; c.fillStyle = col; c.fillRect(x0, -40, w, 80);
          c.globalAlpha = .5; c.fillStyle = '#d2e4fa'; c.fillRect(x0, -40, w, 1.5); c.fillRect(x0, 38.5, w * .35, 1.5);
          c.globalAlpha = .9 + .1 * f; c.fillStyle = col; c.fillRect(x0, -40, 6, 80); c.fillRect(x0 + w - 3, -40, 3, 22); c.globalAlpha = 1;
        } else {
        c.globalAlpha = .75 + .25 * f; c.strokeStyle = col; c.lineWidth = 4;   // 只描边：加粗的彩色框，不填色
        c.strokeRect(x0, -40, w, 80); c.globalAlpha = 1;
        c.fillStyle = col; c.fillRect(x0 + 10, -26, 3, 52);
        }
        c.textBaseline = 'middle'; c.textAlign = 'left';
        c.font = ART ? '600 44px "Bahnschrift","DIN Alternate",sans-serif' : '800 30px "Bahnschrift","DIN Alternate",sans-serif'; c.fillStyle = on ? '#ffffff' : 'rgba(225,236,250,.62)';
        if (ART && 'letterSpacing' in c) c.letterSpacing = '5px';   // 原画模式：环带离镜头远，名字放大、字距拉开才认得出；放不下就缩到面板宽
        const nm = String(h.a.name || h.a.id).toUpperCase();
        if (ART) { const fit = (w - 44) / Math.max(1, c.measureText(nm).width); if (fit < 1) c.font = `600 ${Math.max(24, Math.floor(44 * fit))}px "Bahnschrift","DIN Alternate",sans-serif`; }
        c.fillText(nm, x0 + 26, ART ? -8 : -10, w - 40); if ('letterSpacing' in c) c.letterSpacing = '0px';
        c.font = ART ? '500 22px "Bahnschrift",monospace' : '500 19px "Bahnschrift",monospace'; c.fillStyle = 'rgba(200,220,240,.7)';
        const st = h.a.running ? `RUN ${h.a.running} · ${h.a.sessions || 0} 会话` : h.a.sessions ? `IDLE · ${h.a.sessions} 会话` : 'STANDBY';
        c.fillText(st, x0 + 26, ART ? 26 : 20);
        const bw = w * .3, bx = x0 + w - bw - 14;   // 右侧进度条：会话占比
        c.fillStyle = 'rgba(200,225,255,.14)'; c.fillRect(bx, 16, bw, 5); c.fillStyle = col; c.fillRect(bx, 16, bw * (h.a.sessions || 0) / maxS, 5);
        if (on) { const k = .5 + .5 * Math.sin(t * 4); c.globalAlpha = .4 + .6 * k; c.beginPath(); c.arc(x0 + w - 22, -12, 6, 0, TAU); c.fill(); c.globalAlpha = 1; }
        c.restore();
      }
    });
    sbTex.needsUpdate = true;
  }
  const NEU = neuronMaterial(), NLINE = lineMaterial(), SATM = satMaterial(), PTS = pointsMaterial();
  if (ART) { NEU.uniforms.uGain.value = 1.8; NLINE.uniforms.uGain.value = 1.7; SATM.uniforms.uGain.value = 1.7; }   // 原画模式：agent 星云的节点和连线提亮
  /* ---------- 核心：记忆网关——白青色神经星云（致密胞体团 + 一层薄壳 + 往外放射的树突）+ 内光 + 两道细环 + 点云网环 ---------- */
  const sun = new THREE.Group(); scene.add(sun);
  const coreInner = sprite(GLOW, new THREE.Color(.72, .93, 1.25), .5, 92, sun);
  const coreHalo = sprite(GLOW, new THREE.Color(.25, .6, 1), .13, 380, sun);
  let sunFlare = 0, wave0 = -99, waveS = 0;
  const burst = k => { wave0 = performance.now() / 1000; waveS = k; sunFlare = Math.min(1.5, sunFlare + k * .6); };
  const coreSpin = new THREE.Group(); sun.add(coreSpin); let coreNEU = null, coreLine = null;
  {
    const r = rng(.137), CN = neuronSet();
    for (let i = 0; i < 1100; i++) { const p = new V(gauss(r), gauss(r) * .62, gauss(r)).multiplyScalar(17 + r() * 21); CN.add(p, tint(ICE, r, 1.08), 3.2 + r() * 3.4, .035, -1, r); }
    for (let i = 0; i < 700; i++) { const u = new V(gauss(r), gauss(r) * .55, gauss(r)).normalize(); CN.add(u.multiplyScalar(54 + gauss(r) * 7), tint(ICE, r, .82), 3 + r() * 3, .02, -1, r); }
    for (let i = 0; i < 18; i++) {                    // 树突：从胞体往外放射，末梢分叉
      const a = i / 18 * TAU + (r() - .5) * .3, y = gauss(r) * 16;
      sow(CN, r, filament(r, polar(a, 34, y * .4), polar(a, 120 + r() * 70, y), 4, .14), u => ICE.clone().lerp(new THREE.Color(.45, .72, 1.05), u), .85, .02, -1, { twig: .22, fuzz: 2 });
    }
    CN.build(coreSpin, NEU, NLINE);
    coreNEU = NEU.clone(); coreLine = NLINE.clone(); coreSpin.traverse(o => { if (o.material === NEU) o.material = coreNEU; else if (o.material === NLINE) o.material = coreLine; });   // 核心星团自己一份材质：不跟着 agent 提亮、演示时不狂闪成白团
  }
  // 核心涡轮：几张平放的图层叠在不同高度（定子 / 转子 / 细环 / 缓冲泡环），各自转；爆炸视图里按层号拉开
  const TT = { stator: TURB.stator(), rotor: TURB.rotor(), bubbles: TURB.bubbles(), fine: TURB.fine() };
  const turbPlane = (tex, half, col, op, lay, y) => {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(half * 2, half * 2), new THREE.MeshBasicMaterial({ map: tex, color: col, transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
    m.rotation.x = -Math.PI / 2; const g = new THREE.Group(); g.add(m); g.position.y = y; sun.add(g); return { g, m, lay, y };
  };
  const TC = new THREE.Color(.5, .8, 1.15);
  const coreT = { stator: turbPlane(TT.stator, 262, TC, .42, -2, -30), rotor: turbPlane(TT.rotor, 236, TC, .5, -1, -15), fine: turbPlane(TT.fine, 96, TC, .45, 0, 0), bubbles: turbPlane(TT.bubbles, 196, TC, .5, 1, 16) };
  const SUN_K = .7;
  sun.scale.setScalar(SUN_K);
  let cEx = 0, cExT = 0, gAct = 0, cRot = 0, cBub = 0;
  const coreRings = [];
  const cage = [];                                    // 反应堆收束环：上下各两道，和中间的涡轮一起组成立体的一柱
  for (const [R, y, op] of [[74, 44, .3], [88, 30, .18], [88, -46, .18], [74, -60, .3]]) {
    const m = new THREE.Mesh(new THREE.TorusGeometry(R, .5, 6, 160), new THREE.MeshBasicMaterial({ color: new THREE.Color(.55, .88, 1.2), transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false }));
    m.rotation.x = Math.PI / 2; const g = new THREE.Group(); g.add(m); g.position.y = y; g.userData.y = y; sun.add(g); cage.push(g);
  }
  for (const [R, tilt, op] of [[96, .55, .38], [110, -.4, .28]]) {
    const m = new THREE.Mesh(new THREE.TorusGeometry(R, .45, 6, 200), new THREE.MeshBasicMaterial({ color: new THREE.Color(.5, .85, 1.2), transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false }));
    const g = new THREE.Group(); g.rotation.x = tilt; g.add(m); sun.add(g); coreRings.push(g);
  }
  // 点云网环：环带上几百个点，近邻之间连细线（参考 HUD 的那种点云圈）
  const plexus = new THREE.Group(); sun.add(plexus);
  {
    const r = rng(.09), n = 460, pts = [];
    for (let i = 0; i < n; i++) { const a = r() * TAU, R = 140 + gauss(r) * 13, y = gauss(r) * 8; pts.push(new V(Math.cos(a) * R, y, Math.sin(a) * R)); }
    const P = new Float32Array(n * 3), C = new Float32Array(n * 3), S = new Float32Array(n), PH = new Float32Array(n);
    pts.forEach((p, i) => { P.set([p.x, p.y, p.z], i * 3); const b = .4 + r() * .55; C.set([b * .6, b * .9, b * 1.1], i * 3); S[i] = 7 + r() * 7; PH[i] = r(); });
    const g = new THREE.BufferGeometry();
    for (const [k, v, sz] of [['position', P, 3], ['aColor', C, 3], ['aSize', S, 1], ['aPhase', PH, 1]]) g.setAttribute(k, new THREE.BufferAttribute(v, sz));
    const pm = pointsMaterial(); plexus.add(new THREE.Points(g, pm)); plexus.userData.pm = pm;
    const lv = [];
    for (let i = 0; i < n; i++) {
      const near = pts.map((q, j) => [j, pts[i].distanceToSquared(q)]).filter(([j]) => j !== i).sort((a, b) => a[1] - b[1]).slice(0, 2);
      for (const [j, d2] of near) if (j > i && d2 < 900) lv.push(pts[i].x, pts[i].y, pts[i].z, pts[j].x, pts[j].y, pts[j].z);
    }
    const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.Float32BufferAttribute(lv, 3));
    plexus.add(new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: 0x6fc4ff, transparent: true, opacity: .24, blending: THREE.AdditiveBlending, depthWrite: false })));
  }

  /* ---------- 随数据重建：行星、卫星轨道、管线、星云、派单环格子、关联、通信链路 ---------- */
  const dyn = new THREE.Group(); scene.add(dyn);
  const orbitG = new THREE.Group(); let orbA = 0;
  const LEAFM = pointsMaterial(true), RT = TURB.rotor(), ST = TURB.stator();
  const branchMat = streamMaterial(), trunkMat = flowMaterial(.14, 110, 10, 1.6), linkMat = flowMaterial(.05, 70, 14, 1), relMat = flowMaterial(.06, 80, 12), chanMat = flowMaterial(.3, 120, 4);
  const RINGM = ringBarMaterial();
  const HIMATS = [NEU, NLINE, SATM, branchMat, trunkMat, linkMat, relMat, chanMat, RINGM, LEAFM];
  const ART_NODE = ART ? artTex('/art/node.png') : null, artBeamMats = [];
  // 环盘的一层：只取半径 r0~r1 一圈（边缘柔化，几层拼起来没缝），两道快慢不同的扫光只照亮原画里本来就亮的线
  // 环盘的一层：平面上只取半径 r0~r1 一圈（边缘柔化），采样原画的 t0~t1 那一圈（可以把原画的外圈细环挪到更外面）；
  // lo/hi：按亮度滤色，只留线条和灯带，把深灰的面板底色压掉（参考图里 agent 周围是深色宇宙，不是贴图）
  function artDiscMat(map, { r0, r1, t0 = r0, t1 = r1, gain = 1, lo = 0, hi = 0, x = 1 }) {
    return new THREE.ShaderMaterial({
      uniforms: { map: { value: map }, uR0: { value: r0 }, uR1: { value: r1 }, uT0: { value: t0 }, uT1: { value: t1 }, uGain: { value: gain }, uLo: { value: lo }, uHi: { value: hi }, uTime: { value: 0 }, uPulse: { value: 0 }, uB0: { value: -99 }, uBS: { value: 0 }, uCon: { value: 1.55 }, uSat: { value: .62 }, uX: { value: x } },
      vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.); }',
      fragmentShader: `uniform sampler2D map; uniform float uR0, uR1, uT0, uT1, uGain, uLo, uHi, uTime, uPulse, uB0, uBS, uCon, uSat, uX; varying vec2 vUv;
        void main(){
          vec2 p = vUv - .5; float r = length(p) * 2.;
          float m = (uR0 <= 0. ? 1. : smoothstep(uR0 - .012, uR0 + .012, r)) * (1. - smoothstep(uR1 - .012, uR1 + .012, r));
          if (m <= 0.) discard;
          float rt = uT0 + (uT1 - uT0) * clamp((r - uR0) / max(1e-4, uR1 - uR0), 0., 1.);
          vec2 q = r > 1e-4 ? p / r * rt : vec2(0.);
          vec3 c = texture2D(map, .5 + q).rgb;   // q = 方向 × 原画半径 / 2，正好落在贴图坐标里
          if (uX > 0. && rt > .04) c *= smoothstep(.0016, .0046, min(abs(q.x), abs(q.y)));   // 抹掉原画里过核心的十字细线
          c = pow(c, vec3(uCon)); float l2 = dot(c, vec3(.299, .587, .114)); c = max(vec3(0.), mix(vec3(l2), c, uSat)) * vec3(.84, .96, 1.14);
          float L = max(c.r, max(c.g, c.b)), a = atan(p.y, p.x);
          if (uHi > 0.) c *= smoothstep(uLo, uHi, L);
          float sw = pow(max(0., cos(a - uTime * .3)), 90.) + .6 * pow(max(0., cos(a + uTime * .19 + 2.1)), 140.);
          float wave = exp(-pow((rt - fract(uTime * .16) * 1.15) * 16., 2.)) * .8;                       // 心跳：一圈亮光从核心往外推
          float bt = uTime - uB0, bw = bt > 0. ? exp(-pow((rt - bt * .5) * 15., 2.)) * uBS * exp(-bt * .55) : 0.;   // 记忆沉淀的冲击波
          c *= uGain * (1. + (sw * 1.6 + wave * uPulse + bw * 2.6) * smoothstep(.12, .55, L));
          c += vec3(.35, .65, 1.) * bw * .05;
          gl_FragColor = vec4(c * m, 1.);
        }`,
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide,
    });
  }
  // 光束：沿曲线跑的光点 + 很淡的常亮底色；靠核心一端暖白，往外过渡到 agent 颜色
  function artBeamMat(col, op, speed, seed, len, dashed) {
    const m = new THREE.ShaderMaterial({
      uniforms: { uCol: { value: new THREE.Color(col) }, uOp: { value: op }, uTime: { value: 0 }, uSpeed: { value: speed }, uSeed: { value: seed }, uLen: { value: len } },
      vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.); }',
      fragmentShader: `uniform vec3 uCol; uniform float uOp, uTime, uSpeed, uSeed, uLen; varying vec2 vUv;
        void main(){
          float t = vUv.x, d = fract(t * uLen / 260. - uTime * uSpeed + uSeed);
          float dash = ${dashed ? 'smoothstep(0., .05, d) * (1. - smoothstep(.05, .3, d))' : '0.'};
          float fade = smoothstep(0., .05, t) * (1. - .5 * smoothstep(.9, 1., t));
          gl_FragColor = vec4(mix(vec3(.9, .95, 1.), uCol, smoothstep(.02, .3, t)) * (uOp * (.32 + dash * 2.4)) * fade, 1.);
        }`,
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
    });
    artBeamMats.push(m); return m;
  }
  // 核心 → 行星：走网关的 agent 三股缠绕的光束（中间最亮），没走网关的只有一股很淡的虚光；都在行星的公转组里，跟着转
  function artBeams(parent, h, A, col, live, Rp) {
    const gw = !!h.gw, S = polar(h.ang + .22, ART ? 196 : 46, 6),   // 原画模式：光束从涡轮外沿出发，不盖住中间的涡轮
       side = new V(-Math.sin(h.ang), 0, Math.cos(h.ang)), bend = (hashf(h.id, 61) < .5 ? 1 : -1) * h.orbR * .22;
    const E = A.clone().add(polar(h.ang + Math.PI, Rp * .9, 0));
    let main = null;   // 中间那股光束的曲线（行星公转组的本地坐标），演示时光点沿它进出核心
    for (const k of gw ? [-1, 0, 1] : [0]) {
      const D = E.clone().sub(S), c1 = S.clone().addScaledVector(D, .32).addScaledVector(side, bend + k * 26), c2 = S.clone().addScaledVector(D, .7).addScaledVector(side, -bend * .55 + k * 16);
      c1.y += 50 + k * 14; c2.y += 38 - k * 10;
      const cv = new THREE.CubicBezierCurve3(S, c1, c2, E), len = cv.getLength(), seg = Math.max(48, Math.round(len / 10)); if (!k) main = cv;
      const add = (rad, op, dashed) => parent.add(new THREE.Mesh(new THREE.TubeGeometry(cv, seg, rad, 6, false), artBeamMat(col, op * Math.min(1.1, live), h.a.running ? .55 : .3, hashf(h.id, 70 + k), len, dashed)));
      add(k ? 1.5 : 3, gw ? (k ? .6 : 1.15) : .32, gw);
    }
    return main;
  }
  let W = null, planets = [], hiTex = null, hiN = 1, keyOf = new Map(), trunkCurve = new Map(), dynLines = [], CH = [], chanObj = null;
  let slotGeo = null, slotBase = null, slotRange = new Map(), reticle = null, sectors = [];
  const pulses = [], sparks = [], pings = [];

  function setHi() {
    const d = new Uint8Array(hiN * 4); for (let i = 0; i < hiN; i++) { d[i * 4] = 255; d[i * 4 + 3] = 255; }
    hiTex = new THREE.DataTexture(d, hiN, 1, THREE.RGBAFormat); hiTex.needsUpdate = true;
    for (const m of HIMATS) { m.uniforms.uHi.value = hiTex; m.uniforms.uHiN.value = hiN; }
  }
  function clear() {
    dyn.traverse(o => { if (o.geometry && !o.isSprite) o.geometry.dispose(); if (o.material && !HIMATS.includes(o.material) && o.material !== PTS && o.material.dispose) { if (o.material.map === RT || o.material.map === ST) { o.material.dispose(); return; } if (o.material.map && o.material.map.userData.own) o.material.map.dispose(); o.material.dispose(); } });
    dyn.clear(); orbitG.clear(); dyn.add(orbitG); planets = []; dynLines = []; sectors = []; chanObj = null; slotGeo = null; reticle = null; trunkCurve = new Map(); slotRange = new Map();
    pulses.length = 0; sparks.length = 0; pings.length = 0; beams.length = 0; artBeamMats.length = 0;
  }

  function setWorld(w) {
    const prevP = new Map(planets.map(p => [p.h.id, p]));   // 重建前记下每台的动画状态
    W = w; clear();
    keyOf = new Map(); let n = 0;
    for (const o of w.sess) keyOf.set(o.id, n++);
    for (const h of w.hubs) keyOf.set(h.id, n++);
    for (const r of w.rels) keyOf.set('rel:' + r.a + '|' + r.b, n++);
    hiN = Math.max(1, n); setHi();
    const WN = neuronSet(), geosT = [], geosL = [], JP = [], JC = [], JS = [], JPH = [];

    const NH = w.hubs.length, ORB0 = ART ? 478 : 300, ORB1 = ART ? 522 : 530;   // 原画模式：行星落在核心环和外圈细环之间的深色空间里
    w.hubs.forEach((h, i) => { h.orbR = NH > 1 ? ORB0 + (ORB1 - ORB0) * (i % 2 ? (i + NH) / 2 : i / 2) / (NH - 1) : 420; });   // 相邻的两颗错开半径，免得挤在一起
    // 行星轨道线：每颗一条很淡的圆
    { const OP = []; for (const h of w.hubs) for (let q = 0; q < 240; q++) { const a = q / 240 * TAU, b = (q + 1) / 240 * TAU; OP.push(Math.cos(a) * h.orbR, -1, Math.sin(a) * h.orbR, Math.cos(b) * h.orbR, -1, Math.sin(b) * h.orbR); }
      dyn.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(OP, 3)), new THREE.LineBasicMaterial({ color: 0x6f9fd0, transparent: true, opacity: .1, blending: THREE.AdditiveBlending, depthWrite: false }))); }
    for (const h of w.hubs) {
      const r = rng(hashf(h.id, 3)), col = new THREE.Color(h.col), key = keyOf.get(h.id), A = polar(h.ang, h.orbR);
      const piv = new THREE.Group(); orbitG.add(piv); piv.userData.wr = TAU / (35 + hashf(h.id, 51) * 50); piv.userData.wp = hashf(h.id, 52) * TAU; piv.userData.amp = .3 * Math.PI / Math.max(2, NH);   // 各自的快慢摆动
      const live = h.a.running ? 1.2 : h.a.active ? 1.05 : h.a.sessions ? .85 : .45, act = h.a.running ? .05 : h.a.active ? .03 : h.a.sessions ? .012 : .003;
      const ns = h.a.sessions || 0, Rp = ns ? 28 + Math.min(20, Math.sqrt(ns) * 2.4) : 18;
      const pg = new THREE.Group(); pg.position.copy(A); piv.add(pg);
      const sz = Rp * 256 / HR, base = hudBase(h.col, CODE[h.a.id] || String(h.a.id).slice(0, 2).toUpperCase()); base.userData.own = true;
      const hud = { base: sprite(base, WHITE, Math.min(1, live), sz, pg), ticks: sprite(TX.ticks, col, .75 * live, sz, pg), dash: sprite(TX.dash, col, .6 * live, sz, pg), arcs: sprite(TX.arcs, col, .9 * live, sz, pg) };
      const reactor = sprite(GLOW, col.clone().lerp(WHITE, .65), .85 * live, Rp * .95, pg), rring = sprite(TX.ping, col.clone().lerp(WHITE, .4), .55 * live, Rp * 1.05, pg);
      const glow = sprite(GLOW, col, .16 * live, Rp * 3.4, pg), haze = sprite(GLOW, col.clone().multiplyScalar(.75), .11 * live, Rp * 10, pg);
      const glint = sprite(TX.glint, WHITE, 0, Rp * 1.3, pg); glint.position.set(-Rp * .55, Rp * .62, 0);
      // 发动机的轴：星云、转子、对话节点都在这个倾斜组里（和轨道面一致），爆炸视图沿它的局部 y 拆开
      const tilt = new THREE.Group(); tilt.rotation.set(.3 + hashf(h.id, 1) * .2, 0, (hashf(h.id, 9) - .5) * .4); pg.add(tilt);
      // 行星周围的神经星云（第 -2 层）：每个 agent 一种形状——球壳 / 光环 / 双旋臂 / 薄盘，不长乱七八糟的树突
      const PN = neuronSet(), shape = w.hubs.indexOf(h) % 4;
      const soma = Math.min(420, 140 + Math.round(Math.sqrt(ns) * 32));
      for (let i = 0; i < soma; i++) {
        let p;
        if (shape === 0) { const a = r() * TAU, R = Rp * (1.12 + Math.pow(r(), 1.7) * 1.1); p = polar(a, R, gauss(r) * Rp * .32); }
        else if (shape === 1) { const a = r() * TAU, R = Rp * (1.55 + gauss(r) * .1); p = polar(a, R, gauss(r) * Rp * .07); }
        else if (shape === 2) { const u = r(), arm = r() < .5 ? 0 : Math.PI, R = Rp * (1.1 + u * 1.5); p = polar(arm + u * 4.4 + gauss(r) * .16, R, gauss(r) * Rp * .1); }
        else { const R = Rp * (1.12 + Math.sqrt(r()) * 1.25); p = polar(r() * TAU, R, gauss(r) * Rp * .06); }
        PN.add(p, tint(col, r, live * 1.1), 3.6 + r() * 3.4, act, key, r, -2);
      }
      PN.build(tilt, NEU, NLINE);
      // 转子（第 -1 层）：一圈弯叶片，转速跟这个 agent 的事件走；外面一圈定子刻度不转
      const tplane = (tex, half, op) => { const m = new THREE.Mesh(new THREE.PlaneGeometry(half * 2, half * 2), new THREE.MeshBasicMaterial({ map: tex, color: col.clone().multiplyScalar(.95), transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide })); m.rotation.x = -Math.PI / 2; const g = new THREE.Group(); g.add(m); tilt.add(g); return g; };
      const rotor = tplane(RT, Rp * 2.05, .42 * Math.max(.5, live)), stator = tplane(ST, Rp * 2.35, .26 * Math.max(.5, live));
      // 对话节点：按状态分内 / 中 / 外三圈，在同一个轨道面上，整团一起慢慢转（相对位置不变，连线才能有固定的结构）
      const mine = w.sess.filter(o => o.hub === h), RN = [['在跑 / 活跃', mine.filter(o => o.s.state === 'running' || o.s.state === 'active')], ['空闲', mine.filter(o => o.s.state === 'idle')], ['已结束', mine.filter(o => o.s.state === 'done')]].filter(l => l[1].length);
      const rows = RN.map(l => l[1]);
      const orbits = [];
      const spin = new THREE.Group(); tilt.add(spin);
      if (rows.length) {
        const w0 = TAU / 170 * (h.a.running ? 1.3 : 1), ph = hashf(h.id, 40) * TAU;
        const ON = neuronSet(), geosB = [], SP = [], SC = [], SZ = [], SPH = [], SK = [], SL = [], SY = [], OP = [], OC = [], OZ = [], OPH = [], OK = [], OL = [];
        const INT = { running: 1, active: .72, idle: .42, done: .22 }, LV = { running: 1.4, active: 1.1, idle: .72, done: .45 }, NR = { running: 9, active: 8, idle: 6.5, done: 5.5 };
        const placed = [];
        const CAP = 12, TIER = 17;                       // 一圈最多 12 个节点，多出来的往上叠一圈
        rows.forEach((list, k) => {
          const R = ART ? Rp * 1.75 + 12 + k * 20 : Rp * 2.4 + 16 + k * 30, nt = Math.ceil(list.length / CAP);
          const ringM = new THREE.LineBasicMaterial({ color: col.clone().multiplyScalar(.9), transparent: true, opacity: .08, blending: THREE.AdditiveBlending, depthWrite: false });
          const ringL = new THREE.Group(); spin.add(ringL);
          for (let t = 0; t < nt; t++) { const rp = []; for (let i = 0; i <= 128; i++) { const a = i / 128 * TAU; rp.push(Math.cos(a) * R, t * TIER, Math.sin(a) * R); } ringL.add(new THREE.Line(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(rp, 3)), ringM)); }
          if (nt > 1) { const vp = []; for (let q = 0; q < 6; q++) { const a = q / 6 * TAU + .3; vp.push(Math.cos(a) * R, 0, Math.sin(a) * R, Math.cos(a) * R, (nt - 1) * TIER, Math.sin(a) * R); }   // 几根竖筋把各层串成一座塔
            ringL.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(vp, 3)), ringM)); }
          orbits.push({ spin, tilt, ringM, ringL, k, w: w0, ph, R, name: RN[k][0], n: list.length, h: (nt - 1) * TIER });
          const ph0 = hashf(h.id, k + 20) * TAU;
          placed.push(list.map((o, j) => { const t = Math.floor(j / CAP), m = Math.min(CAP, list.length - t * CAP); return { o, a: ph0 + ((j % CAP) + (t % 2) * .5) / m * TAU, R, y: t * TIER, ringM }; }));
        });
        // 连线：c 从 A 端（父节点 / 行星）到 B 端（这个节点），每根线都是常亮的跑马灯
        const link = (c, i0, key2, wid, col2, l0 = 0, l1 = l0) => geosB.push(tag(new THREE.TubeGeometry(c, Math.max(8, Math.round(c.getLength() / 4)), wid, 6, false),
          { aLen: c.getLength(), aSeed: hashf(String(key2) + geosB.length, 7), aColor: col2.toArray(), aDuty: i0, aKey: key2, aLay: l0, aLay1: l1 }));
        const beads = (c, ro, lv, l0 = 0, l1 = l0) => c.getPoints(12).forEach((q, i) => { if (i % 3 || i === 0 || i === 12) return; ON.add(q, tint(col, ro, Math.min(1, lv) * .7), 3 + ro() * 2, h.a.running ? .03 : .01, key, ro, l0 + (l1 - l0) * i / 12); });
        placed.forEach((row, k) => row.forEach((n, j) => {
          const o = n.o, st = o.s.state, lv = LV[st] || .45, ro = rng(hashf(o.id, 5)), B = polar(n.a, n.R, n.y), kk = keyOf.get(o.id);
          const lc = col.clone().multiplyScalar(st === 'done' ? .5 : st === 'idle' ? .72 : 1).lerp(WHITE, .08);
          let c;
          {                                               // 核心（反应炉）→ 节点：一根辐条，微微拱起
            const dir = B.clone().setY(0).normalize(), S0 = dir.clone().multiplyScalar(Rp * .3), E = B.clone().addScaledVector(dir, -NR[st]), M = S0.clone().lerp(E, .5); M.y += (n.R - Rp) * .12;
            c = new THREE.QuadraticBezierCurve3(S0, M, E); n.legs = [{ c, obj: spin, l0: 0, l1: k }];
          }
          link(c, INT[st] || .22, kk, st === 'running' ? 1.1 : st === 'active' ? .9 : st === 'idle' ? .65 : .5, lc, 0, k);
          beads(c, ro, lv, 0, k);
          if (false) {   // 同一圈相邻节点之间一段弧
            const m = row[(j + 1) % row.length], a0 = n.a + NR[st] / n.R * 1.3, a1 = (m.a > n.a ? m.a : m.a + TAU) - (NR[m.o.s.state] || 6) / n.R * 1.3;
            if (a1 > a0 + .04) {
              const ap = []; const nn = Math.max(4, Math.ceil((a1 - a0) * n.R / 10)); for (let i = 0; i <= nn; i++) ap.push(polar(a0 + (a1 - a0) * i / nn, n.R));
              const i2 = Math.max(INT[st] || .22, INT[m.o.s.state] || .22) * .8;
              link(new THREE.CatmullRomCurve3(ap), i2, kk, .55, col.clone().multiplyScalar(.45 + i2 * .5), k, k);
            }
          }
          const tc = col.clone().lerp(WHITE, .35).multiplyScalar(lv); SP.push(B.x, B.y, B.z); SC.push(tc.r, tc.g, tc.b);
          SZ.push(st === 'running' ? 52 : st === 'active' ? 44 : st === 'idle' ? 34 : 27); SPH.push(ro()); SK.push(kk); SL.push(st === 'running' ? 3 : st === 'active' ? 2 : st === 'idle' ? 1 : 0); SY.push(k);
          o._grp = spin; o._loc = B; o._legs = n.legs; o._orbit = { ringM: n.ringM }; o._planet = h.id; o._lay = k;
          o.leaves.forEach((lf, i2) => {
            const la = n.a + (i2 - (o.leaves.length - 1) / 2) * .09, lr = n.R + 12 + (i2 % 2) * 7, L = new V(Math.cos(la) * lr, n.y + ((i2 % 3) - 1) * 4, Math.sin(la) * lr);
            lf._grp = spin; lf._loc = L; lf._lay = k + .45; lf._hubId = h.id; OP.push(L.x, L.y, L.z); OK.push(kk); OL.push(k + .45);
            const c2 = (lf.kind === 'file' ? new THREE.Color(.4, .88, 1) : lf.kind === 'mem' ? new THREE.Color(1, .9, .7) : new THREE.Color(.9, .95, 1)).multiplyScalar(Math.min(1, lv) * .85);
            OC.push(c2.r, c2.g, c2.b); OZ.push(10); OPH.push(ro());
          });
        }));
        if (geosB.length) spin.add(new THREE.Mesh(mergeGeometries(geosB), branchMat));
        ON.build(spin, NEU, NLINE);
        const sp = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [SP, 3], aColor: [SC, 3], aSize: [SZ, 1], aPhase: [SPH, 1], aKey: [SK, 1], aLive: [SL, 1], aLay: [SY, 1] }), SATM); sp.frustumCulled = false; spin.add(sp);
        if (OP.length) { const op = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [OP, 3], aColor: [OC, 3], aSize: [OZ, 1], aPhase: [OPH, 1], aKey: [OK, 1], aLay: [OL, 1] }), LEAFM); op.frustumCulled = false; spin.add(op); }
      }
      const tools = mine.reduce((a, o) => a + (o.s.tool_calls || 0), 0);
      const layerInfo = [{ lay: -2, R: Rp * 2.6, name: '神经星云', sub: ns ? ns + ' 段会话的记忆' : '还没有会话' }, { lay: -1, R: Rp * 2.15, name: '转子', sub: '工具调用 ' + tools + ' 次 · 转速 = 实时事件' },
        { lay: 0, R: Rp * 1.05, name: '核心 · ' + (h.a.name || h.a.id), sub: h.a.running ? h.a.running + ' 段在跑' : h.a.sessions ? '待命' : '没开工' },
        ...orbits.map(ob => ({ lay: ob.k, R: ob.R, name: ob.name, sub: ob.n + ' 段对话节点' }))];
      if (orbits.length) layerInfo[3].lay = 0.001;     // 第一圈和核心同层：标注错开一点
      const layerInfoRef = layerInfo;
      // 爆炸视图的导轨：每层一圈细环（同轴、等距）+ 一根中轴，平时不画
      const guide = new THREE.Group(); tilt.add(guide); guide.visible = false;
      const gm = new THREE.LineBasicMaterial({ color: col.clone().lerp(WHITE, .35), transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false });
      const gl = [], lays = [-2, -1, 0, ...orbits.map(ob => ob.k)].filter((v, i, a) => a.indexOf(v) === i);
      for (const L of lays) { const R = L === -2 ? Rp * 2.6 : L === -1 ? Rp * 2.2 : L === 0 && !orbits.length ? Rp * 1.2 : (orbits.find(ob => ob.k === L) || { R: Rp * 1.2 }).R;
        for (let q = 0; q < 96; q++) { const a = q / 96 * TAU, b = (q + 1) / 96 * TAU; gl.push(Math.cos(a) * R, L, Math.sin(a) * R, Math.cos(b) * R, L, Math.sin(b) * R); }
        for (let q = 0; q < 4; q++) { const a = q / 4 * TAU + .4; gl.push(Math.cos(a) * R * .96, L, Math.sin(a) * R * .96, Math.cos(a) * R * 1.04, L, Math.sin(a) * R * 1.04); } }
      gl.push(0, -2.4, 0, 0, Math.max(...lays) + .6, 0);
      const gg = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(gl, 3)); gg.userData.ys = gl.filter((_, i) => i % 3 === 1);
      guide.add(new THREE.LineSegments(gg, gm));
      // 爆炸视图的机械零件（平时不画）：端盖 / 主轴承 / 传动齿轮 / 励磁线圈 / 散热屏 / 接口底座 + 主轴；
      // 每个零件都对应这个 agent 的一项真实数据，标注引线锚在零件边缘
      const kit = new THREE.Group(); tilt.add(kit); kit.visible = false;
      const kc = col.clone().lerp(WHITE, .45), kmats = [], kitParts = [], spinParts = [];
      const KL = (P, op, c2) => { const m = new THREE.LineBasicMaterial({ color: c2 || kc, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false }); m.userData.op = op; kmats.push(m);
        const l = new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)), m); l.frustumCulled = false; return l; };
      const arcP = (P, cx, cz, R, y = 0, n = 64, a0 = 0, a1 = TAU) => { for (let i = 0; i < n; i++) { const u = a0 + (a1 - a0) * i / n, v = a0 + (a1 - a0) * (i + 1) / n; P.push(cx + Math.cos(u) * R, y, cz + Math.sin(u) * R, cx + Math.cos(v) * R, y, cz + Math.sin(v) * R); } };
      const radP = (P, a, r0, r1, y = 0) => P.push(Math.cos(a) * r0, y, Math.sin(a) * r0, Math.cos(a) * r1, y, Math.sin(a) * r1);
      const wall = (P, R, h, n) => { arcP(P, 0, 0, R, -h, Math.max(48, n * 4)); for (let i = 0; i < n; i++) { const a = i / n * TAU; P.push(Math.cos(a) * R, 0, Math.sin(a) * R, Math.cos(a) * R, -h, Math.sin(a) * R); } };
      const addPart = (lay, R, name, sub, build, spin) => { const g = new THREE.Group(); g.userData.lay = lay; build(g); kit.add(g); if (spin) spinParts.push([g, spin]); kitParts.push({ lay, R, name, sub }); };
      const topK = Math.max(0, orbits.length - 1) + Math.max(0, ...orbits.map(o => o.h || 0)) / EXH;
      const subN = mine.filter(o => o.s.subagent).length, ctxs = mine.filter(o => o.s.ctx_tokens).map(o => Math.min(1, o.s.ctx_tokens / 200000)), ctxAvg = ctxs.length ? ctxs.reduce((a, b) => a + b, 0) / ctxs.length : 0;
      const models = [...new Set(mine.map(o => o.s.model).filter(Boolean))];
      const bearL = Math.max(topK, .5) + .6, capL = bearL + .6;
      addPart(capL, Rp * 1.6, '端盖', (h.a.total_sessions ?? ns) + ' 段会话 · 封装', g => { const P = [], B = [];
        arcP(P, 0, 0, Rp * 1.6, 0, 120); arcP(P, 0, 0, Rp * 1.5, 0, 120); arcP(P, 0, 0, Rp * .5, 0, 48); arcP(P, 0, 0, Rp * .42, 0, 48); wall(P, Rp * 1.6, 7, 32);
        for (let i = 0; i < 4; i++) { const a = i / 4 * TAU + Math.PI / 4; radP(P, a - .06, Rp * .5, Rp * 1.5); radP(P, a + .06, Rp * .5, Rp * 1.5); }
        for (let i = 0; i < 12; i++) { const a = i / 12 * TAU; arcP(B, Math.cos(a) * Rp * 1.3, Math.sin(a) * Rp * 1.3, Rp * .055, 0, 12); }
        g.add(KL(P, .55), KL(B, .9)); });
      addPart(bearL, Rp * 1.38, '主轴承', subN ? subN + ' 个子代理挂载' : (models.length ? models.length + ' 个模型 · ' + models[0] : '承载待命'), g => { const P = [];
        for (const y of [0, -5]) { arcP(P, 0, 0, Rp * 1.38, y, 96); arcP(P, 0, 0, Rp * 1.12, y, 96); }
        g.add(KL(P, .5));
        for (let i = 0; i < 18; i++) { const sp = sprite(GLOW, kc, 0, 10, g); sp.position.copy(polar(i / 18 * TAU, Rp * 1.25, -2.5)); sp.material.userData.op = .85; kmats.push(sp.material); } }, .5);
      addPart(.5, Rp * 2.02, '传动齿轮', '工具调用 ' + tools + ' 次', g => { const P = [], T = 44, R1 = Rp * 1.86, R2 = Rp * 2.02, w = TAU / T, pt = (an, r) => [Math.cos(an) * r, 0, Math.sin(an) * r];
        for (let i = 0; i < T; i++) { const a = i * w; P.push(...pt(a, R1), ...pt(a + w * .3, R1), ...pt(a + w * .3, R1), ...pt(a + w * .36, R2), ...pt(a + w * .36, R2), ...pt(a + w * .74, R2), ...pt(a + w * .74, R2), ...pt(a + w * .8, R1), ...pt(a + w * .8, R1), ...pt(a + w, R1)); }
        arcP(P, 0, 0, Rp * 1.56, 0, 96); arcP(P, 0, 0, Rp * .55, 0, 48); arcP(P, 0, 0, Rp * .34, 0, 32);
        for (let i = 0; i < 6; i++) { const a = i / 6 * TAU; radP(P, a - .07, Rp * .55, Rp * 1.56); radP(P, a + .07, Rp * .55, Rp * 1.56); arcP(P, Math.cos(a + TAU / 12) * Rp * 1.06, Math.sin(a + TAU / 12) * Rp * 1.06, Rp * .2, 0, 24); }
        g.add(KL(P, .6)); }, -.35);
      addPart(-.5, Rp * 1.25, '励磁线圈', h.a.running ? h.a.running + ' 段在跑 · 满载' : (h.a.active || 0) + ' 段活跃 · 待命', g => { const P = [], Q = [], turns = 9, Hc = 26, n = turns * 40, Rc = Rp * 1.12;
        for (let i = 0; i < n; i++) { const u = i / n, v = (i + 1) / n; P.push(Math.cos(u * turns * TAU) * Rc, (u - .5) * Hc, Math.sin(u * turns * TAU) * Rc, Math.cos(v * turns * TAU) * Rc, (v - .5) * Hc, Math.sin(v * turns * TAU) * Rc); }
        for (const y of [Hc / 2 + 2, -Hc / 2 - 2]) { arcP(Q, 0, 0, Rp * 1.25, y, 72); arcP(Q, 0, 0, Rp * .95, y, 72); }
        g.add(KL(P, .5, col.clone().lerp(new THREE.Color(1, .78, .45), .55)), KL(Q, .5)); }, .25);
      addPart(-1.5, Rp * 2.3, '散热屏', '上下文占用 ' + Math.round(ctxAvg * 100) + '%', g => { const P = [];
        arcP(P, 0, 0, Rp * 2.3, 0, 128); arcP(P, 0, 0, Rp * 2.2, 0, 128); arcP(P, 0, 0, Rp * .7, 0, 48); arcP(P, 0, 0, Rp * .62, 0, 48);
        for (let i = 0; i < 36; i++) { const a = i / 36 * TAU, b = a + .045; radP(P, a, Rp * 1.0, Rp * 1.95); radP(P, b, Rp * 1.0, Rp * 1.95);
          P.push(Math.cos(a) * Rp, 0, Math.sin(a) * Rp, Math.cos(b) * Rp, 0, Math.sin(b) * Rp, Math.cos(a) * Rp * 1.95, 0, Math.sin(a) * Rp * 1.95, Math.cos(b) * Rp * 1.95, 0, Math.sin(b) * Rp * 1.95); }
        g.add(KL(P, .4)); }, .08);
      addPart(-2.75, Rp * 2.5, '接口底座', h.gw ? '已接入记忆网关' : '未接入记忆网关', g => { const P = [], B = [];
        arcP(P, 0, 0, Rp * 2.1, 0, 128); arcP(P, 0, 0, Rp * .5, 0, 48); wall(P, Rp * 2.1, 9, 24);
        for (let i = 0; i < 4; i++) { const a = i / 4 * TAU + Math.PI / 4, c = polar(a, Rp * 2.5), da = Math.asin(.28 / 2.5);
          arcP(P, c.x, c.z, Rp * .28, 0, 24, a - Math.PI / 2, a + Math.PI / 2); radP(P, a - da, Rp * 2.08, Rp * 2.5); radP(P, a + da, Rp * 2.08, Rp * 2.5); arcP(B, c.x, c.z, Rp * .1, 0, 16); }
        g.add(KL(P, .5), KL(B, .9)); });
      // 主轴：两根竖线 + 上下延长的点划线（工程图的中心线），按单位高度建，每帧拉伸
      const shaft = new THREE.Group(); kit.add(shaft);
      { const P = []; for (const x of [-Rp * .12, Rp * .12]) P.push(x, 0, 0, x, 1, 0); for (const z of [-Rp * .12, Rp * .12]) P.push(0, 0, z, 0, 1, z); shaft.add(KL(P, .55)); }
      const cline = new THREE.Group(); kit.add(cline);
      { const P = []; for (let y = 0; y < 1; y += .05) P.push(0, y, 0, 0, y + .03, 0); cline.add(KL(P, .35)); }
      const kitTop = capL;
      const axisFx = new THREE.Group(); tilt.add(axisFx); axisFx.visible = false;
      const axisDots = Array.from({ length: 16 }, () => sprite(GLOW, col.clone().lerp(WHITE, .5), 0, 9, axisFx));
      const scanM = new THREE.MeshBasicMaterial({ color: col.clone().lerp(WHITE, .3), transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide });
      const scan = new THREE.Mesh(new THREE.RingGeometry(1, 1.008, 128, 1), scanM); scan.rotation.x = -Math.PI / 2; axisFx.add(scan);
      const scanGlow = new THREE.Mesh(new THREE.RingGeometry(.9, 1, 96, 1), new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
      scanGlow.rotation.x = -Math.PI / 2; axisFx.add(scanGlow);
      layerInfoRef.push(...kitParts); planets.push({ kit, kmats, spinParts, shaft, cline, kitTop, piv, orbA: 0, axisFx, axisDots, scan, scanGlow, h, pg, tilt, tx0: tilt.rotation.x, tz0: tilt.rotation.z, spin, rotor, stator, guide, gm, reactor, rring, hud, glow, haze, glint, Rp, live, orbits, layerInfo, keys: [key, ...mine.map(o => keyOf.get(o.id))],
        w0: TAU / 170 * (h.a.running ? 1.3 : 1), ph: hashf(h.id, 40) * TAU, spinA: 0, rotA: hashf(h.id, 41) * TAU, act: 0, ex: 0, exT: 0, g: 0, gt: 0, kick: 0, gph: hashf(h.id, 77) * 20 });
      { const p0 = planets[planets.length - 1], q = prevP.get(h.id);
        if (q) { Object.assign(p0, { spinA: q.spinA, rotA: q.rotA, act: q.act, g: q.g, ex: q.ex, exT: q.exT, kick: q.kick === 1 ? .99 : q.kick, _last: q._last }); piv.userData.wp = q.piv.userData.wp; } }
      if (ART) { const p0 = planets[planets.length - 1]; p0.art = sprite(ART_NODE, col.clone().lerp(WHITE, .22).multiplyScalar(1.6), Math.max(.8, Math.min(1, live)), Rp * 4.2, pg); p0.beam = artBeams(piv, h, A, col.clone().lerp(new THREE.Color(.74, .88, 1), .3), live, Rp); }
      // 主干管线：行星 → 太阳（沿途零星神经元 + 接头光点），颜色往太阳过渡成白；这个 agent 的请求没走记忆网关就不画
      if (!h.gw) continue;
      const tp = filament(r, A.clone().add(polar(h.ang + Math.PI, Rp * 1.05)), polar(h.ang, SUN_R * 1.1, 0), 6, .07), tcv = curveOf(tp);
      const pk0 = piv.children.length;
      const TN = neuronSet(); sow(TN, r, tp, u => col.clone().lerp(ICE, u * u), live * .6, act * .5, key, { twig: .04, fuzz: 2, every: 2, per: 1 }); TN.build(piv, NEU, NLINE);
      trunkCurve.set(h.id, tcv); planets[planets.length - 1].trunkPiv = piv;
      piv.add(new THREE.Mesh(tag(new THREE.TubeGeometry(tcv, 72, 2, 6, false), { aLen: tcv.getLength(), aSeed: hashf(h.id), aColor: col.clone().lerp(WHITE, .15).toArray(), aDuty: .45, aKey: key }), trunkMat));
      const jP = [], jC = [], jS = [], jPh = [];
      for (let u = .12; u < .95; u += .2) { const p = tcv.getPointAt(u); jP.push(p.x, p.y, p.z); const jc = col.clone().lerp(WHITE, .5).multiplyScalar(.9 * live); jC.push(jc.r, jc.g, jc.b); jS.push(13); jPh.push(r()); }
      const jp = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [jP, 3], aColor: [jC, 3], aSize: [jS, 1], aPhase: [jPh, 1] }), PTS); jp.frustumCulled = false; piv.add(jp);
      if (ART) for (const o of piv.children.slice(pk0)) o.visible = false;
    }
    // 尘埃：太阳和行星之间稀稀拉拉的暗神经元，颜色随最近的行星
    {
      const r = rng(.71);
      for (let i = 0; i < 1500; i++) {
        const a = r() * TAU, Rr = 110 + Math.sqrt(r()) * 500, p = polar(a, Rr, gauss(r) * 22);
        let best = null, bd = 1e9; for (const h of w.hubs) { const dd = (h.x - p.x) ** 2 + (h.z - p.z) ** 2; if (dd < bd) { bd = dd; best = h; } }
        const near = best ? Math.exp(-bd / 20000) : 0, col = best ? new THREE.Color(best.col).lerp(ICE, .5 - near * .4) : ICE.clone();
        WN.add(p, col.multiplyScalar(.05 + near * .15 + Math.pow(r(), 3) * .08), 2.4 + r() * 1.8, .002, best ? keyOf.get(best.id) : -1, r);
      }
    }
    WN.build(dyn, NEU, NLINE);   // 尘埃不动
    if (geosT.length) orbitG.add(new THREE.Mesh(mergeGeometries(geosT), trunkMat));
    if (geosL.length) orbitG.add(new THREE.Mesh(mergeGeometries(geosL), linkMat));
    if (JP.length) { const jp = new THREE.Points(attrs(new THREE.BufferGeometry(), { position: [JP, 3], aColor: [JC, 3], aSize: [JS, 1], aPhase: [JPH, 1] }), PTS); jp.frustumCulled = false; orbitG.add(jp); }
    // 协作弧线（两颗卫星动了同一个文件 / 同一个项目）：卫星会动，弧线每帧跟着重算
    dynLines = [];
    const rels = w.rels.map(rl => ({ a: rl.A, b: rl.B, ref: rl, col: rl.kind === 'file' ? [.45, .9, 1] : [.6, .66, 1], duty: rl.cross ? .22 : .12, key: keyOf.get('rel:' + rl.a + '|' + rl.b), lift: 30 }));
    if (rels.length) dynLines.push(makeDynLines(rels, relMat));
    for (const h of w.hubs) h.ang0 = h.ang;
    buildRing(); drawSectorBand();
    buildChannels();
    reticle = sprite(TX.reticle, WHITE, 0, 26, dyn);
    lastFocus = '§'; applyFocus(null, null);
    if (exId) { const id = exId, pl = planets.find(x => x.h.id === id); if (id === 'core' || pl) { setExplode(id); if (pl) pl.ex = 1; } else { setExplode(null); focusId = null; } }   // 数据刷新重建时保持拆解状态
    if (hiTex) { const d = hiTex.image.data; for (const p of planets) { if (p.ex > 1e-4) { const v = Math.round(p.ex * 255); for (const k of p.keys) d[k * 4 + 2] = v; } d[keyOf.get(p.h.id) * 4 + 1] = Math.round(p.g * 255); } hiTex.needsUpdate = true; }   // 接着的拆解量 / 高亮写回新的高亮表
  }
  // 一组会跟着卫星动的弧线：每条 24 段，每帧按两端当前位置重算控制点
  function makeDynLines(items, mat) {
    const SEG = 24, n = items.length, P = new Float32Array(n * SEG * 6), U = [], L = [], S = [], C = [], D = [], K = [];
    items.forEach((it, i) => { it.curve = new THREE.QuadraticBezierCurve3(new V(), new V(), new V()); if (it.ref) it.ref._curve = it.curve;
      for (let s = 0; s < SEG; s++) for (const e of [s, s + 1]) { U.push(e / SEG); L.push(300); S.push(hashf(String(i), 3)); C.push(...it.col); D.push(it.duty); K.push(it.key); } });
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(P, 3));
    attrs(g, { aU: [U, 1], aLen: [L, 1], aSeed: [S, 1], aColor: [C, 3], aDuty: [D, 1], aKey: [K, 1] });
    const mesh = new THREE.LineSegments(g, mat); mesh.frustumCulled = false; dyn.add(mesh);
    return { items, mesh, SEG };
  }
  const pa = new V();
  function updateDynLines() {
    for (const dl of dynLines) {
      const arr = dl.mesh.geometry.attributes.position.array; let q = 0;
      for (const it of dl.items) {
        const c = it.curve; c.v0.set(it.a.x, it.a.y || 0, it.a.z); c.v2.set(it.b.x, it.b.y || 0, it.b.z);
        const d = c.v0.distanceTo(c.v2); c.v1.copy(c.v0).add(c.v2).multiplyScalar(.5); c.v1.y += it.lift + d * .22;
        for (let s = 0; s < dl.SEG; s++) for (const e of [s, s + 1]) { c.getPoint(e / dl.SEG, pa); arr[q++] = pa.x; arr[q++] = pa.y; arr[q++] = pa.z; }
      }
      dl.mesh.geometry.attributes.position.needsUpdate = true;
    }
  }

  /* ---------- 外圈派单环：每个 agent 一个扇区（扇区宽度跟它在轨道上占的角度一致），每格 = 它的一段对话 ---------- */
  const SLOT = TAU / RING.slots;
  function buildRing() {
    const hubs = W.hubs, N = hubs.length; if (!N) return;
    const P = [], C = [], idx = [], BP = [], BC = [], AA = [], AL = [], AK = [];
    const bseg = (a, b, c) => { BP.push(a.x, a.y, a.z, b.x, b.y, b.z); BC.push(c.r, c.g, c.b, c.r, c.g, c.b); };
    const norm = a => { while (a < 0) a += TAU; while (a >= TAU) a -= TAU; return a; };
    hubs.forEach((h, i) => {
      const prev = hubs[(i - 1 + N) % N], next = hubs[(i + 1) % N];
      const a0 = N === 1 ? h.ang - Math.PI : h.ang - norm(h.ang - prev.ang) / 2, a1 = N === 1 ? h.ang + Math.PI : h.ang + norm(next.ang - h.ang) / 2;
      const per = Math.max(1, Math.floor((a1 - a0) / SLOT) - 1), s0 = h.ang - per * SLOT / 2;
      const col = new THREE.Color(h.col), list = W.sess.filter(o => o.hub === h);
      for (let k = 0; k < per; k++) {
        const a = s0 + (k + .5) * SLOT, o = list[k];
        const st = o && o.s.state, lit = o ? Math.max(1, Math.min(RING.bars, Math.round(Math.log2(1 + (o.s.tool_calls || 0)) * .62) + 1)) : 0;
        const b = (!o ? 0 : st === 'running' ? .95 : st === 'active' ? .8 : st === 'idle' ? .5 : .3) * (ART ? 1.4 : 1), accent = o && (st === 'running' || st === 'active');
        const start = C.length / 3;
        for (let j = 0; j < RING.bars; j++) {
          const R = RING.bar0 + j * RING.barStep, half = SLOT * .31, T = 2;
          const c0 = Math.cos(a - half), sn0 = Math.sin(a - half), c1 = Math.cos(a + half), sn1 = Math.sin(a + half), v = P.length / 3;
          P.push(c0 * (R - T), 0, sn0 * (R - T), c1 * (R - T), 0, sn1 * (R - T), c1 * (R + T), 0, sn1 * (R + T), c0 * (R + T), 0, sn0 * (R + T));
          idx.push(v, v + 1, v + 2, v, v + 2, v + 3);
          const on = j < lit, top = on && j === lit - 1 && accent;
          const c = top ? col.clone().multiplyScalar(1.1) : on ? new THREE.Color(b * .82, b * .94, b * 1.04) : new THREE.Color(.035, .05, .065);
          for (let q = 0; q < 4; q++) { C.push(c.r, c.g, c.b); AA.push(a); AL.push(top && st === 'running' ? 1 : 0); AK.push(keyOf.get(h.id)); }
        }
        if (o) { slotRange.set(o.id, [start, C.length / 3]); o._slot = a; }
      }
      for (const o of list.slice(per)) o._slot = null;
      sectors.push({ id: h.id, h, a0: s0, a1: s0 + per * SLOT, mid: h.ang, n: list.length, shown: Math.min(per, list.length) });
      const lv = h.a.running ? .9 : h.a.sessions ? .5 : .22, cc = col.clone().multiplyScalar(lv), Rb = RING.bracket;
      const g0 = s0 + SLOT * .2, g1 = s0 + per * SLOT - SLOT * .2, n = 48;
      for (let q = 0; q < n; q++) bseg(polar(g0 + (g1 - g0) * q / n, Rb), polar(g0 + (g1 - g0) * (q + 1) / n, Rb), cc);
      for (const e of [g0, g1]) bseg(polar(e, Rb - 6), polar(e, Rb + 4), cc);
      for (let q = 0; q < 8; q++) for (const dr of [2.5, 4.5]) bseg(polar(g0 + (g1 - g0) * .16 * q / 8, Rb + dr), polar(g0 + (g1 - g0) * .16 * (q + 1) / 8, Rb + dr), cc.clone().multiplyScalar(1.3));
    });
    slotGeo = attrs(new THREE.BufferGeometry(), { position: [P, 3], aColor: [C, 3], aAng: [AA, 1], aLive: [AL, 1], aKey: [AK, 1] }); slotGeo.setIndex(idx);
    slotBase = Float32Array.from(C);
    const bars = new THREE.Mesh(slotGeo, RINGM);
    bars.position.y = .5; bars.frustumCulled = false; dyn.add(bars);
    dyn.add(new THREE.LineSegments(attrs(new THREE.BufferGeometry(), { position: [BP, 3], color: [BC, 3] }), new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false })));
  }

  // 用户自己连的通信链路：卫星之间的亮弧（跟着卫星动）
  function setChannels(list) { CH = list || []; if (W) buildChannels(); }
  function buildChannels() {
    if (chanObj) { dyn.remove(chanObj.mesh); chanObj.mesh.geometry.dispose(); dynLines = dynLines.filter(d => d !== chanObj); chanObj = null; }
    if (!W) return;
    const items = CH.map(c => { const A = W.byKey.get(c.a), B = W.byKey.get(c.b); return A && B ? { a: A, b: B, ref: c, col: [.8, .96, 1], duty: .5, key: -1, lift: 60 } : null; }).filter(Boolean);
    if (items.length) { chanObj = makeDynLines(items, chanMat); dynLines.push(chanObj); }
  }

  /* ---------- 干活 / 协作：流星沿管线飞，身后的管线被点亮再慢慢衰减 ---------- */
  // kind：prompt（行星 → 卫星）、reply（卫星 → 行星）、tool（卫星闪一圈）、memory（卫星 → 行星 → 太阳）、collab / message（沿关联或链路从 a 到 b）
  const TAIL = 16;
  let ripI = 0, flyV = 0, sunKick = 0;
  const nodeFlash = new Map();
  const beams = [];
  function ringHit(o, strength) {
    if (o._slot == null) return;
    const r = RINGM.uniforms.uRip.value[ripI++ % 8]; r.set(o._slot, performance.now() / 1000, strength, 0);
    flyV = Math.min(.5, flyV + strength * .12);
    const rm = RING.bar0 + RING.barStep * (RING.bars - 1) / 2, A = new V(o.x, o.y || 0, o.z), B = polar(o._slot, rm, 1), c = new THREE.LineCurve3(A, B);
    const m = new THREE.Mesh(tag(new THREE.TubeGeometry(c, 24, .9, 5, false), {}), trailMaterial(new THREE.Color(o.col).lerp(WHITE, .45).multiplyScalar(1.3)));
    m.material.uniforms.uLen.value = c.getLength(); m.frustumCulled = false; dyn.add(m); beams.push({ m, t0: performance.now() });
  }
  function launch(legs, col, size, done) {           // 沿几段曲线放一颗流星（头 + 尾巴 + 经过处的余辉）
    const head = sprite(GLOW, col, 1, size, dyn), tc = [], ts = [], tph = [];
    for (let i = 0; i < TAIL; i++) { const f = Math.pow(1 - i / TAIL, 1.6) * .85; tc.push(col.r * f, col.g * f, col.b * f); ts.push(10 * (1 - i / TAIL) + 3); tph.push(0); }
    const tg = new THREE.BufferGeometry(); tg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(TAIL * 3), 3)); attrs(tg, { aColor: [tc, 3], aSize: [ts, 1], aPhase: [tph, 1] });
    const tail = new THREE.Points(tg, PTS); tail.frustumCulled = false; dyn.add(tail);
    let s0 = 0; for (const L of legs) { L.len = L.c.getLength(); L.start = s0; s0 += L.len; }
    pulses.push({ head, tail, legs, tot: s0, col, t0: performance.now(), dur: Math.max(800, s0 / .3), done });
  }
  // 整台 agent 动一下（演示用，没有会话的 agent 也有）：out = 从核心派活出来，否则 = 往核心交记忆
  function hubPulse(id, out) {
    const pl = planets.find(x => x.h.id === id); if (!pl) return;
    const now = performance.now(), h = pl.h, col = new THREE.Color(h.col).lerp(WHITE, .35).multiplyScalar(1.35);
    pl.act = Math.min(1.6, pl.act + .6); pl.kick = 1; gAct = Math.min(1.6, gAct + .12); sbFlash.set(id, 1);
    const sec = sectors.find(x => x.id === id), mid = sec ? sec.mid : (h.ang0 ?? h.ang);
    const bc = pl.beam || trunkCurve.get(id);
    if (bc) launch([{ c: bc, obj: pl.piv, rev: pl.beam ? !out : out, r: 2.2 }], col, 26, out ? null : () => { sunKick = Math.min(1, sunKick + .35); });
    const A = new V(h.x, 0, h.z), B = polar(mid, RING.inner - 6, 0), M = A.clone().lerp(B, .5); M.y += 70 + A.distanceTo(B) * .15;
    launch([{ c: new THREE.QuadraticBezierCurve3(A, M, B), obj: null, rev: false, r: 1.6 }], col, 20, () => { RINGM.uniforms.uRip.value[ripI++ % 8].set(mid, performance.now() / 1000, 1, 0); sbFlash.set(id, 1); });
  }
  function pulse(kind, a, b) {
    if (!W) return;
    if (kind === 'hub') { hubPulse(a, b === 'out'); return; }
    const now = performance.now(), o = W.byKey.get(a);
    const spinUp = (oo, k) => { const pl = oo && planets.find(x => x.h === oo.hub); if (pl) pl.act = Math.min(1.6, pl.act + k); };   // 来事件 = 这台发动机转快
    spinUp(o, kind === 'tool' ? .22 : .35); if (b) spinUp(W.byKey.get(b), .35); gAct = Math.min(1.6, gAct + (kind === 'memory' ? .4 : .18));
    if (o && kind !== 'collab' && kind !== 'message') { ringHit(o, kind === 'tool' ? .55 : kind === 'memory' ? 1.1 : .8); nodeFlash.set(o.id, 1); }
    if (kind === 'tool') { if (o) sparks.push({ o, t0: now, col: new THREE.Color(o.col).lerp(WHITE, .5) }); return; }
    const legs = [];
    const opl = o && planets.find(x => x.h === o.hub);
    if ((kind === 'prompt' || kind === 'reply') && o && o._legs) for (const L of kind === 'reply' ? o._legs.slice().reverse() : o._legs) legs.push({ ...L, pl: opl, rev: kind === 'reply', r: 1.6 });
    else if (kind === 'memory' && o && o._legs) { for (const L of o._legs.slice().reverse()) legs.push({ ...L, pl: opl, rev: true, r: 1.6 }); const tc = trunkCurve.get(o.hub.id); const tpl = planets.find(x => x.h.id === o.hub.id); if (tc) legs.push({ c: tc, obj: tpl ? tpl.piv : null, rev: false, r: 2.6 }); }
    else if (kind === 'collab' || kind === 'message') {
      const ch = CH.find(c => (c.a === a && c.b === b) || (c.a === b && c.b === a)) || W.rels.find(r => (r.a === a && r.b === b) || (r.a === b && r.b === a));
      if (ch && ch._curve) legs.push({ c: ch._curve, obj: null, rev: ch.a !== a, r: 1.4 });   // 曲线按 a → b 建的；从 b 端出发就倒着走
    }
    if (!legs.length) return;
    const col = kind === 'memory' ? new THREE.Color(1.3, 1.12, .82) : kind === 'message' ? new THREE.Color(1.2, 1.3, 1.4) : o ? new THREE.Color(o.col).lerp(WHITE, .45).multiplyScalar(1.25) : new THREE.Color(.8, 1.05, 1.4);
    const head = sprite(GLOW, col, 1, kind === 'message' ? 30 : 24, dyn);
    const tc = [], ts = [], tph = [];
    for (let i = 0; i < TAIL; i++) { const f = Math.pow(1 - i / TAIL, 1.6) * .85; tc.push(col.r * f, col.g * f, col.b * f); ts.push(10 * (1 - i / TAIL) + 3); tph.push(0); }
    const tg = new THREE.BufferGeometry(); tg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(TAIL * 3), 3));
    attrs(tg, { aColor: [tc, 3], aSize: [ts, 1], aPhase: [tph, 1] });
    const tail = new THREE.Points(tg, PTS); tail.frustumCulled = false; dyn.add(tail);
    let s0 = 0; for (const L of legs) { L.len = L.c.getLength(); L.start = s0; s0 += L.len; }
    pulses.push({ head, tail, legs, tot: s0, col, t0: now, dur: Math.max(800, s0 / .3), done: kind === 'prompt' ? () => pulse('tool', a) : kind === 'memory' && o && trunkCurve.has(o.hub.id) ? () => burst(1.1) : null });
  }
  function along(p, d, out) {                           // 沿多段曲线按总弧长取点（d：0 → tot），局部坐标的段换算成世界坐标
    for (let i = 0; i < p.legs.length; i++) { const L = p.legs[i]; if (d <= L.start + L.len || i === p.legs.length - 1) { const u = Math.max(0, Math.min(1, (d - L.start) / L.len)), uu = L.rev ? 1 - u : u; L.c.getPointAt(uu, out); if (L.pl) out.y += (L.l0 + (L.l1 - L.l0) * uu) * EXH * L.pl.ex; if (L.obj) L.obj.localToWorld(out); return out; } }
    return out;
  }
  function endPulse(p) { dyn.remove(p.head); dyn.remove(p.tail); p.head.material.dispose(); p.tail.geometry.dispose(); for (const L of p.legs) if (L.trail) { L.trail.parent && L.trail.parent.remove(L.trail); L.trail.geometry.dispose(); L.trail.material.dispose(); } }

  /* ---------- 聚焦 / 悬停：R 通道压暗无关的，G 通道给悬停 / 选中的行星提亮（每帧缓动） ---------- */
  let lastFocus = '§', hiDirty = false;
  function applyFocus(focus, hub) {
    if (!hiTex || !W) return;
    if (focus !== lastFocus && !(exId && exId !== 'core')) {
      lastFocus = focus; hiDirty = true;
      const keep = new Set();
      if (focus) { keep.add(focus); const o = W.byKey.get(focus); if (o) keep.add(o.hub.id); for (const r of W.rels) if (r.a === focus || r.b === focus) { keep.add(r.a); keep.add(r.b); keep.add('rel:' + r.a + '|' + r.b); } }
      const d = hiTex.image.data;
      for (const [id, k] of keyOf) d[k * 4] = !focus || keep.has(id) ? 255 : 40;
      if (slotGeo) {
        const c = slotGeo.attributes.aColor.array; c.set(slotBase);
        const rg = focus && slotRange.get(focus);
        if (rg) for (let v = rg[0]; v < rg[1]; v++) for (let q = 0; q < 3; q++) c[v * 3 + q] = Math.min(1.6, c[v * 3 + q] * 1.6 + .09);
        slotGeo.attributes.aColor.needsUpdate = true;
      }
      for (const p of planets) for (const ob of p.orbits) ob.ringM.opacity = .08;
      const fo = focus && W.byKey.get(focus); if (fo && fo._orbit) fo._orbit.ringM.opacity = .4;
    }
    const fo = focus && W.byKey.get(focus), fh = fo ? fo.hub.id : null;
    for (const p of planets) p.gt = (p.h.id === hub || p.h.id === fh) ? 1 : 0;
  }

  /* ---------- 代码飞轮：环外一圈文字带，按事件流把各 agent 最近执行的命令 / 改的文件排成一圈；有事件时转快 ---------- */
  const conduit = new THREE.Group(); scene.add(conduit);
  const CDR = 806, cdDash = new THREE.Group(), cdDash2 = new THREE.Group(); conduit.add(cdDash, cdDash2);
  {
    const P = [], ring = (R, n = 360) => { for (let i = 0; i < n; i++) { const a = i / n * TAU, b = (i + 1) / n * TAU; P.push(Math.cos(a) * R, 0, Math.sin(a) * R, Math.cos(b) * R, 0, Math.sin(b) * R); } };
    ring(CDR - 12); ring(CDR + 12);
    for (let i = 0; i < 180; i++) { const a = i / 180 * TAU, l = i % 15 ? 3 : 7; P.push(Math.cos(a) * (CDR - 12), 0, Math.sin(a) * (CDR - 12), Math.cos(a) * (CDR - 12 + l), 0, Math.sin(a) * (CDR - 12 + l)); }
    conduit.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)),
      new THREE.LineBasicMaterial({ color: 0x6fa8d8, transparent: true, opacity: .18, blending: THREE.AdditiveBlending, depthWrite: false })));
    const dash = (grp, R, n, len, op) => { const D = []; for (let i = 0; i < n; i++) { if (i % 7 === 3) continue; const a = i / n * TAU; for (let q = 0; q < 3; q++) { const u = a + len * q / 3, v = a + len * (q + 1) / 3; D.push(Math.cos(u) * R, 0, Math.sin(u) * R, Math.cos(v) * R, 0, Math.sin(v) * R); } }
      grp.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(D, 3)),
        new THREE.LineBasicMaterial({ color: 0x9fd4ff, transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false }))); };
    dash(cdDash, CDR - 4, 220, .011, .45); dash(cdDash2, CDR + 4, 140, .02, .25);
  }
  const cdPackets = Array.from({ length: 7 }, (_, i) => ({ s: sprite(GLOW, new THREE.Color(.6, .85, 1.15), .7, 16, conduit), a: i / 7 * TAU, w: (i % 2 ? -1 : 1) * (.18 + (i % 3) * .07) }));
  /* ---------- 边缘光效：缓慢旋转的装饰刻度环 + 沿环跑的流线灯 + 呼吸明暗；记忆沉淀（sunFlare）时整圈一起发光 ---------- */
  const edgeRings = [], edgeRunners = [];
  {
    const edgeFx = new THREE.Group(); scene.add(edgeFx);
    const seg = (P, A, a0, a1, R, y) => { P.push(Math.cos(a0) * R, y, Math.sin(a0) * R, Math.cos(a1) * R, y, Math.sin(a1) * R); A.push(a0, a1); };
    // 三道缓慢旋转的装饰刻度环（方向交错、转速不同，材质走 RFM 统一推进流光）
    const mkRing = (R, n, dsh, col, base, waves, sp) => { const P = [], A = [];
      for (let i = 0; i < n; i++) { if (dsh && i % dsh >= dsh / 2) continue; seg(P, A, i / n * TAU, (i + 1) / n * TAU, R, 0); }
      const m = ringFlowMaterial(col, base, waves); RFM.push(m);
      const l = new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)).setAttribute('aA', new THREE.Float32BufferAttribute(A, 1)), m);
      l.frustumCulled = false; const g = new THREE.Group(); g.add(l); edgeFx.add(g); edgeRings.push({ g, sp }); };
    mkRing(RING.outer + 8, 240, 4, 0x8fc8ff, .12, [[.6, .3, 0, .05], [.4, -.22, 2.2, .1]], .028);   // 外圈细刻度：慢正转 + 两道流光
    mkRing(RING.outer + 46, 160, 6, 0x9fe0ff, .1, [[.5, -.16, 1.3, .12]], -.018);                    // 中圈稀疏刻度：慢反转
    mkRing(CDR, 120, 8, 0x7fd8ff, .08, [[.35, .12, .7, .2]], .012);                                   // 飞轮内侧微光：极慢正转
    // 流线灯：沿外圈 / 飞轮跑的光点，明暗呼吸，记忆沉淀时一起变亮
    for (let i = 0; i < 14; i++) {
      const R = i < 8 ? RING.outer + 8 : CDR, w = (i % 2 ? -1 : 1) * (.14 + (i % 4) * .05);
      const s = sprite(GLOW, new THREE.Color(.52, .84, 1.12), .5, 13, edgeFx);
      edgeRunners.push({ s, a: i / 14 * TAU, w, R, ph: i * 1.6 });
    }
  }
  const BAND = { r0: RING.outer + 34, r1: RING.outer + 62 };
  const bandC = document.createElement('canvas'); bandC.width = 8192; bandC.height = 72;
  const bandTex = new THREE.CanvasTexture(bandC); bandTex.colorSpace = THREE.SRGBColorSpace; bandTex.wrapS = THREE.RepeatWrapping; bandTex.anisotropy = 8;
  const band = new THREE.Mesh(bandGeometry(BAND.r0, BAND.r1), new THREE.MeshBasicMaterial({ map: bandTex, transparent: true, opacity: .8, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
  band.position.y = .6; scene.add(band);
  let bandPhase = 0, feedSig = '';
  const artLayers = [], artBubbles = [], artCoreRings = [];
  let artStreak = null, artRays = null, artVortex = null, artRotor2 = null;
  if (ART) {
    const discT = artTex('/art/core-disc.jpg'), RI = 560;   // 核心环：贴图到机械舱段外沿（世界半径约 390），外面是深色空间、行星和外围环
    // 原画只留外面两圈当涡轮的外壳（舱段内沿慢转、机械舱段几乎不动）；半径 190 以内是程序画的能量涡轮，会转
    for (const [o, y, spin] of [[{ r0: .338, r1: .428, gain: 1.1 }, -11, .025], [{ r0: .428, r1: .70, gain: 1.02 }, -16, -.006]]) {
      const m = new THREE.Mesh(new THREE.PlaneGeometry(2 * RI, 2 * RI), artDiscMat(discT, o)); m.rotation.x = -Math.PI / 2; m.renderOrder = -6;
      const g = new THREE.Group(); g.position.y = y; g.add(m); scene.add(g); artLayers.push({ g, m, spin, rot: hashf(String(o.r0), 5) * TAU });
    }
    { // 能量环：只用发光的细线条——几道同心圈（有的是虚线），各自转，线上有亮光沿着圈跑；不加大光晕
      const seg = (P, A, a0, a1, R, y) => { P.push(Math.cos(a0) * R, y, Math.sin(a0) * R, Math.cos(a1) * R, y, Math.sin(a1) * R); A.push(a0, a1); };
      const mk = (fill, col, base, waves, sp) => { const P = [], A = []; fill(P, A); const m = ringFlowMaterial(col, base, waves); RFM.push(m);
        const l = new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)).setAttribute('aA', new THREE.Float32BufferAttribute(A, 1)), m);
        l.frustumCulled = false; const g = new THREE.Group(); g.add(l); scene.add(g); artCoreRings.push({ g, sp }); };
      const full = (R, y, n = 360) => (P, A) => { for (let i = 0; i < n; i++) seg(P, A, i / n * TAU, (i + 1) / n * TAU, R, y); };
      const dash = (R, y, n, on) => (P, A) => { for (let i = 0; i < n; i++) if (i % on) seg(P, A, i / n * TAU, (i + 1) / n * TAU, R, y); };
      const ticks = (R0, R1, y, n) => (P, A) => { for (let i = 0; i < n; i++) { const a = i / n * TAU; P.push(Math.cos(a) * R0, y, Math.sin(a) * R0, Math.cos(a) * R1, y, Math.sin(a) * R1); A.push(a, a); } };
      const CY = new THREE.Color(.45, .85, 1.5), CB = new THREE.Color(.4, .66, 1.3);
      mk(full(186, 3), CB, .4, [[1.3, .2, 0, .06], [1, .2, 3.1, .06]], .04);   // 涡轮外沿：两道亮光沿圈跑，光束从这里出发
      mk(ticks(192, 197, 3, 180), CY, .28, [[.8, -.25, 1, .4]], -.03);
    }
    { // 核心环和行星之间是深色空间：只留两道很淡的细圈
      const P = [], ring = (R, n = 360, dsh = 0) => { for (let i = 0; i < n; i++) { if (dsh && i % dsh >= dsh / 2) continue; const a = i / n * TAU, b = (i + 1) / n * TAU; P.push(Math.cos(a) * R, -6, Math.sin(a) * R, Math.cos(b) * R, -6, Math.sin(b) * R); } };
      ring(408); ring(448, 720, 6);
      const fl = new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(P, 3)), new THREE.LineBasicMaterial({ color: 0x5fa8ff, transparent: true, opacity: .14, blending: THREE.AdditiveBlending, depthWrite: false }));
      fl.renderOrder = -5; scene.add(fl);
    }
    {
      // 往核心里吸的光点：沿螺线从机械舱段内沿流进核心（位置全在着色器里按时间算）
      const n = 320, r0 = rng(.811), A0 = new Float32Array(n), PH = new Float32Array(n), SP = new Float32Array(n), SZ = new Float32Array(n), CL = new Float32Array(n * 3);
      for (let i = 0; i < n; i++) { A0[i] = r0() * TAU; PH[i] = r0(); SP[i] = .05 + r0() * .09; SZ[i] = 2.5 + r0() * 4.5; const warm = r0() < .4, b = .6 + r0() * .4; CL.set(warm ? [b, b * .82, b * .55] : [b * .55, b * .82, b], i * 3); }
      const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
      for (const [k, v, z] of [['aA0', A0, 1], ['aPh', PH, 1], ['aSp', SP, 1], ['aSz', SZ, 1], ['aCol', CL, 3]]) g.setAttribute(k, new THREE.BufferAttribute(v, z));
      artVortex = new THREE.Points(g, new THREE.ShaderMaterial({
        uniforms: { uTime: { value: 0 }, uScale: { value: 800 }, uK: { value: 1 } },
        vertexShader: `attribute float aA0, aPh, aSp, aSz; attribute vec3 aCol; uniform float uTime, uScale, uK; varying vec3 vC; varying float vA;
          void main(){ float life = fract(aPh + uTime * aSp * uK); float r = mix(370., 24., pow(life, .8)); float a = aA0 + life * 3.2 + 40. / (r + 30.);
            vec4 mv = modelViewMatrix * vec4(cos(a) * r, 4. + 6. * sin(aA0 * 7.), sin(a) * r, 1.); gl_Position = projectionMatrix * mv;
            vA = smoothstep(0., .12, life) * (1. - smoothstep(.88, 1., life)) * (.45 + .55 * life); vC = aCol; gl_PointSize = aSz * uScale / -mv.z; }`,
        fragmentShader: `varying vec3 vC; varying float vA; void main(){ float d = length(gl_PointCoord - .5) * 2.; gl_FragColor = vec4(vC * exp(-d * d * 4.) * vA, 1.); }`,
        transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
      }));
      artVortex.frustumCulled = false; scene.add(artVortex);
    }
    // （原来这里有几个漂着的玻璃泡，用户不要，已去掉）
    coreInner.material.color.set(1, .9, .7); coreHalo.material.color.set(1, .7, .38);
    // 中间的记忆网关 = 备份版的能量涡轮（定子 / 转子叶片 / 缓冲泡环 / 细环 / 收束环 / 点云环 / 神经星核），原画模式下常亮；
    // 再加一级反向转的小转子（叶片朝向相反），两级对转更像涡轮；最里面的细环换成金色
    coreT.fine.m.material.color.set(1.2, .9, .55); coreT.fine.m.material.opacity = .6;
    coreT.rotor.m.material.color.set(.62, .9, 1.3); coreT.stator.m.material.color.set(.5, .78, 1.15);
    artRotor2 = turbPlane(TT.rotor, 150, new THREE.Color(.55, .85, 1.25), .42, 0, -6); artRotor2.m.scale.x = -1;
    coreSpin.scale.setScalar(.55);
  }
  function fitArtBg() {                                // 背景按「铺满」裁切；左右栏把画面中心挪开了，横向多留一截
    const D = 30000, h = 2 * D * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)), w = h * camera.aspect * (1 + Math.abs(inset[0] - inset[1]) / Math.max(1, Wpx));
    artBg.position.set(0, 0, -D); artBg.scale.set(w * 1.02, h * 1.02, 1);
    const t = artBg.material.map, pa = w / h, ta = 16 / 9, k = .94; t.repeat.set(pa > ta ? k : k * pa / ta, pa > ta ? k * ta / pa : k);
    const az = Math.atan2(camera.position.x - controls.target.x, camera.position.z - controls.target.z), mx = (1 - t.repeat.x) / 2, my = (1 - t.repeat.y) / 2;
    t.offset.set(mx + Math.sin(az) * mx * .9, my);
  }
  const KCN = { prompt: '提问', reply: '回复', tool: '执行', memory: '记忆' };
  function setFeed(evs) {
    const list = (evs || []).filter(e => e.kind !== 'reply').slice(0, 48), sig = list.map(e => e.at + e.kind).join('|');
    if (sig === feedSig) return; feedSig = sig;
    const x = bandC.getContext('2d'), Hc = bandC.height; x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, bandC.width, Hc);
    x.setTransform(.68, 0, 0, 1, 0, 0);                  // 带子按周长拉伸了约 1.5 倍，先横向压回去
    const colOf = id => { const h = W && W.hubs.find(q => q.a.id === id); return h ? h.col : '#9FB6D6'; };
    x.font = '600 30px Bahnschrift, "Cascadia Mono", Consolas, monospace'; x.textBaseline = 'middle';
    let px = 20; const maxX = bandC.width / .68 - 40, y = Hc / 2 + 2;
    const seg = (txt, col, al) => { x.globalAlpha = al; x.fillStyle = col; x.fillText(txt, px, y); px += x.measureText(txt).width; };
    for (let pass = 0; pass < 6 && list.length && px < maxX; pass++) for (const e of list) {
      if (px > maxX) break;
      const tm = new Date(e.at); seg((isNaN(tm) ? '' : tm.toTimeString().slice(0, 8)) + '  ', '#7F98BC', .75);
      seg(String(e.agent || '').toUpperCase() + ' ', colOf(e.agent), 1);
      seg((KCN[e.kind] || e.kind) + ' ', '#DCEBFF', .85);
      seg(String(e.text || '').replace(/\s+/g, ' ').slice(0, 96), '#B8CCE6', .8);
      seg('   ⟩⟩   ', '#4F6F96', .7);
    }
    if (!list.length) seg('等待本机 agent 的执行记录…', '#7F98BC', .6);
    x.globalAlpha = 1; bandTex.needsUpdate = true;
  }

  /* ---------- 镜头飞行（按时间 smootherstep，略微拱起）+ 爆炸视图：点核心 / agent 飞过去并沿轴拆开；再点合并；点空白 / Esc 合上飞回 ---------- */
  const smoother = u => u * u * u * (u * (u * 6 - 15) + 10);
  let fly = null, focusId = null, exId = null;
  function flyTo(pos, tgt, dur = 1500) {
    exitFree();
    fly = { t0: performance.now(), dur, p0: camera.position.clone(), q0: controls.target.clone(), p1: pos, q1: tgt };
    controls.autoRotate = false; intro = false; lastTouch = performance.now();
  }
  const isoHidden = [];
  function isolate(id) {                              // 单独界面：只留天球和这一台（核心就只留核心）
    for (const o of isoHidden) o.visible = true; isoHidden.length = 0;
    if (!id) return;
    const pl = planets.find(x => x.h.id === id), hide = o => { if (o.visible) { o.visible = false; isoHidden.push(o); } };
    for (const o of scene.children) if (!skyKids.has(o) && o !== dyn && !(id === 'core' && o === sun)) hide(o);
    for (const o of dyn.children) if (!(pl && o === orbitG)) hide(o);
    if (pl) { for (const o of orbitG.children) if (o !== pl.piv) hide(o); for (const o of pl.piv.children) if (o !== pl.pg) hide(o); }
  }
  function setExplode(id) {
    isolate(id);
    exId = id; cExT = id === 'core' ? 1 : 0; for (const p of planets) p.exT = p.h.id === id ? 1 : 0;
    // 拆开时只看这一台：别的行星、节点、连线压暗到很淡；合拢后按当前焦点重算
    if (hiTex && W) {
      const pl = planets.find(x => x.h.id === id), keep = new Set(pl ? pl.keys : []), d = hiTex.image.data;
      if (pl) for (const k of keyOf.values()) d[k * 4] = keep.has(k) ? 255 : 22; else lastFocus = '§';
      hiTex.needsUpdate = true;
    }
  }
  const CORE_EXH = 62;
  const AXO_FOV = 14, AXO_K = Math.tan(THREE.MathUtils.degToRad(18)) / Math.tan(THREE.MathUtils.degToRad(AXO_FOV / 2));
  function viewOf(id, exploded) {
    const dir = camera.position.clone().sub(controls.target); dir.y = 0; if (dir.lengthSq() < 1) dir.set(0, 0, 1);
    const el = exploded ? .6155 : .62;   /* 35.26° = 等轴测仰角 */ dir.normalize().multiplyScalar(Math.cos(el)); dir.y = Math.sin(el);
    if (id === 'core') { const tgt = new V(0, exploded ? CORE_EXH * .2 : 0, 0); return [tgt.clone().addScaledVector(dir, exploded ? 1100 * AXO_K : 1050), tgt]; }
    const pl = planets.find(x => x.h.id === id); if (!pl) return null;
    const top = (pl.kitTop + .2) * EXH, bot = -2.9 * EXH, mid = exploded ? (top + bot) / 2 : 0;
    scene.updateMatrixWorld(); const tgt = (exploded ? pl.pg : pl.tilt).localToWorld(new V(0, mid, 0));
    const reach = pl.orbits.length ? pl.orbits[pl.orbits.length - 1].R + 30 : pl.Rp * 2.4;
    let dist = Math.max(300, (exploded ? Math.max(reach * 1.05, (top - bot) * .78) * AXO_K : reach) * 3.2);
    if (exploded) {                                    // 横向也要放得下：中间可用宽度里扣掉两栏标注，剩下的装零件
      const avail = Math.max(240, Wpx - inset[0] - inset[1]), labelPx = Math.min(avail * .55, 520), frac = (avail - labelPx) / avail;
      dist = Math.max(dist, reach * 1.1 / frac / (Math.tan(THREE.MathUtils.degToRad(AXO_FOV / 2)) * avail / Hpx));
    }
    return [tgt.clone().addScaledVector(dir, dist), tgt];
  }
  function focus(kind, id) {
    const k = kind === 'core' ? 'core' : id;
    if (kind === 'core') { sunKick = 1; burst(1); } else { const pl = planets.find(x => x.h.id === id); if (!pl) return; pl.kick = 1; }
    setExplode(null); focusId = k; const v = viewOf(k, false); if (v) flyTo(v[0], v[1], 1500);
  }
  function toggleExplode() {                          // 在已经飞到的这台「发动机」上切换：拆开 ↔ 合拢
    if (!focusId) return; const on = exId !== focusId; setExplode(on ? focusId : null);
    const v = viewOf(focusId, on); if (v) flyTo(v[0], v[1], 900);
  }
  function unfocus() { if (!focusId && !fly && !exId) return false; setExplode(null); focusId = null; controls.autoRotate = false; flyTo(HOME.pos.clone(), HOME.target.clone(), 1600); return true; }
  controls.addEventListener('start', () => { fly = null; });
  // 爆炸视图的分层标注（每帧算屏幕位置，看板画引线和文字）
  const layerOut = [];
  const tq = new V(), tr = new V(), right = new V(), im = new THREE.Matrix4();
  const CORE_LAYERS = () => [
    { g: coreT.stator.g, lay: -2, R: 250, name: '定子 · 外圈', sub: (W ? W.hubs.length : 0) + ' 个 agent 接在这台发动机上' },
    { g: coreT.rotor.g, lay: -1, R: 212, name: '转子', sub: '转速 = 全局实时事件' },
    { g: coreSpin, lay: 0, R: 70, name: '神经核 · 记忆网关', sub: '记忆沉淀从这里放电' },
    { g: coreT.bubbles.g, lay: 1, R: 170, name: '缓冲环', sub: '进出网关的请求排队' },
    { g: plexus, lay: 2, R: 140, name: '星联网', sub: (W ? W.rels.length : 0) + ' 条跨会话关联' }];
  function computeLayers() {
    layerOut.length = 0; right.setFromMatrixColumn(camera.matrixWorld, 0);
    if (exId === 'core' && cEx > .05) {
      for (const L of CORE_LAYERS()) { tq.copy(right).setY(0).normalize().multiplyScalar(L.R); tq.y = L.g.position.y; const q = screen(tq.x, tq.y, tq.z, {}); tq.x = -tq.x; tq.z = -tq.z; const ql = screen(tq.x, tq.y, tq.z, {}); if (q.on) layerOut.push({ x: q.x, y: q.y, xl: ql.on ? ql.x : q.x, yl: ql.on ? ql.y : q.y, lay: L.lay, name: L.name, sub: L.sub, col: '#9FDCFF', a: cEx }); }
      return;
    }
    const pl = exId && planets.find(x => x.h.id === exId); if (!pl || pl.ex < .05) return;
    im.copy(pl.tilt.matrixWorld).invert(); tr.copy(right).transformDirection(im); tr.y = 0; if (tr.lengthSq() < 1e-6) tr.set(1, 0, 0); tr.normalize();
    for (const L of pl.layerInfo) {
      const ly = (L.lay === 0.001 ? 0 : L.lay) * EXH * pl.ex + (L.lay === 0.001 ? -10 : 0);
      tq.copy(tr).multiplyScalar(L.R); tq.y = ly; pl.tilt.localToWorld(tq); const q = screen(tq.x, tq.y, tq.z, {});
      tq.copy(tr).multiplyScalar(-L.R); tq.y = ly; pl.tilt.localToWorld(tq); const ql = screen(tq.x, tq.y, tq.z, {});
      if (q.on) layerOut.push({ x: q.x, y: q.y, xl: ql.on ? ql.x : q.x, yl: ql.on ? ql.y : q.y, lay: L.lay, name: L.name, sub: L.sub, col: pl.h.col, a: pl.ex });
    }
  }

  /* ---------- 每帧 ---------- */
  let Wpx = 1, Hpx = 1, lastNow = 0, boostUntil = 0, inset = [0, 0];
  function offset() { camera.setViewOffset(Wpx, Hpx, -(inset[0] - inset[1]) / 2, 0, Wpx, Hpx); }   // 画面中心挪到左右两栏之间
  const v3 = new V(), v4 = new V(), tmp = new V();
  function screen(x, y, z, out) {
    v3.set(x, y, z).project(camera);
    if (v3.z > 1) { out.on = false; return out; }
    out.x = (v3.x + 1) / 2 * Wpx; out.y = (1 - v3.y) / 2 * Hpx; out.on = true;
    v4.set(x, y, z).applyMatrix4(camera.matrixWorldInverse);
    out.f = Hpx / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * Math.max(1, -v4.z));
    return out;
  }
  function render(now, st) {
    const t = now / 1000, dt = Math.min(.1, Math.max(0, (now - (lastNow || now)) / 1000)); lastNow = now;
    if (st.inset && (st.inset[0] !== inset[0] || st.inset[1] !== inset[1])) { inset = st.inset.slice(); offset(); }
    if (intro) { camera.position.lerp(HOME.pos, 1 - Math.exp(-2 * dt)); if (camera.position.distanceTo(HOME.pos) < 4) intro = false; }
    if (fly) { const u = Math.min(1, (now - fly.t0) / fly.dur), e = smoother(Math.max(0, u)); camera.position.lerpVectors(fly.p0, fly.p1, e); camera.position.y += Math.sin(Math.PI * e) * fly.p0.distanceTo(fly.p1) * .1; controls.target.lerpVectors(fly.q0, fly.q1, e); if (u >= 1) { fly = null; if (focusId) { controls.autoRotate = !exId; controls.autoRotateSpeed = .6; } } }
    { const ea = exId === 'core' ? cEx : exId ? (planets.find(x => x.h.id === exId) || { ex: 0 }).ex : 0, fv = 36 + (AXO_FOV - 36) * ea;   // 拆得越开镜头越窄
      if (Math.abs(camera.fov - fv) > .01) { camera.fov = fv; camera.updateProjectionMatrix(); } }
    // 外圈：能量波 / 扫描光的时间；代码飞轮基础转速 + 事件推一把后慢慢回落
    RINGM.uniforms.uTime.value = t; flyV *= Math.exp(-dt * .8); band.rotation.y = 0;
    for (let i = beams.length - 1; i >= 0; i--) { const bm = beams[i], u = (now - bm.t0) / 420; if (u > 2.4) { dyn.remove(bm.m); bm.m.geometry.dispose(); bm.m.material.dispose(); beams.splice(i, 1); continue; }
      bm.m.material.uniforms.uHead.value = u * 1.1; bm.m.material.uniforms.uFade.value = u < 1 ? 1 : 1 - (u - 1) / 1.4; }
    if (!freeCam) controls.update();
    if (ART) {
      if (artBg) fitArtBg();
      const busy = W && W.hubs.some(h => h.a.running);
      const kick = (1 + gAct * 2 + sunKick * 3) * spdK;
      for (const L of artLayers) { const u = L.m.material.uniforms; u.uTime.value = t; u.uPulse.value = busy ? 1 : .45; u.uB0.value = wave0; u.uBS.value = waveS; if (L.spin) { L.rot += dt * L.spin * kick; L.g.rotation.y = L.rot; } }
      for (const R of artCoreRings) R.g.rotation.y += dt * R.sp * kick;
      if (artRays) { artRays.material.rotation = t * .04 * spdK; artRays.material.opacity = (.32 + .06 * Math.sin(t * 2.1)) * (1 + sunFlare); }
      if (artVortex) { artVortex.material.uniforms.uTime.value = t; artVortex.material.uniforms.uScale.value = Hpx * .9; artVortex.material.uniforms.uK.value = Math.min(4, 1 + gAct * 1.5 + sunFlare); }
      for (const m of artBeamMats) m.uniforms.uTime.value = t;
      if (artRotor2) { artRotor2.g.rotation.y = -cRot * 1.45; artRotor2.m.material.opacity = .36 + Math.min(.3, gAct * .25); artRotor2.g.position.y = -6 - CORE_EXH * cEx * .5; }
      for (const L of artLayers) L.g.visible = !exId;   // 拆解 / 单独界面里收起外壳原画，不然会出现在背景里
      for (const b of artBubbles) b.s.position.set(b.p0.x + Math.sin(t * .11 + b.ph) * 26, b.p0.y + Math.sin(t * .17 + b.ph) * 18, b.p0.z + Math.cos(t * .09 + b.ph) * 26);
      if (artStreak) { artStreak.material.opacity = (.7 + .08 * Math.sin(t * 1.7)) * (1 - cEx); artStreak.visible = !exId || exId === 'core'; }
    }
    const boost = Math.max(0, Math.min(1, (boostUntil - now) / 900));
    for (const m of [branchMat, trunkMat, linkMat, relMat, chanMat]) m.uniforms.uTime.value = t;
    branchMat.uniforms.uBoost.value = boost; trunkMat.uniforms.uBoost.value = boost; relMat.uniforms.uBoost.value = boost * .8;
    NEU.uniforms.uTime.value = t; NEU.uniforms.uScale.value = Hpx * .9; NEU.uniforms.uFire.value = 1 + boost * 3;
    SATM.uniforms.uTime.value = t; SATM.uniforms.uScale.value = Hpx * .9; PTS.uniforms.uTime.value = t; PTS.uniforms.uScale.value = Hpx * .9; LEAFM.uniforms.uTime.value = t; LEAFM.uniforms.uScale.value = Hpx * .9;
    // 核心：神经星云慢慢转、内光呼吸；放电波由 burst() 触发（记忆沉淀进来 / 点中核心）
    sunFlare *= Math.exp(-dt * 1.6); sunKick *= Math.exp(-dt * 3); stepTeams(now);
    for (const k of cdPackets) { k.a += dt * k.w * spdK; k.s.position.set(Math.cos(k.a) * CDR, 0, Math.sin(k.a) * CDR); k.s.material.opacity = .45 + .35 * Math.sin(t * 3 + k.a * 5); }
    // 边缘光效：缓慢旋转（事件多转快）+ 流线灯沿环跑 + 呼吸明暗；记忆沉淀 sunFlare 时整圈提亮提速
    const edgeBoost = 1 + gAct * 1.2 + sunFlare * 1.1;
    for (const r of edgeRings) r.g.rotation.y += dt * r.sp * edgeBoost * spdK;
    for (const k of edgeRunners) { k.a += dt * k.w * edgeBoost * spdK; k.s.position.set(Math.cos(k.a) * k.R, 0, Math.sin(k.a) * k.R); k.s.material.opacity = (.3 + .22 * Math.sin(t * 1.7 + k.ph)) * (1 + sunFlare * 1.3); }
    coreSpin.rotation.y = t * .035; NEU.uniforms.uWave.value.set(wave0, waveS);
    { const u = coreNEU.uniforms; u.uTime.value = t; u.uScale.value = Hpx * .9; u.uWave.value.set(wave0, waveS * .5); u.uFire.value = 1; u.uGain.value = ART ? .75 : 1; coreLine.uniforms.uGain.value = ART ? .8 : 1; }
    // 核心涡轮：转子转速跟全局事件，缓冲泡环反向慢转；爆炸时各层按层号拉开
    gAct *= Math.exp(-dt * .3); cRot += dt * (.12 + gAct * 2.6 + sunKick * 3) * spdK; cBub -= dt * (.05 + gAct * .5) * spdK;
    coreT.rotor.g.rotation.y = cRot; coreT.bubbles.g.rotation.y = cBub; coreT.fine.g.rotation.y = -cRot * .4; coreT.stator.g.rotation.y = t * .01;
    coreT.rotor.m.material.opacity = (ART ? .62 : .45) + Math.min(.4, gAct * .3);
    cEx += (cExT - cEx) * (1 - Math.exp(-dt * 7));
    for (const L of Object.values(coreT)) L.g.position.y = L.y + L.lay * CORE_EXH * cEx;
    cage.forEach((g, i) => { g.position.y = g.userData.y * (1 + cEx * 1.6); g.rotation.y = t * (i % 2 ? -.12 : .16); });
    plexus.position.y = 2 * CORE_EXH * cEx; coreRings.forEach(g => { g.position.y = CORE_EXH * cEx * .9; });
    coreInner.material.opacity = (.46 + Math.sin(t * 1.3) * .05) * (1 + sunFlare * .9); coreInner.scale.setScalar(92 * (1 + sunFlare * .15 + sunKick * .2) * (ART ? .55 : 1));
    coreHalo.material.opacity = (.12 + Math.sin(t * .8) * .02) * (1 + sunFlare * 1.5) * (ART ? .12 : 1);
    coreRings[0].rotation.y = t * .25 * (1 + sunKick * 4); coreRings[1].rotation.y = -t * .18 * (1 + sunKick * 4);
    plexus.rotation.y = t * .04; plexus.userData.pm.uniforms.uTime.value = t; plexus.userData.pm.uniforms.uScale.value = Hpx * .9;
    applyFocus(st.focus, st.hub);
    // 行星：缓动的悬停 / 选中光效；卫星轨道转动；边缘偶尔一闪星光
    const d = hiTex && hiTex.image.data, ease = 1 - Math.exp(-6 * dt);
    for (const p of planets) {
      const g0 = p.g; p.g += (p.gt - p.g) * ease; if (Math.abs(p.g - g0) > 1e-3 && d) { d[keyOf.get(p.h.id) * 4 + 1] = Math.round(p.g * 255); hiDirty = true; }
      if (p.kick > .02) { if (p.kick === 1) pings.push({ o: { id: p.h.id, x: p.h.x, y: 0, z: p.h.z }, t0: now, big: true, sp: sprite(TX.ping, new THREE.Color(p.h.col).lerp(WHITE, .5), 0, 20, dyn) }); p.kick *= Math.exp(-dt * 3.2); } else p.kick = 0;
      const sp = 1 + p.g * 1.8, sc = 1 + p.g * .16 + Math.sin(Math.min(1, 1 - p.kick) * Math.PI) * p.kick * .5, sz = p.Rp * 256 / HR * sc;
      for (const s of Object.values(p.hud)) { s.scale.setScalar(sz); s.visible = !ART && p.ex < .3; }
      if (p.art) { p.art.visible = p.ex < .3; p.art.scale.setScalar(p.Rp * 4.2 * sc); p.art.material.rotation = t * .1 * (p.gph % 2 > 1 ? 1 : -1) * spdK; }
      if (ART) { const ve = p.ex > .02; p.rotor.visible = p.stator.visible = ve; }
      p.hud.ticks.material.rotation = t * .06 * sp + p.gph; p.hud.dash.material.rotation = -t * .1 * sp + p.gph; p.hud.arcs.material.rotation = t * (p.h.a.running ? .5 : .22) * sp + p.gph;
      { const A2 = Math.min(1.4, Math.max(p.h.a.running ? .5 : 0, p.act)), pu = .5 + .5 * Math.sin(t * (2 + A2 * 6) + p.gph);
        p.reactor.material.opacity = (.45 + .2 * pu + A2 * .25) * Math.min(1, p.live) * (1 - .45 * p.ex); p.reactor.scale.setScalar(p.Rp * (.7 + .1 * pu + A2 * .2));
        p.rring.material.rotation += dt * (.6 + A2 * 3) * spdK; p.rring.material.opacity = (.35 + A2 * .4) * Math.min(1, p.live); p.rring.position.y = 0; }
      p.glow.material.opacity = .16 * p.live * (1 + p.g * 1.8); p.glow.scale.setScalar(p.Rp * 3.4 * (1 + p.g * .35));
      p.haze.material.opacity = .11 * p.live * (1 + p.g * 1.6) * (1 - .85 * p.ex) * (ART ? .08 : 1); p.glow.material.opacity *= (1 - .6 * p.ex) * (ART ? .45 : 1);
      const gl = Math.pow(Math.max(0, Math.sin(t * .9 + p.gph)), 40); p.glint.material.opacity = gl * .9; p.glint.material.rotation = t * .3;
      // 发动机：转速 = 状态底速 + 最近事件；爆炸量写进高亮表 B 通道（行星和它所有节点），转子 / 定子 / 轨道线直接挪位置
      p.act *= Math.exp(-dt * .35); const A = Math.max(p.h.a.running ? .5 : p.h.a.active ? .25 : 0, p.act);
      p.spinA += dt * p.w0 * (1 + A * 6) * spdK; p.spin.rotation.y = p.ph + p.spinA;
      p.rotA += dt * (.15 + A * 3.6) * spdK; p.rotor.rotation.y = p.rotA; p.rotor.children[0].material.opacity = (.32 + A * .3) * Math.max(.5, p.live) * (1 + p.g * .6);
      const ex0 = p.ex; p.ex += (p.exT - p.ex) * (1 - Math.exp(-dt * 7));
      if (Math.abs(p.ex - ex0) > 1e-4 && d) { const v = Math.round(p.ex * 255); for (const k of p.keys) d[k * 4 + 2] = v; hiDirty = true; }
      p.rotor.position.y = -EXH * p.ex; p.stator.position.y = -EXH * p.ex - 2;
      for (const ob of p.orbits) ob.ringL.position.y = ob.k * EXH * p.ex;
      p.tilt.rotation.x = p.tx0 * (1 - p.ex); p.tilt.rotation.z = p.tz0 * (1 - p.ex);   // 拆开时把轴扶正：各层竖直叠起来，侧面看得清
      p.guide.visible = p.ex > .02; if (p.guide.visible) { p.guide.scale.set(1, EXH * p.ex, 1); p.gm.opacity = (.28 + .12 * Math.sin(t * 2.2 + p.gph)) * p.ex; }
      p.kit.visible = p.ex > .02;
      if (p.kit.visible) {
        for (const g of p.kit.children) if (g.userData.lay != null) g.position.y = g.userData.lay * EXH * p.ex;
        for (const m of p.kmats) m.opacity = m.userData.op * p.ex;
        for (const [g, sp] of p.spinParts) g.rotation.y += dt * sp * spdK;
        const y0 = -2.75 * EXH * p.ex, y1 = (p.kitTop + .05) * EXH * p.ex; p.shaft.position.y = y0; p.shaft.scale.set(1, Math.max(1, y1 - y0), 1);
        p.cline.position.y = y0 - 70; p.cline.scale.set(1, Math.max(1, y1 - y0 + 140), 1);
      }
      p.axisFx.visible = p.ex > .02;
      if (p.axisFx.visible) {
        const bot = -2.4 * EXH * p.ex, top = (Math.max(0, p.orbits.length - 1) + .6) * EXH * p.ex + Math.max(0, ...p.orbits.map(o => o.h || 0)), span = top - bot;
        p.axisDots.forEach((d, i) => { const u = (t * .22 + i / p.axisDots.length) % 1; d.position.set(0, bot + u * span, 0);   // 能量沿中轴往上走
          d.material.opacity = Math.sin(Math.PI * u) * .9 * p.ex; d.scale.setScalar(6 + 6 * Math.sin(Math.PI * u)); });
        const su = .5 - .5 * Math.cos(t * .55 + p.gph), sy = bot + su * span, R = p.Rp * 2.4 + 16 + Math.max(0, p.orbits.length - 1) * 30 + 22;   // 扫描环上下来回
        p.scan.position.y = p.scanGlow.position.y = sy; p.scan.scale.setScalar(R); p.scanGlow.scale.setScalar(R);
        p.scan.material.opacity = .3 * p.ex; p.scanGlow.material.opacity = 0;   // 扫描环只留一道细线
        p.rotA += dt * 1.8 * p.ex * spdK;                // 拆开时转子转得更明显
      }
    }
    if (st.focus && W && W.byKey.has(st.focus)) nodeFlash.set(st.focus, Math.max(nodeFlash.get(st.focus) || 0, .85));   // 悬停 / 选中的节点亮起来
    for (const [id, v] of nodeFlash) {                 // 节点被事件击中后的闪光，约 1 秒回落
      const k = keyOf.get(id), nv = v * Math.exp(-dt * 2.6); if (k == null || !d) { nodeFlash.delete(id); continue; }
      d[k * 4 + 1] = Math.round(Math.min(1, nv) * 255); hiDirty = true; if (nv < .01) { nodeFlash.delete(id); d[k * 4 + 1] = 0; } else nodeFlash.set(id, nv);
    }
    if (!exId) orbA += dt * TAU / 300 * spdK;   // 匀速公转：1× 时 5 分钟绕一圈，所有 agent 一起绕核心转；拆解时停住
    for (const p of planets) p.piv.rotation.y = -orbA;   // 不再叠加各自的快慢摆动（摆动和公转叠在一起，看起来走一下停一下）
    if (hiDirty && hiTex) { hiTex.needsUpdate = true; hiDirty = false; }
    scene.updateMatrixWorld();
    for (const p of planets) {
      p.pg.getWorldPosition(tmp); p.h.x = tmp.x; p.h.z = tmp.z; p.h.ang = Math.atan2(tmp.z, tmp.x);
      if (focusId === p.h.id && p._last) {           // 看着某颗行星时镜头跟着它公转
        v4.copy(tmp).sub(p._last); camera.position.add(v4); controls.target.add(v4);
        if (fly) { fly.p1.add(v4); fly.q1.add(v4); }
      }
      p._last = (p._last || new V()).copy(tmp);
    }
    if (W) {
      const exOf = id => { const pl = planets.find(x => x.h.id === id); return pl ? pl.ex : 0; };
      for (const o of W.sess) { const e = o._planet ? exOf(o._planet) : 0; if (o._grp) { tmp.copy(o._loc); tmp.y += (o._lay || 0) * EXH * e; tmp.applyMatrix4(o._grp.matrixWorld); o.x = tmp.x; o.y = tmp.y; o.z = tmp.z; }
        for (const lf of o.leaves) if (lf._grp) { tmp.copy(lf._loc); tmp.y += (lf._lay || 0) * EXH * e; tmp.applyMatrix4(lf._grp.matrixWorld); lf.x = tmp.x; lf.y = tmp.y; lf.z = tmp.z; } }
      updateDynLines();
      // 选中的卫星：瞄准环 + 每 1.6 秒一圈波纹
      const fo = st.focus && W.byKey.get(st.focus);
      if (reticle) { reticle.material.opacity = fo ? .9 : 0; if (fo) { reticle.position.set(fo.x, fo.y, fo.z); reticle.material.color.set(fo.col).lerp(WHITE, .4); reticle.material.rotation = t * .6; reticle.scale.setScalar(26 + Math.sin(t * 3) * 1.5); } }
      if (fo && (!pings.length || now - pings[pings.length - 1].t0 > 1600)) pings.push({ o: fo, t0: now, sp: sprite(TX.ping, new THREE.Color(fo.col).lerp(WHITE, .5), 0, 20, dyn) });
    }
    for (let i = pings.length - 1; i >= 0; i--) { const pg = pings[i], u = (now - pg.t0) / 1500; if (u >= 1 || (!pg.big && !W.byKey.has(pg.o.id))) { dyn.remove(pg.sp); pg.sp.material.dispose(); pings.splice(i, 1); continue; } pg.sp.position.set(pg.o.x, pg.o.y, pg.o.z); pg.sp.scale.setScalar(pg.big ? 60 + u * 260 : 18 + u * 60); pg.sp.material.opacity = (1 - u) * (pg.big ? .9 : .7); }
    // 流星：头 + 尾巴；经过的管线点亮后衰减；流星到站后再给 1.4 秒余辉
    for (let i = pulses.length - 1; i >= 0; i--) {
      const p = pulses[i], u = (now - p.t0) / p.dur, after = Math.max(0, u - 1) * p.dur / 1400;
      if (after >= 1) { endPulse(p); pulses.splice(i, 1); continue; }
      if (u >= 1 && p.done) { p.done(); p.done = null; }
      const e = u >= 1 ? 1 : u * u * (3 - 2 * u), dd = u >= 1 ? p.tot * (1 + (u - 1) * .6) : e * p.tot;
      if (u < 1) {
        along(p, dd, p.head.position); p.head.material.opacity = Math.min(1, u * 8, (1 - u) * 8);
        const arr = p.tail.geometry.attributes.position.array;
        for (let k = 0; k < TAIL; k++) { along(p, Math.max(0, dd - k * 4.5), tmp); arr[k * 3] = tmp.x; arr[k * 3 + 1] = tmp.y; arr[k * 3 + 2] = tmp.z; }
        p.tail.geometry.attributes.position.needsUpdate = true;
      } else { p.head.material.opacity = 0; p.tail.visible = false; }
      for (const L of p.legs) {
        if (!L.trail && dd > L.start) {                    // 流星进了这一段：沿这段管线建一根发光的余辉管
          L.trail = new THREE.Mesh(tag(new THREE.TubeGeometry(L.c, L.c.isLineCurve3 ? 8 : 48, L.r, 6, false), {}), trailMaterial(p.col.clone()));
          L.trail.material.uniforms.uLen.value = L.len; L.trail.material.uniforms.uRev.value = L.rev ? 1 : 0; L.trail.frustumCulled = false; (L.obj || dyn).add(L.trail);
          if (L.pl) { L.trail.material.uniforms.uL0.value = L.l0; L.trail.material.uniforms.uL1.value = L.l1; }
        }
        if (L.trail) { L.trail.material.uniforms.uHead.value = (dd - L.start) / L.len; L.trail.material.uniforms.uFade.value = 1 - after; if (L.pl) L.trail.material.uniforms.uEx.value = EXH * L.pl.ex; }
      }
    }
    for (let i = sparks.length - 1; i >= 0; i--) {
      const s = sparks[i], u = (now - s.t0) / 800;
      if (!s.sp) s.sp = sprite(TX.ping, s.col, 1, 16, dyn);
      if (u >= 1) { dyn.remove(s.sp); s.sp.material.dispose(); sparks.splice(i, 1); continue; }
      s.sp.position.set(s.o.x, s.o.y, s.o.z); s.sp.scale.setScalar(14 + u * 40); s.sp.material.opacity = (1 - u) * .95;
    }
    SKY.update(t, renderer.getPixelRatio());
    FARM.uniforms.uTime.value = t; FARM.uniforms.uPx.value = renderer.getPixelRatio();
    DUSTM.uniforms.uTime.value = t; DUSTM.uniforms.uScale.value = Hpx * .9;
    for (const m of RFM) m.uniforms.uTime.value = t;
    if (sbFlash.size) { for (const [k, v] of sbFlash) { const nv = v * Math.exp(-dt * 2.2); if (nv < .02) sbFlash.delete(k); else sbFlash.set(k, nv); } if (Math.floor(t * 20) !== drawSectorBand.f) { drawSectorBand.f = Math.floor(t * 20); drawSectorBand(t); } }
    if (W && W.hubs.some(h => h.a.running || h.a.active) && Math.floor(t * 4) !== drawSectorBand.k) { drawSectorBand.k = Math.floor(t * 4); drawSectorBand(t); }
    for (const n of NEB) n.sp.material.opacity = n.op * (.85 + .15 * Math.sin(t * .07 + n.ph));
    composer.render();
    computeLayers();
    // 屏幕坐标回填给二维叠加层
    if (W) {
      const q = o => (o._q = screen(o.x, o.y || 0, o.z, o._q || {}), o._q.on ? o._q : (o._q = null));
      W.core._q = screen(0, 0, 0, W.core._q || {}); W.core._R = Math.max(26, SUN_R * 1.3 * W.core._q.f);
      for (const p of planets) { const h = p.h; q(h); if (h._q) h._R = Math.max(14, p.Rp * 1.5 * h._q.f * (1 + p.g * .16)); }
      const rm = RING.bar0 + RING.barStep * (RING.bars - 1) / 2;
      for (const o of W.sess) {
        q(o); for (const lf of o.leaves) q(lf);
        if (o._slot != null) { o._rq = screen(Math.cos(o._slot) * rm, 0, Math.sin(o._slot) * rm, o._rq || {}); if (!o._rq.on) o._rq = null; } else o._rq = null;
      }
    }
  }
  function resize(w, h, dpr) {
    Wpx = w; Hpx = h; const pr = Math.min(dpr || 1, 1.75);
    renderer.setPixelRatio(pr); renderer.setSize(w, h, false); composer.setPixelRatio(pr); composer.setSize(w, h);
    fxaa.material.uniforms.resolution.value.set(1 / (w * pr), 1 / (h * pr));
    camera.aspect = w / h; offset(); camera.updateProjectionMatrix();
  }
  function demo(ms) { boostUntil = performance.now() + ms; }
  // 团队记忆环（恢复原来那一版）：最外一圈按团队分段，段里刻度 + 团队色块 + 名字 / 条数；
  // 记忆沉淀时从网关发一颗流星，经过来源 agent，落到对应团队那一段，按 L0~L4 不同形态（直达 / 卫星汇聚 / 扩散波 / 双环印记）
  const TEAM_PAL = ['#4DB8FF', '#F5C46E', '#5FE3C0', '#9C8CFF', '#FF8FB1', '#8FD8FF', '#E8A25C', '#B8E07A'];
  const teamRing = new THREE.Group(), teamEffects = new THREE.Group(); scene.add(teamRing, teamEffects);
  let teamSignature = '';
  const teamSegments = new Map(), teamDeposits = [], teamOut = [];
  const TEAM_RADIUS = 846;
  function releaseTeamObject(root) {
    root.traverse(o => {
      if (o.geometry && !o.isSprite) o.geometry.dispose();
      if (o.material) { if (o.material.map && o.material.map !== GLOW && !Object.values(TX).includes(o.material.map)) o.material.map.dispose(); o.material.dispose(); }
    });
    root.removeFromParent();
  }
  function setTeams(teams) {
    const unique = new Map();
    for (const team of Array.isArray(teams) ? teams : []) {
      if (!team || !['string', 'number'].includes(typeof team.id) || !String(team.id).trim()) continue;
      const id = String(team.id), count = Number(team.count);
      if (!Number.isFinite(count) || count < 0) continue;
      unique.set(id, { id, name: String(team.name || id), count: Math.floor(count), color: typeof team.color === 'string' && /^#[0-9a-f]{6}$/i.test(team.color) ? team.color : null });
    }
    const data = [...unique.values()].sort((a, b) => a.id.localeCompare(b.id));
    data.forEach((t, i) => { t.color ||= TEAM_PAL[i % TEAM_PAL.length]; });
    const signature = JSON.stringify(data);
    if (signature === teamSignature) return false;
    teamSignature = signature;
    for (const child of [...teamRing.children]) releaseTeamObject(child);
    teamSegments.clear(); teamOut.length = 0;
    const step = TAU / Math.max(1, data.length), gap = Math.min(.045, step * .14);
    data.forEach((team, i) => {
      const start = i * step + gap, length = step - gap * 2, angle = start + length / 2, tc = new THREE.Color(team.color);
      const group = new THREE.Group(); group.name = 'team:' + team.id; group.userData.team = team;
      const material = new THREE.LineBasicMaterial({ color: new THREE.Color('#9cbacb').lerp(tc, ART ? .45 : .85), transparent: true, opacity: ART ? .3 : .42, blending: THREE.AdditiveBlending, depthWrite: false });
      const vertices = [], add = (a, b) => vertices.push(a.x, a.y, a.z, b.x, b.y, b.z), steps = Math.max(8, Math.ceil(length * 120));
      for (const radius of [828, 829.5, 831, 863, 864.5, 866]) for (let k = 0; k < steps; k++) add(polar(start + length * k / steps, radius, 3), polar(start + length * (k + 1) / steps, radius, 3));
      const ticks = Math.max(2, Math.floor(length * 13));   // 稀疏的刻度：密了会糊成一整块色带
      for (let k = 0; k <= ticks; k++) { const a = start + length * k / ticks; add(polar(a, 840, 3), polar(a, 853, 3)); }
      for (const a of [start, start + length]) add(polar(a, 829, 3), polar(a, 865, 3));
      group.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3)), material));
      // 色块：这一段的底色（很淡），落地时一起亮
      const band = new THREE.Mesh(new THREE.RingGeometry(832, 862, Math.max(8, Math.ceil(length * 90)), 1, -(start + length), length),
        new THREE.MeshBasicMaterial({ color: tc, transparent: true, opacity: .08, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide }));
      band.rotation.x = -Math.PI / 2; band.position.y = 2; band.visible = false; group.add(band);
      const target = polar(angle, TEAM_RADIUS, 6);
      const marker = sprite(GLOW, tc, .45, 28, group); marker.position.copy(target);
      const canvas = document.createElement('canvas'), context = canvas.getContext('2d');
      if (context) {
        canvas.width = 512; canvas.height = 96;
        context.shadowColor = 'rgba(0,0,0,.9)'; context.shadowBlur = 8;
        context.font = '500 28px sans-serif'; context.textAlign = 'center'; context.fillStyle = '#d4ecf2';
        const label = team.name.length > 20 ? team.name.slice(0, 19) + '…' : team.name;
        context.fillText(label, 256, 35, 500); context.font = '22px monospace'; context.fillStyle = team.color;
        context.fillText(String(team.count), 256, 76);
        const texture = new THREE.CanvasTexture(canvas); texture.colorSpace = THREE.SRGBColorSpace;
        const text = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false }));
        text.scale.set(Math.min(130, 3600 / data.length), Math.min(130, 3600 / data.length) * 96 / 512);
        text.position.copy(polar(angle, 847, 14)); group.add(text);
      }
      teamRing.add(group); teamSegments.set(team.id, { team, material, band, marker, target, flash: -Infinity });
      teamOut.push({ id: team.id, name: team.name, count: team.count, a0: start, a1: start + length, mid: angle, col: team.color });
    });
    return true;
  }
  const MEMORY_STAGES = {
    L0: { label: '原话', color: '#80deef', duration: 1050, size: 28, turns: 0 },
    L1: { label: '记忆卡片', color: '#e8ca80', duration: 1450, size: 34, turns: 3 },
    L2: { label: '项目简报', color: '#99dfb2', duration: 1750, size: 42, turns: 1 },
    L3: { label: '岗位说明', color: '#dcacd7', duration: 2050, size: 48, turns: 2 },
    L4: { label: '长期准则', color: '#f0a66f', duration: 2350, size: 54, turns: 3 },
  };
  const NATIVE_CONFIGS = {
    L0: { label: '原始记录', color: '#8ed8ff', duration: 1100, size: 28, turns: 1 },
    L1: { label: '任务纪要', color: '#d6bb78', duration: 1500, size: 35, turns: 2 },
    L2: { label: '知识经验', color: '#83dba8', duration: 1800, size: 43, turns: 1 },
    L3: { label: '团队身份', color: '#caa0e6', duration: 2150, size: 49, turns: 2 },
    L4: { label: '长期准则', color: '#f3a16e', duration: 2450, size: 56, turns: 3 },
  };
  const memoryEvents = new Map(), MEMORY_EVENT_TTL = 15 * 60 * 1000;
  function memorySource(event) {
    const raw = event.agent ?? event.agent_id, id = typeof raw === 'object' && raw ? raw.agent_id ?? raw.id : raw;
    if (typeof id !== 'string' && typeof id !== 'number') return null;
    return planets.find(p => p.h.id === String(id) || p.h.a.id === String(id)) || null;
  }
  function launchMemory(segment, event, config, source, status) {
    const group = new THREE.Group(), color = new THREE.Color(config.color);
    group.userData = { stage: event.stage, namespace: event.namespace || 'knowledge', label: config.label, status, eventId: event.event_id };
    {
      const c = document.createElement('canvas'); c.width = 512; c.height = 80;
      const x = c.getContext('2d'); x.font = '600 30px sans-serif'; x.textAlign = 'center'; x.fillStyle = config.color; x.shadowColor = 'rgba(0,0,0,.9)'; x.shadowBlur = 8;
      x.fillText((event.demo ? '演示 · ' : '') + (event.namespace === 'native' ? '原生 ' : '') + event.stage + ' · ' + config.label + ' → ' + segment.team.name, 256, 48);
      const texture = new THREE.CanvasTexture(c); texture.colorSpace = THREE.SRGBColorSpace;
      const label = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false, opacity: .9 })); label.scale.set(150, 150 * 80 / 512); group.add(label); group.userData.labelSprite = label;
    }
    // 网关 → （来源 agent）→ 团队那一段
    const start = new V(0, 14, 0), end = segment.target.clone();
    scene.updateMatrixWorld();
    const identity = source ? source.pg.getWorldPosition(new V()).add(new V(0, 14, 0)) : null;
    const curve = identity ? new THREE.CatmullRomCurve3([start, identity, end], false, 'centripetal', .35)
      : new THREE.QuadraticBezierCurve3(start, start.clone().lerp(end, .5).add(new V(0, 100 + Number(event.stage.slice(1)) * 26, 0)), end);
    const geometry = new THREE.BufferGeometry().setFromPoints(curve.getPoints(96)); geometry.setDrawRange(0, 0);
    const line = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color, transparent: true, opacity: .75, blending: THREE.AdditiveBlending, depthWrite: false }));
    const head = sprite(GLOW, color.clone().lerp(WHITE, .65), .95, config.size, group); group.add(line);
    const meteorTail = Array.from({ length: 24 }, (_, j) => sprite(GLOW, color, 0, config.size * .75 * (1 - j / 24), group));
    const halo = sprite(TX.ping, color, .7, config.size * 1.6, group);
    const motes = Array.from({ length: Number(event.stage.slice(1)) + 1 }, () => sprite(GLOW, color, .7, 10, group));
    teamEffects.add(group);
    teamDeposits.push({ id: segment.team.id, t0: performance.now(), curve, group, line, head, halo, motes, meteorTail, config, status, landed: false });
    if (teamDeposits.length > 64) releaseTeamObject(teamDeposits.shift().group);
    if (source) source.act = Math.min(1.6, source.act + .45);
    gAct = Math.min(1.6, gAct + .22); burst(.2);
  }
  // 只回执是否接收；不改后端计数、不编造持久化结果
  function memoryStage(event) {
    const reject = reason => ({ accepted: false, reason });
    if (!event || typeof event !== 'object') return reject('invalid-event');
    if (event.history === true) return reject('history');
    const namespace = event.namespace ?? 'knowledge';
    if (!['knowledge', 'native'].includes(namespace)) return reject('invalid-namespace');
    const aliases = { l0_persisted: 'L0', classify: 'L1', l2_promote: 'L2', l3_promote: 'L3', l4_promote: 'L4', l1_updated: 'L1', l2_updated: 'L2', l3_updated: 'L3', l4_updated: 'L4' };
    const stage = aliases[event.stage] || String(event.stage ?? '').toUpperCase();
    const config = namespace === 'native' ? NATIVE_CONFIGS[stage] : MEMORY_STAGES[stage];
    if (!config) return reject('invalid-stage');
    if (!['string', 'number'].includes(typeof event.team_id) || !String(event.team_id).trim()) return reject('missing-team');
    const teamId = String(event.team_id), segment = teamSegments.get(teamId);
    if (!segment) return reject('unknown-team');
    if (!['string', 'number'].includes(typeof event.event_id) || !String(event.event_id).trim()) return reject('missing-event-id');
    const statuses = { pending: 'pending', queued: 'pending', started: 'pending', running: 'pending', processing: 'pending',
      success: 'success', succeeded: 'success', stored: 'success', persisted: 'success', completed: 'completed', failed: 'failed', error: 'failed', cancelled: 'failed' };
    const status = statuses[String(event.status ?? '').toLowerCase()];
    if (!status) return reject('invalid-status');
    const source = memorySource(event);
    if ((event.agent != null || event.agent_id != null) && !source) return reject('unknown-source');
    if (namespace === 'native' && ['classify', 'l2_promote', 'l3_promote', 'l4_promote'].includes(event.stage) && status === 'success') return reject('unproven-stage');
    const now = performance.now();
    for (const [old, at] of memoryEvents) if (now - at > MEMORY_EVENT_TTL) memoryEvents.delete(old);
    const identity = JSON.stringify([namespace, teamId, stage, String(event.event_id)]), key = identity + ':' + status;
    if (memoryEvents.has(key) || memoryEvents.has(identity + ':terminal')) return reject('duplicate');
    memoryEvents.set(key, now);
    if (status !== 'pending') {
      memoryEvents.set(identity + ':terminal', now);
      for (let i = teamDeposits.length - 1; i >= 0; i--) { const pr = teamDeposits[i];
        if (pr.id === teamId && pr.group.userData.namespace === namespace && pr.group.userData.stage === stage && String(pr.group.userData.eventId) === String(event.event_id)) { releaseTeamObject(pr.group); teamDeposits.splice(i, 1); } }
    }
    launchMemory(segment, { ...event, stage, namespace }, config, source, status);
    return { accepted: true, namespace, team_id: teamId, stage, event_id: String(event.event_id), status };
  }
  function stepTeams(now) {
    teamRing.visible = teamSegments.size > 0 && !(exId && exId !== 'core') && exId !== 'core';
    teamEffects.visible = teamRing.visible;
    for (let i = teamDeposits.length - 1; i >= 0; i--) {
      const d = teamDeposits[i], age = Math.max(0, now - d.t0), { config, status } = d, progress = Math.min(1, age / config.duration);
      const u = status === 'success' || status === 'completed' ? progress : Math.min(status === 'failed' ? .32 : .58, progress);
      if (!teamSegments.has(d.id) || age >= config.duration + 900) { releaseTeamObject(d.group); teamDeposits.splice(i, 1); continue; }
      d.head.position.copy(d.curve.getPoint(u));
      d.group.userData.labelSprite.position.copy(d.head.position).add(new V(0, 25, 0));
      d.line.geometry.setDrawRange(Math.max(0, Math.floor(u * 96) - 22), Math.min(23, Math.floor(u * 96) + 1));
      const fade = 1 - Math.max(0, age - config.duration) / 900, dim = status === 'failed' ? .3 : 1;
      d.line.material.opacity = (status === 'failed' ? .12 : .22) * fade;
      d.group.userData.labelSprite.material.opacity = .9 * fade * dim;
      d.meteorTail.forEach((tail, j) => { const tu = u - (j + 1) * .008; tail.visible = tu >= 0; if (tail.visible) tail.position.copy(d.curve.getPoint(tu)); tail.material.opacity = Math.pow(1 - j / d.meteorTail.length, 2) * .72 * fade * dim; });
      d.head.material.opacity = .95 * fade * dim;
      // L0 直达；L1 卫星汇聚；L2 扩散波；L3 双环印记
      d.halo.position.copy(d.head.position); d.halo.material.rotation = age / 650 * (config.turns || 1);
      d.halo.scale.setScalar(config.size * (d.group.userData.stage === 'L2' ? 1 + progress * 3 : 1.5)); d.halo.material.opacity = fade * (status === 'failed' ? .12 : .5);
      d.motes.forEach((m, j) => { const a = age / 350 * config.turns + j / d.motes.length * TAU, r = d.group.userData.stage === 'L1' ? 24 * (1 - progress) : d.group.userData.stage === 'L3' ? 20 : 7;
        m.position.copy(d.head.position).add(polar(a, r, Math.sin(a * 2) * r * .3)); m.material.opacity = fade * .65; });
      if (status !== 'pending' && status !== 'failed' && u === 1 && !d.landed) { d.landed = true; teamSegments.get(d.id).flash = now; }
    }
    for (const seg of teamSegments.values()) {
      const flash = Math.exp(-Math.max(0, now - seg.flash) / 420);
      seg.material.opacity = .32 + flash * .6; seg.band.material.opacity = .08 + flash * .35;
      seg.marker.material.opacity = .45 + flash * .5; seg.marker.scale.setScalar(28 + flash * 55);
    }
  }
  let spdK = 1;
  function setRotationSpeed(v) { spdK = Math.max(.01, Math.min(256, +v || 1)); return spdK; }
  function enterDetail(id) { if (!planets.some(x => x.h.id === id)) return false; if (focusId !== id) focus('hub', id); else if (exId !== id) toggleExplode(); return true; }
  function exitDetail() { return unfocus(); }
  function zoomAgent(id) { if (!planets.some(x => x.h.id === id)) return false; focus('hub', id); return true; }
  function zoomCore() { focus('core'); return true; }
  const VIEWS = { front: new V(0, 1900, 40), side: new V(0, 620, 1700), right: new V(1700, 620, 0) };
  function setView(v) { const p = VIEWS[v]; if (!p) return false; setExplode(null); focusId = null; flyTo(p.clone(), HOME.target.clone(), 1300); return true; }
  function resetView() { setExplode(null); focusId = null; flyTo(HOME.pos.clone(), HOME.target.clone(), 1400); controls.autoRotate = false; }
  function dispose() { controls.dispose(); renderer.dispose(); glc.remove(); }
  return { art: ART, setWorld, setChannels, setFeed, pulse, demo, render, resize, resetView, focus, unfocus, toggleExplode, dispose, controls, canvas: glc, RING,
    project: (x, y, z) => screen(x, y, z, {}), get sectors() { return sectors; }, get focused() { return focusId; }, get exploded() { return exId; }, get layers() { return layerOut; },
    setRotationSpeed, enterDetail, exitDetail, zoomAgent, zoomCore, setView, setActive() {}, setTeams, stopDemo() {},
    memoryStage, get teamSectors() { return teamOut; }, TEAM_R: TEAM_RADIUS, get rotationSpeed() { return spdK; }, get detailHub() { return exId && exId !== 'core' ? exId : null; },
    get frameSpinAngle() { return 0; }, get motionTime() { return performance.now(); } };
}
