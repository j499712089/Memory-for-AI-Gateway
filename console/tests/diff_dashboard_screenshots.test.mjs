// Tests for the offline PNG diff tool (task-113). Node built-ins only, no browser, no network.
import assert from 'node:assert/strict';
import {existsSync, linkSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {test} from 'node:test';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {deflateSync} from 'node:zlib';
import {
  DEFAULT_THRESHOLD,
  PNG_SIGNATURE,
  PngError,
  decodePng,
  diffPngPair,
  encodeChunk,
  encodePng,
  main,
  normaliseThreshold,
  pathComparisonKey,
  sha256,
} from './diff_dashboard_screenshots.mjs';

const TOOL = fileURLToPath(new URL('./diff_dashboard_screenshots.mjs', import.meta.url));

function pixels(width, height, paint) {
  const data = Buffer.alloc(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const [r, g, b, a] = paint(x, y);
      const at = (y * width + x) * 4;
      data[at] = r;
      data[at + 1] = g;
      data[at + 2] = b;
      data[at + 3] = a;
    }
  }
  return data;
}

const solid = (width, height, colour) => pixels(width, height, () => colour);
const checker = (width, height) => pixels(width, height, (x, y) => ((x + y) % 2 ? [10, 20, 30, 255] : [200, 210, 220, 255]));

function withTempDir(run) {
  const dir = mkdtempSync(join(tmpdir(), 't53b-'));
  try {
    return run(dir);
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
}

function png({width, height, rgba, colorType = 6, filters = 0}) {
  return encodePng({width, height, rgba, colorType, filters});
}

function ihdrData({width, height, bitDepth = 8, colorType = 6, compression = 0, filterMethod = 0, interlace = 0}) {
  const data = Buffer.alloc(13);
  data.writeUInt32BE(width, 0);
  data.writeUInt32BE(height, 4);
  data[8] = bitDepth;
  data[9] = colorType;
  data[10] = compression;
  data[11] = filterMethod;
  data[12] = interlace;
  return data;
}

function rawPng({width, height, bitDepth = 8, colorType = 6, interlace = 0, idat = Buffer.from([0x78, 0x9c, 0x03, 0x00, 0x00, 0x00, 0x00, 0x01])}) {
  return Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width, height, bitDepth, colorType, interlace})),
    encodeChunk('IDAT', idat),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
}

// ---------------------------------------------------------------------------
// decoding: colour types, filter types, multiple rows
// ---------------------------------------------------------------------------

test('identical RGBA images differ by zero pixels and pass the default threshold', () => {
  const image = png({width: 6, height: 5, rgba: checker(6, 5)});
  const result = diffPngPair(image, Buffer.from(image));
  assert.equal(result.differingPixels, 0);
  assert.equal(result.ratio, 0);
  assert.equal(result.threshold, DEFAULT_THRESHOLD);
  assert.equal(result.pass, true);
});

test('identical RGB images are decoded as opaque RGBA and compare equal', () => {
  const rgb = Buffer.alloc(4 * 3 * 3);
  for (let i = 0; i < rgb.length; i++) rgb[i] = (i * 37) % 256;
  const image = png({width: 4, height: 3, rgba: rgb, colorType: 2});
  const decoded = decodePng(image);
  assert.equal(decoded.colorType, 2);
  assert.equal(decoded.channels, 3);
  for (let i = 0; i < 4 * 3; i++) assert.equal(decoded.rgba[i * 4 + 3], 255);
  const result = diffPngPair(image, image);
  assert.equal(result.differingPixels, 0);
});

test('every PNG filter type (0-4) round-trips through decode', () => {
  const rgba = checker(7, 6);
  for (const filter of [0, 1, 2, 3, 4]) {
    const image = png({width: 7, height: 6, rgba, filters: filter});
    const decoded = decodePng(image);
    assert.equal(decoded.width, 7);
    assert.equal(decoded.height, 6);
    assert.deepEqual(Buffer.from(decoded.rgba), rgba, `filter ${filter} must round-trip`);
  }
});

