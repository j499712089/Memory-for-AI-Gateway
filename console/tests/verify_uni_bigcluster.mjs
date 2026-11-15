// 大簇（几千～上万颗记忆）不该把页面卡死：连线与撒点必须是近线性，且连边合法、每个点都接上网络。
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const file = path.resolve(import.meta.dirname, '..', 'web', 'uni3d.js');
const source = fs.readFileSync(file, 'utf8');

// 取出实际的建边函数执行（不复制算法，避免测试与实现漂移）
const from = source.indexOf('function proximityEdges(pts) {');
const to = source.indexOf('// 星联网络的连线：最小生成树', from);
assert.ok(from > 0 && to > from, 'proximityEdges 源码缺失');
const proximityEdges = new Function(`${source.slice(from, to)}; return proximityEdges;`)();

const spiral = n => {
  const R = 30 + Math.sqrt(n) * 16, pts = [], mR = 14;
  for (let i = 0; i < n; i++) {
    const t = (i + .5) / n, a = i * 2.399963229728653, d = mR * 2 + Math.sqrt(t) * (R - mR * 2);
    pts.push([Math.cos(a) * d * 1.25, Math.sin(a) * d * .85]);
  }
  return pts;
};

for (const n of [601, 3000, 12000]) {
  const pts = spiral(n), t0 = performance.now();
  const edges = proximityEdges(pts), ms = performance.now() - t0;
  assert.ok(ms < 1500, `${n} 颗星建边耗时 ${ms.toFixed(0)}ms 太慢（原来 O(n³) 要几分钟）`);
  assert.ok(edges.length >= n * .9 && edges.length <= n * 2.2, `${n} 颗星连边数量异常：${edges.length}`);
  const seen = new Set(), deg = new Uint8Array(n);
  for (const [a, b] of edges) {
    assert.ok(Number.isInteger(a) && Number.isInteger(b) && a >= 0 && b < n && a !== b, '连边下标非法');
    const key = Math.min(a, b) * n + Math.max(a, b);
    assert.ok(!seen.has(key), '重复连边');
    seen.add(key); deg[a]++; deg[b]++;
  }
  const lonely = deg.findIndex(d => d === 0);
  assert.equal(lonely, -1, `${n} 颗星里有孤立点（第 ${lonely} 颗没连上）`);
  console.log(`large cluster ${n}: ${edges.length} edges in ${ms.toFixed(1)}ms`);
}

// 小簇仍走原来的最小生成树 + 一条补边（观感不变）
assert.match(source, /if \(n > 600\) return proximityEdges\(pts\);/, '大簇没有走网格建边');
assert.match(source, /if \(n > 600\) \{\s*\n\s*\/\/ 大簇：黄金角螺旋/, '大簇撒点分支缺失');
const relax = source.slice(source.indexOf('if (n > 600) {'));
assert.ok(relax.indexOf('for (let it = 0; it < 40; it++)') > relax.indexOf('} else {'), '40 轮松弛必须只在小簇分支里');

// 布局源码里的 40 轮松弛是 O(n²)：确认它已经被 n>600 的分支挡在外面
assert.match(source, /const n = cl\.cards\.length[\s\S]{0,400}if \(n > 600\) \{/, '未找到按簇规模分支的布局');

console.log('Universe big cluster OK: near-linear edges, no isolated stars, small clusters keep MST (offline only)');