test('per-row mixed filters decode the same pixels as an unfiltered encoding', () => {
  const rgba = pixels(8, 5, (x, y) => [(x * 31) % 256, (y * 47) % 256, (x * y * 13) % 256, 255 - y]);
  const mixed = png({width: 8, height: 5, rgba, filters: [0, 1, 2, 3, 4]});
  const plain = png({width: 8, height: 5, rgba, filters: 0});
  assert.deepEqual(Buffer.from(decodePng(mixed).rgba), Buffer.from(decodePng(plain).rgba));
  const result = diffPngPair(plain, mixed);
  assert.equal(result.differingPixels, 0);
});

test('a single changed pixel in an RGB image is reported exactly once', () => {
  const width = 5;
  const height = 4;
  const base = checker(width, height);
  const changed = Buffer.from(base);
  changed[(2 * width + 3) * 4] ^= 0xff;
  const result = diffPngPair(
    png({width, height, rgba: base, colorType: 6}),
    png({width, height, rgba: changed, colorType: 6}),
  );
  assert.equal(result.totalPixels, 20);
  assert.equal(result.differingPixels, 1);
  assert.equal(result.ratio, 1 / 20);
});

test('an alpha-only change is detected (alpha is part of the comparison)', () => {
  const width = 3;
  const height = 3;
  const base = solid(width, height, [12, 34, 56, 255]);
  const changed = Buffer.from(base);
  changed[(1 * width + 1) * 4 + 3] = 254;
  const result = diffPngPair(png({width, height, rgba: base}), png({width, height, rgba: changed}));
  assert.equal(result.differingPixels, 1);
});

test('a one-pixel geometry shift differs on many pixels', () => {
  const width = 8;
  const height = 8;
  const base = pixels(width, height, (x, y) => [x * 20, y * 20, 60, 255]);
  const shifted = pixels(width, height, (x, y) => [((x + 1) % width) * 20, y * 20, 60, 255]);
  const result = diffPngPair(png({width, height, rgba: base}), png({width, height, rgba: shifted}));
  assert.ok(result.differingPixels >= width, `expected a wide diff, got ${result.differingPixels}`);
});

// ---------------------------------------------------------------------------
// failure modes: dimensions, thresholds, corrupt files
// ---------------------------------------------------------------------------

test('dimension mismatch is an error, never a pass or a silent resize', () => {
  const a = png({width: 4, height: 4, rgba: solid(4, 4, [0, 0, 0, 255])});
  const b = png({width: 4, height: 3, rgba: solid(4, 3, [0, 0, 0, 255])});
  assert.throws(() => diffPngPair(a, b), (error) => error instanceof PngError && error.code === 'dimension_mismatch');
});

test('threshold boundaries are inclusive and the default is strict zero', () => {
  const width = 4;
  const height = 4; // 16 pixels; one difference = 0.0625
  const base = solid(width, height, [1, 2, 3, 255]);
  const changed = Buffer.from(base);
  changed[0] = 200;
  const a = png({width, height, rgba: base});
  const b = png({width, height, rgba: changed});

  assert.equal(diffPngPair(a, b).pass, false, 'default threshold 0 must not tolerate any difference');
  assert.equal(diffPngPair(a, b, {threshold: 0.0624}).pass, false);
  assert.equal(diffPngPair(a, b, {threshold: 0.0625}).pass, true, 'ratio == threshold must pass');
  assert.equal(diffPngPair(a, b, {threshold: 0.5}).pass, true);
});

test('invalid thresholds are rejected rather than coerced', () => {
  for (const bad of [-0.1, 1.1, Number.NaN, 'abc']) {
    assert.throws(() => normaliseThreshold(bad), (error) => error instanceof PngError && error.code === 'invalid_threshold');
  }
  assert.equal(normaliseThreshold(undefined), 0);
  assert.equal(normaliseThreshold('0.25'), 0.25);
});

test('corrupt and unsupported inputs are rejected with specific codes', () => {
  const good = png({width: 2, height: 2, rgba: solid(2, 2, [7, 8, 9, 255])});

  const badSignature = Buffer.from(good);
  badSignature[1] = 0x00;
  assert.throws(() => decodePng(badSignature), (error) => error.code === 'bad_signature');

  assert.throws(() => decodePng(good.subarray(0, 20)), (error) => error.code === 'truncated');

  const badCrc = Buffer.from(good);
  badCrc[29] ^= 0xff; // inside the IHDR CRC, data untouched
  assert.throws(() => decodePng(badCrc), (error) => error.code === 'corrupted_chunk');

  const noIdat = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 2, height: 2})),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(noIdat), (error) => error.code === 'missing_idat');

  assert.throws(
    () => decodePng(rawPng({width: 2, height: 2, bitDepth: 16})),
    (error) => error.code === 'unsupported_bit_depth',
  );
  assert.throws(
    () => decodePng(rawPng({width: 2, height: 2, interlace: 1})),
    (error) => error.code === 'unsupported_interlace',
  );
  assert.throws(
    () => decodePng(rawPng({width: 2, height: 2, colorType: 3})),
    (error) => error.code === 'unsupported_color_type',
  );
});

test('truncated pixel data is rejected instead of producing a short buffer', () => {
  const bytes = png({width: 3, height: 3, rgba: checker(3, 3)});
  const broken = Buffer.from(bytes);
  // Corrupt the IDAT payload pointer region: replace the zlib stream with a shorter, valid one.
  const short = Buffer.concat([PNG_SIGNATURE, encodeChunk('IHDR', ihdrData({width: 3, height: 3})), encodeChunk('IDAT', Buffer.from([0x78, 0x9c, 0x63, 0x00, 0x00, 0x00, 0x01, 0x00, 0x01])), encodeChunk('IEND', Buffer.alloc(0))]);
  assert.throws(() => decodePng(short), (error) => error.code === 'invalid_scanline_size');
  assert.throws(() => decodePng(broken.subarray(0, broken.length - 40)), (error) => error.code === 'truncated');
});

// ---------------------------------------------------------------------------
// mutants: an older or wrong comparison would miss the planted change
// ---------------------------------------------------------------------------

function rgbOnlyDiff(a, b) {
  const left = decodePng(a);
  const right = decodePng(b);
  let differing = 0;
  for (let i = 0; i < left.totalPixels ?? left.width * left.height; i++) {
    const at = i * 4;
    if (left.rgba[at] !== right.rgba[at] || left.rgba[at + 1] !== right.rgba[at + 1] || left.rgba[at + 2] !== right.rgba[at + 2]) {
      differing++;
    }
  }
  return differing;
}

function firstRowOnlyDiff(a, b) {
  const left = decodePng(a);
  const right = decodePng(b);
  const rowBytes = left.width * 4;
  return Buffer.compare(left.rgba.subarray(0, rowBytes), right.rgba.subarray(0, rowBytes)) === 0 ? 0 : 1;
}

test('mutant 1: an alpha-blind comparator misses an alpha-only change the tool catches', () => {
  const width = 4;
  const height = 4;
  const base = solid(width, height, [90, 100, 110, 255]);
  const changed = Buffer.from(base);
  changed[(2 * width + 1) * 4 + 3] = 128;
  const a = png({width, height, rgba: base});
  const b = png({width, height, rgba: changed});

  assert.equal(rgbOnlyDiff(a, b), 0, 'the mutant is blind to alpha, so it reports "no change"');
  assert.equal(diffPngPair(a, b).differingPixels, 1, 'the real tool must catch it');
});

test('mutant 2: a first-row-only comparator misses a change on a later row the tool catches', () => {
  const width = 4;
  const height = 6;
  const base = solid(width, height, [20, 30, 40, 255]);
  const changed = Buffer.from(base);
  const lastRow = (height - 1) * width;
  changed[lastRow * 4] = 250;

  assert.equal(firstRowOnlyDiff(png({width, height, rgba: base}), png({width, height, rgba: changed})), 0);
  assert.equal(diffPngPair(png({width, height, rgba: base}), png({width, height, rgba: changed})).differingPixels, 1);
});

test('mutant 3: a strict < threshold check would fail a run that is exactly at the threshold', () => {
  const width = 4;
  const height = 4;
  const base = solid(width, height, [0, 0, 0, 255]);
  const changed = Buffer.from(base);
  changed[0] = 255;
  const a = png({width, height, rgba: base});
  const b = png({width, height, rgba: changed});
  const result = diffPngPair(a, b, {threshold: 0.0625});
  const strictMutant = result.ratio < result.threshold;
  assert.equal(result.pass, true);
  assert.equal(strictMutant, false, 'the strict-< mutant reports a failure at the exact boundary');
});

// ---------------------------------------------------------------------------
// CLI: exit codes, JSON, diff image, inputs untouched
// ---------------------------------------------------------------------------

function runCli(args) {
  const result = spawnSync(process.execPath, [TOOL, ...args], {encoding: 'utf8'});
  return {status: result.status, stdout: result.stdout, stderr: result.stderr};
}

test('CLI exits 0 for identical images and reports a JSON summary', () => {
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    const b = join(dir, 'b.png');
    writeFileSync(a, png({width: 5, height: 4, rgba: checker(5, 4)}));
    writeFileSync(b, readFileSync(a));
    const run = runCli(['--baseline', a, '--candidate', b, '--json']);
    assert.equal(run.status, 0, run.stderr);
    const summary = JSON.parse(run.stdout);
    assert.equal(summary.pass, true);
    assert.equal(summary.differingPixels, 0);
    assert.equal(summary.meaning.includes('not a visual-regression verdict'), true);
    assert.equal(summary.baselineSha256, sha256(readFileSync(a)));
  });
});

test('CLI exits 1 when the ratio exceeds the threshold and writes a decodable diff image', () => {
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    const b = join(dir, 'b.png');
    const d = join(dir, 'diff.png');
    const base = solid(3, 3, [10, 10, 10, 255]);
    const changed = Buffer.from(base);
    changed[4 * 4] = 200;
    writeFileSync(a, png({width: 3, height: 3, rgba: base}));
    writeFileSync(b, png({width: 3, height: 3, rgba: changed}));
    const run = runCli(['--baseline', a, '--candidate', b, '--diff', d, '--json']);
    assert.equal(run.status, 1, run.stderr);
    const summary = JSON.parse(run.stdout);
    assert.equal(summary.pass, false);
    assert.equal(summary.differingPixels, 1);
    const diff = decodePng(readFileSync(d));
    assert.equal(diff.width, 3);
    assert.equal(diff.height, 3);
    const at = 4 * 4;
    assert.deepEqual([...diff.rgba.subarray(at, at + 4)], [255, 0, 0, 255], 'changed pixel is red');
    assert.deepEqual([...diff.rgba.subarray(0, 4)], [48, 48, 48, 255], 'unchanged pixel is grey');
  });
});

test('CLI exits 2 on dimension mismatch and on usage errors', () => {
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    const b = join(dir, 'b.png');
    writeFileSync(a, png({width: 2, height: 2, rgba: solid(2, 2, [1, 2, 3, 255])}));
    writeFileSync(b, png({width: 2, height: 3, rgba: solid(2, 3, [1, 2, 3, 255])}));
    const mismatch = runCli(['--baseline', a, '--candidate', b]);
    assert.equal(mismatch.status, 2);
    assert.match(mismatch.stderr, /dimension_mismatch/);

    const usage = runCli(['--baseline', a]);
    assert.equal(usage.status, 2);
    assert.match(usage.stderr, /invalid_argument/);

    const unknown = runCli(['--baseline', a, '--candidate', b, '--frobnicate']);
    assert.equal(unknown.status, 2);
    assert.match(unknown.stderr, /invalid_argument/);
  });
});

test('CLI never rewrites its inputs (sha256 before and after match)', () => {
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    const b = join(dir, 'b.png');
    writeFileSync(a, png({width: 3, height: 3, rgba: checker(3, 3)}));
    writeFileSync(b, readFileSync(a));
    const beforeA = sha256(readFileSync(a));
    const beforeB = sha256(readFileSync(b));
    const direct = main(['--baseline', a, '--candidate', b, '--json'], {stdout: () => {}, stderr: () => {}});
    assert.equal(direct, 0);
    runCli(['--baseline', a, '--candidate', b]);
    assert.equal(sha256(readFileSync(a)), beforeA);
    assert.equal(sha256(readFileSync(b)), beforeB);
  });
});

test('the tool has no browser, network, process or dashboard dependencies', () => {
  const source = readFileSync(TOOL, 'utf8');
  for (const forbidden of ['playwright', 'node:http', 'node:net', 'node:tls', 'child_process', 'memory-gateway-dashboard', 'ops3d.js', 'uni3d.js']) {
    assert.equal(source.includes(forbidden), false, `tool must not reference ${forbidden}`);
  }
  assert.match(source, /node:zlib/, 'PNG decoding must use the built-in zlib');
});

// ---------------------------------------------------------------------------
// task-114 hardening: independent review response
// ---------------------------------------------------------------------------

test('CLI refuses to write the diff image over an input image', () => {
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    const b = join(dir, 'b.png');
    writeFileSync(a, png({width: 3, height: 3, rgba: checker(3, 3)}));
    writeFileSync(b, png({width: 3, height: 3, rgba: solid(3, 3, [1, 2, 3, 255])}));
    const beforeA = sha256(readFileSync(a));
    const beforeB = sha256(readFileSync(b));

    const relativeAlias = join(dir, 'nested', '..', 'a.png');
    for (const alias of [a, b, relativeAlias]) {
      const run = runCli(['--baseline', a, '--candidate', b, '--diff', alias]);
      assert.equal(run.status, 2, `diff over ${alias} must be refused: ${run.stderr}`);
      assert.match(run.stderr, /invalid_argument/);
    }

    assert.equal(sha256(readFileSync(a)), beforeA, 'baseline must not be overwritten');
    assert.equal(sha256(readFileSync(b)), beforeB, 'candidate must not be overwritten');

    const fine = runCli(['--baseline', a, '--candidate', b, '--diff', join(dir, 'diff.png')]);
    assert.equal(fine.status, 1, 'a distinct diff path must still work');
  });
});

test('IHDR must be the first chunk', () => {
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IDAT', Buffer.from([0x78, 0x9c, 0x03, 0x00, 0x00, 0x00, 0x00, 0x01])),
    encodeChunk('IHDR', ihdrData({width: 2, height: 2})),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(bytes), (error) => error instanceof PngError && error.code === 'invalid_chunk_order');
});

test('unknown critical chunks are rejected instead of silently ignored', () => {
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 2, height: 2})),
    encodeChunk('ZzZz', Buffer.from([1, 2, 3, 4])),
    encodeChunk('IDAT', Buffer.alloc(0)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(bytes), (error) => error instanceof PngError && error.code === 'unknown_critical_chunk');
});

test('tRNS is rejected for colour types that already carry or synthesise alpha', () => {
  for (const colorType of [2, 6]) {
    const bytes = Buffer.concat([
      PNG_SIGNATURE,
      encodeChunk('IHDR', ihdrData({width: 2, height: 2, colorType})),
      encodeChunk('tRNS', Buffer.from([0, 0, 0, 0, 0, 0])),
      encodeChunk('IDAT', Buffer.alloc(0)),
      encodeChunk('IEND', Buffer.alloc(0)),
    ]);
    assert.throws(
      () => decodePng(bytes),
      (error) => error instanceof PngError && error.code === 'unsupported_trns',
      `color type ${colorType} must reject tRNS`,
    );
  }
});

test('oversized geometry is refused before any allocation or inflate', () => {
  // 8000x3000 RGB = 24 MP: above the 16 MP pixel budget but below the 80 MiB inflate
  // budget, so this case isolates the pixel guard from the inflate guard.
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 8000, height: 3000, colorType: 2})),
    encodeChunk('IDAT', Buffer.from([0x78, 0x9c, 0x03, 0x00, 0x00, 0x00, 0x00, 0x01])),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(bytes), (error) => error instanceof PngError && error.code === 'resource_limit');
});

test('an inflated payload larger than the header implies is refused', () => {
  const width = 4;
  const height = 2; // header claims two rows; the IDAT inflates to three
  const rows = Buffer.alloc((width * 4 + 1) * 3);
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width, height, colorType: 6})),
    encodeChunk('IDAT', deflateSync(rows)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(
    () => decodePng(bytes),
    (error) => error instanceof PngError && error.code === 'inflate_overflow',
    'the inflate cap must fire before the length check can mask it',
  );
});

test('thresholdConfigured is reported without changing pass semantics', () => {
  const base = solid(4, 4, [1, 2, 3, 255]);
  const changed = Buffer.from(base);
  changed[0] = 9;
  const a = png({width: 4, height: 4, rgba: base});
  const b = png({width: 4, height: 4, rgba: changed});
  withTempDir((dir) => {
    const pa = join(dir, 'a.png');
    const pb = join(dir, 'b.png');
    writeFileSync(pa, a);
    writeFileSync(pb, b);

    const strict = runCli(['--baseline', pa, '--candidate', pb, '--json']);
    assert.equal(strict.status, 1, strict.stderr);
    const zero = JSON.parse(strict.stdout);
    assert.equal(zero.thresholdConfigured, false);
    assert.equal(zero.pass, false);

    const tolerant = runCli(['--baseline', pa, '--candidate', pb, '--threshold', '0.0625', '--json']);
    assert.equal(tolerant.status, 0, tolerant.stderr);
    const configured = JSON.parse(tolerant.stdout);
    assert.equal(configured.thresholdConfigured, true);
    assert.equal(configured.pass, true);
    assert.equal(configured.ratio, zero.ratio, 'the ratio itself must not change');
  });
});

test('blank thresholds are rejected instead of silently becoming zero', () => {
  for (const blank of ['', '   ']) {
    assert.throws(
      () => normaliseThreshold(blank),
      (error) => error instanceof PngError && error.code === 'invalid_threshold',
    );
  }
  withTempDir((dir) => {
    const a = join(dir, 'a.png');
    writeFileSync(a, png({width: 2, height: 2, rgba: solid(2, 2, [1, 2, 3, 255])}));
    const run = runCli(['--baseline', a, '--candidate', a, '--threshold', '']);
    assert.equal(run.status, 2);
    assert.match(run.stderr, /invalid_threshold/);
  });
});

function grayscaleChunks() {
  return [
    encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 0})),
    encodeChunk('tRNS', Buffer.from([0, 42])),
    encodeChunk('IDAT', deflateSync(Buffer.from([0, 42]))),
    encodeChunk('IEND', Buffer.alloc(0)),
  ];
}

const pngErrorCode = (code) => (error) => error instanceof PngError && error.code === code;

test('grayscale transparency is explicitly unsupported rather than silently opaque', () => {
  const chunks = grayscaleChunks();
  const opaque = Buffer.concat([PNG_SIGNATURE, chunks[0], chunks[2], chunks[3]]);
  assert.deepEqual([...decodePng(opaque).rgba], [42, 42, 42, 255]);
  const transparent = Buffer.concat([PNG_SIGNATURE, ...chunks]);
  assert.throws(() => decodePng(transparent), pngErrorCode('unsupported_trns'));
  withTempDir((dir) => {
    const input = join(dir, 'transparent.png');
    writeFileSync(input, transparent);
    const run = runCli(['--baseline', input, '--candidate', input, '--json']);
    assert.equal(run.status, 2);
    assert.equal(JSON.parse(run.stderr).error, 'unsupported_trns');
  });
});

test('tRNS must precede IDAT even for unsupported grayscale transparency', () => {
  const [header, transparency, data, end] = grayscaleChunks();
  assert.throws(
    () => decodePng(Buffer.concat([PNG_SIGNATURE, header, data, transparency, end])),
    pngErrorCode('invalid_chunk_order'),
  );
});

test('tRNS must be unique before IDAT', () => {
  const [header, transparency, data, end] = grayscaleChunks();
  assert.throws(
    () => decodePng(Buffer.concat([PNG_SIGNATURE, header, transparency, transparency, data, end])),
    pngErrorCode('duplicated_trns'),
  );
});

// ---------------------------------------------------------------------------
// PLTE context validation (task-116)
// ---------------------------------------------------------------------------

test('PLTE is accepted for RGB and RGBA (palette is optional, not required)', () => {
  for (const colorType of [2, 6]) {
    const width = 2;
    const channels = colorType === 6 ? 4 : 3;
    const scanline = Buffer.alloc(width * channels + 1); // filter 0 + zero pixels
    const bytes = Buffer.concat([
      PNG_SIGNATURE,
      encodeChunk('IHDR', ihdrData({width, height: 1, colorType})),
      encodeChunk('PLTE', Buffer.from([0, 0, 0, 255, 255, 255])),
      encodeChunk('IDAT', deflateSync(scanline)),
      encodeChunk('IEND', Buffer.alloc(0)),
    ]);
    const decoded = decodePng(bytes);
    assert.equal(decoded.colorType, colorType, `colour type ${colorType} must accept an optional PLTE`);
    assert.equal(decoded.width, width);
  }
});

test('PLTE is rejected for grayscale (colour type 0)', () => {
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 0})),
    encodeChunk('PLTE', Buffer.from([0, 0, 0])),
    encodeChunk('IDAT', Buffer.alloc(0)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(bytes), pngErrorCode('invalid_plte'));
});

test('PLTE must be unique before IDAT', () => {
  const duplicated = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 2})),
    encodeChunk('PLTE', Buffer.from([0, 0, 0])),
    encodeChunk('PLTE', Buffer.from([255, 255, 255])),
    encodeChunk('IDAT', Buffer.alloc(0)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(duplicated), pngErrorCode('duplicated_plte'));

  const late = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 2})),
    encodeChunk('IDAT', Buffer.alloc(0)),
    encodeChunk('PLTE', Buffer.from([0, 0, 0])),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  assert.throws(() => decodePng(late), pngErrorCode('invalid_chunk_order'));
});

test('PLTE length must be 1..256 entries (3..768 bytes, a multiple of 3)', () => {
  for (const plte of [Buffer.alloc(0), Buffer.alloc(2), Buffer.alloc(4), Buffer.alloc(769)]) {
    const bytes = Buffer.concat([
      PNG_SIGNATURE,
      encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 2})),
      encodeChunk('PLTE', plte),
      encodeChunk('IDAT', Buffer.alloc(0)),
      encodeChunk('IEND', Buffer.alloc(0)),
    ]);
    assert.throws(
      () => decodePng(bytes),
      pngErrorCode('invalid_plte'),
      `PLTE of ${plte.length} bytes must be rejected`,
    );
  }
});

test('PLTE then tRNS before IDAT is ordered correctly; tRNS fails only semantically', () => {
  const bytes = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdrData({width: 1, height: 1, colorType: 2})),
    encodeChunk('PLTE', Buffer.from([0, 0, 0])),
    encodeChunk('tRNS', Buffer.from([0, 0, 0, 0, 0, 0])),
    encodeChunk('IDAT', Buffer.alloc(0)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  // IHDR -> PLTE -> tRNS is a valid structural order; the tool still rejects tRNS semantics.
  assert.throws(() => decodePng(bytes), pngErrorCode('unsupported_trns'));
});

test('IEND must be EOF for both trailing chunks and trailing garbage', () => {
  const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
  assert.equal(decodePng(image).width, 1);
  for (const tail of [encodeChunk('tEXt', Buffer.from('extra')), Buffer.from([0xff])]) {
    assert.throws(() => decodePng(Buffer.concat([image, tail])), pngErrorCode('trailing_data'));
  }
});

test('diff write failure has unwritable_diff and preserves input hashes', () => {
  withTempDir((dir) => {
    const input = join(dir, 'a.png');
    const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
    writeFileSync(input, image);
    for (const output of [join(dir, 'missing', 'diff.png'), dir]) {
      const run = runCli(['--baseline', input, '--candidate', input, '--diff', output]);
      assert.equal(run.status, 2);
      assert.equal(JSON.parse(run.stderr).error, 'unwritable_diff');
      assert.equal(sha256(readFileSync(input)), sha256(image));
    }
    const output = join(dir, 'diff.png');
    const success = runCli(['--baseline', input, '--candidate', input, '--diff', output]);
    assert.equal(success.status, 0, success.stderr);
    assert.equal(decodePng(readFileSync(output)).width, 1);
  });
});

test('fixed cwd resolves relative dot-dot aliases and preserves independent outputs', () => {
  withTempDir((dir) => {
    const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
    const input = join(dir, 'Case.png');
    writeFileSync(input, image);
    const run = (output) => spawnSync(process.execPath, [TOOL, '--baseline', './Case.png', '--candidate', './Case.png', '--diff', output], {cwd: dir, encoding: 'utf8'});
    for (const alias of ['./Case.png', './nested/../Case.png']) {
      const result = run(alias);
      assert.equal(result.status, 2, result.stderr);
      assert.equal(JSON.parse(result.stderr).error, 'invalid_argument');
      assert.equal(sha256(readFileSync(input)), sha256(image));
    }
    if (process.platform === 'win32') {
      const alias = run('./case.png');
      assert.equal(alias.status, 2, alias.stderr);
      assert.equal(JSON.parse(alias.stderr).error, 'invalid_argument');
    }
    const output = run('./nested/../different.png');
    assert.equal(output.status, 0, output.stderr);
    assert.equal(decodePng(readFileSync(join(dir, 'different.png'))).width, 1);
    assert.equal(sha256(readFileSync(input)), sha256(image));
  });
});

test('path comparison preserves POSIX case and Windows case aliases', () => {
  assert.notEqual(pathComparisonKey('/tmp/Case.png', 'linux'), pathComparisonKey('/tmp/case.png', 'linux'));
  assert.notEqual(pathComparisonKey('/tmp/Case.png', 'darwin'), pathComparisonKey('/tmp/case.png', 'darwin'));
  assert.equal(pathComparisonKey('C:\\tmp\\Case.png', 'win32'), pathComparisonKey('c:/tmp/case.png', 'win32'));
  assert.notEqual(pathComparisonKey('/tmp/a\\b.png', 'linux'), pathComparisonKey('/tmp/a/b.png', 'linux'));
});

test('case-distinct outputs remain writable on a case-sensitive filesystem', (t) => {
  withTempDir((dir) => {
    const input = join(dir, 'Case.png');
    const output = join(dir, 'case.png');
    const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
    writeFileSync(input, image);
    if (existsSync(output)) {
      t.skip('temporary filesystem resolves case variants to the same file');
      return;
    }
    const run = runCli(['--baseline', input, '--candidate', input, '--diff', output]);
    assert.equal(run.status, 0, run.stderr);
    assert.equal(sha256(readFileSync(input)), sha256(image));
    assert.equal(decodePng(readFileSync(output)).width, 1);
  });
});

test('Windows case aliases cannot overwrite an input', {skip: process.platform !== 'win32'}, () => {
  withTempDir((dir) => {
    const input = join(dir, 'Case.png');
    const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
    writeFileSync(input, image);
    const run = runCli(['--baseline', input, '--candidate', input, '--diff', join(dir, 'case.png')]);
    assert.equal(run.status, 2);
    assert.equal(JSON.parse(run.stderr).error, 'invalid_argument');
    assert.equal(sha256(readFileSync(input)), sha256(image));
  });
});

test('hardlinks to either input cannot be overwritten and unrelated output is writable', (t) => {
  withTempDir((dir) => {
    const inputs = [join(dir, 'a.png'), join(dir, 'b.png')];
    const image = png({width: 1, height: 1, rgba: solid(1, 1, [1, 2, 3, 255])});
    inputs.forEach((input) => writeFileSync(input, image));
    for (let index = 0; index < inputs.length; index++) {
      const alias = join(dir, `alias-${index}.png`);
      try {
        linkSync(inputs[index], alias);
      } catch (error) {
        if (['EPERM', 'EACCES', 'ENOTSUP', 'EOPNOTSUPP', 'EXDEV'].includes(error.code)) {
          t.skip(`hardlinks unavailable: ${error.code}`);
          return;
        }
        throw error;
      }
      const source = statSync(inputs[index], {bigint: true});
      const target = statSync(alias, {bigint: true});
      assert.ok(source.ino > 0n, 'filesystem must provide a usable inode');
      assert.equal(source.dev, target.dev);
      assert.equal(source.ino, target.ino);
      const run = runCli(['--baseline', inputs[0], '--candidate', inputs[1], '--diff', alias]);
      assert.equal(run.status, 2);
      assert.equal(JSON.parse(run.stderr).error, 'invalid_argument');
      inputs.forEach((input) => assert.equal(sha256(readFileSync(input)), sha256(image)));
    }
    const unrelated = join(dir, 'unrelated.png');
    writeFileSync(unrelated, image);
    const run = runCli(['--baseline', inputs[0], '--candidate', inputs[1], '--diff', unrelated]);
    assert.equal(run.status, 0, run.stderr);
    inputs.forEach((input) => assert.equal(sha256(readFileSync(input)), sha256(image)));
    assert.equal(decodePng(readFileSync(unrelated)).width, 1);
  });
});
