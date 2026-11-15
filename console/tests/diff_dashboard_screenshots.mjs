// Offline PNG pixel-diff tool for the T53 dashboard regression split (task-113).
// Node built-ins only: node:fs, node:zlib, node:crypto, node:url, node:process.
// It never launches a browser, opens a socket, reads the dashboard sources or touches a DB.
//
// What it reports is a *pixel comparison against a configured threshold*. It is not a
// visual-regression verdict: whether a difference is acceptable is decided by T53a's frozen
// baseline plus a Lead-confirmed threshold, never by this script alone.
import {createHash} from 'node:crypto';
import {readFileSync, realpathSync, statSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {deflateSync, inflateSync} from 'node:zlib';

export const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
export const DEFAULT_THRESHOLD = 0;
const DIFF_CHANGED = [255, 0, 0, 255];
const DIFF_SAME = [48, 48, 48, 255];
const MAX_DIMENSION = 20000;
// Conservative, explainable budgets: both are checked before any large allocation or inflate.
const MAX_TOTAL_PIXELS = 16 * 1000 * 1000;
const MAX_INFLATE_BYTES = 80 * 1024 * 1024;
const KNOWN_CRITICAL_CHUNKS = new Set(['IHDR', 'PLTE', 'IDAT', 'IEND']);

function isCriticalChunk(type) {
  const first = type.charCodeAt(0);
  return first >= 65 && first <= 90; // PNG critical chunks start with an uppercase ASCII letter
}

export class PngError extends Error {
  constructor(code, message) {
    super(`${code}: ${message}`);
    this.name = 'PngError';
    this.code = code;
  }
}

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(bytes) {
  let c = 0xffffffff;
  for (const byte of bytes) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** Build a PNG chunk. Exported as a seam so tests can craft malformed files. */
export function encodeChunk(type, data) {
  const head = Buffer.alloc(4);
  head.writeUInt32BE(data.length, 0);
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body), 0);
  return Buffer.concat([head, body, crc]);
}

function channelsFor(colorType) {
  if (colorType === 0) return 1;
  if (colorType === 2) return 3;
  if (colorType === 6) return 4;
  throw new PngError('unsupported_color_type', `color type ${colorType} is not supported (0, 2, 6 only)`);
}

function paeth(left, up, upLeft) {
  const p = left + up - upLeft;
  const pa = Math.abs(p - left);
  const pb = Math.abs(p - up);
  const pc = Math.abs(p - upLeft);
  if (pa <= pb && pa <= pc) return left;
  if (pb <= pc) return up;
  return upLeft;
}

function predictor(filter, left, up, upLeft) {
  switch (filter) {
    case 0:
      return 0;
    case 1:
      return left;
    case 2:
      return up;
    case 3:
      return Math.floor((left + up) / 2);
    case 4:
      return paeth(left, up, upLeft);
    default:
      throw new PngError('unsupported_filter', `filter type ${filter} is not defined by PNG`);
  }
}

/** Decode an 8-bit, non-interlaced PNG into RGBA pixels. */
export function decodePng(buffer) {
  if (!Buffer.isBuffer(buffer)) throw new PngError('invalid_input', 'expected a Buffer');
  if (buffer.length < PNG_SIGNATURE.length) throw new PngError('truncated', 'shorter than the PNG signature');
  if (!buffer.subarray(0, PNG_SIGNATURE.length).equals(PNG_SIGNATURE)) {
    throw new PngError('bad_signature', 'missing the PNG signature');
  }

  let offset = PNG_SIGNATURE.length;
  let header = null;
  let sawEnd = false;
  let sawTransparency = false;
  let sawPlte = false;
  const idat = [];
  while (offset < buffer.length) {
    if (offset + 8 > buffer.length) throw new PngError('truncated', 'chunk header is cut off');
    const length = buffer.readUInt32BE(offset);
    const type = buffer.toString('ascii', offset + 4, offset + 8);
    const dataStart = offset + 8;
    const dataEnd = dataStart + length;
    if (dataEnd + 4 > buffer.length) throw new PngError('truncated', `chunk ${type} is cut off`);
    if (crc32(buffer.subarray(offset + 4, dataEnd)) !== buffer.readUInt32BE(dataEnd)) {
      throw new PngError('corrupted_chunk', `CRC mismatch in ${type}`);
    }
    const data = buffer.subarray(dataStart, dataEnd);
    if (!header && type !== 'IHDR') {
      throw new PngError('invalid_chunk_order', `IHDR must be the first chunk, found ${type}`);
    }
    if (isCriticalChunk(type) && !KNOWN_CRITICAL_CHUNKS.has(type)) {
      throw new PngError('unknown_critical_chunk', `unsupported critical chunk ${type}`);
    }
    if (type === 'tRNS') {
      if (sawTransparency) throw new PngError('duplicated_trns', 'more than one tRNS chunk');
      if (idat.length > 0) throw new PngError('invalid_chunk_order', 'tRNS must precede IDAT');
      sawTransparency = true;
    }
    if (type === 'PLTE') {
      if (sawPlte) throw new PngError('duplicated_plte', 'more than one PLTE chunk');
      if (idat.length > 0) throw new PngError('invalid_chunk_order', 'PLTE must precede IDAT');
      if (data.length < 3 || data.length > 768 || data.length % 3 !== 0) {
        throw new PngError(
          'invalid_plte',
          `PLTE must hold 1..256 entries (3..768 bytes, a multiple of 3), got ${data.length} bytes`,
        );
      }
      sawPlte = true;
    }
    if (type === 'IHDR') {
      if (header) throw new PngError('duplicated_ihdr', 'more than one IHDR chunk');
      if (data.length !== 13) throw new PngError('invalid_ihdr', `IHDR is ${data.length} bytes, expected 13`);
      header = {
        width: data.readUInt32BE(0),
        height: data.readUInt32BE(4),
        bitDepth: data[8],
        colorType: data[9],
        compression: data[10],
        filterMethod: data[11],
        interlace: data[12],
      };
    } else if (type === 'IDAT') {
      idat.push(Buffer.from(data));
    } else if (type === 'IEND') {
      if (dataEnd + 4 !== buffer.length) {
        throw new PngError('trailing_data', 'data after IEND');
      }
      sawEnd = true;
      break;
    }
    offset = dataEnd + 4;
  }

  if (!header) throw new PngError('missing_ihdr', 'no IHDR chunk');
  if (!sawEnd) throw new PngError('missing_iend', 'no IEND chunk');
  if (idat.length === 0) throw new PngError('missing_idat', 'no IDAT chunk');
  if (sawTransparency) throw new PngError('unsupported_trns', `tRNS is rejected for colour type ${header.colorType}`);
  if (sawPlte && header.colorType === 0) {
    throw new PngError('invalid_plte', 'PLTE is not allowed for colour type 0');
  }
  if (header.width < 1 || header.height < 1) throw new PngError('invalid_ihdr', 'zero-sized image');
  if (header.width > MAX_DIMENSION || header.height > MAX_DIMENSION) {
    throw new PngError('invalid_ihdr', `dimension above ${MAX_DIMENSION} px`);
  }
  if (header.bitDepth !== 8) throw new PngError('unsupported_bit_depth', `bit depth ${header.bitDepth} (8 only)`);
  if (header.compression !== 0) throw new PngError('unsupported_compression', `compression ${header.compression}`);
  if (header.filterMethod !== 0) throw new PngError('unsupported_filter_method', `filter method ${header.filterMethod}`);
  if (header.interlace !== 0) throw new PngError('unsupported_interlace', 'interlaced PNGs are not supported');

  const totalPixels = header.width * header.height;
  if (totalPixels > MAX_TOTAL_PIXELS) {
    throw new PngError(
      'resource_limit',
      `${header.width}x${header.height} exceeds the ${MAX_TOTAL_PIXELS}-pixel budget`,
    );
  }
  const channels = channelsFor(header.colorType);
  const stride = header.width * channels;
  const expected = header.height * (stride + 1);
  if (expected > MAX_INFLATE_BYTES) {
    throw new PngError(
      'resource_limit',
      `inflated payload of ${expected} bytes exceeds the ${MAX_INFLATE_BYTES}-byte budget`,
    );
  }
  let raw;
  try {
    raw = inflateSync(Buffer.concat(idat), {maxOutputLength: expected});
  } catch (error) {
    if (error.code === 'ERR_BUFFER_TOO_LARGE') {
      throw new PngError(
        'inflate_overflow',
        `inflated payload exceeds the ${expected} bytes implied by the header`,
      );
    }
    throw new PngError('corrupted_zlib', `inflate failed: ${error.message}`);
  }
  if (raw.length !== expected) {
    throw new PngError('invalid_scanline_size', `inflated ${raw.length} bytes, expected ${expected}`);
  }

  const rgba = Buffer.alloc(header.width * header.height * 4);
  let previous = null;
  for (let y = 0; y < header.height; y++) {
    const start = y * (stride + 1);
    const filter = raw[start];
    const row = raw.subarray(start + 1, start + 1 + stride);
    const recon = Buffer.alloc(stride);
    for (let i = 0; i < stride; i++) {
      const left = i >= channels ? recon[i - channels] : 0;
      const up = previous ? previous[i] : 0;
      const upLeft = previous && i >= channels ? previous[i - channels] : 0;
      recon[i] = (row[i] + predictor(filter, left, up, upLeft)) & 0xff;
    }
    for (let x = 0; x < header.width; x++) {
      const at = (y * header.width + x) * 4;
      if (channels === 4) {
        recon.copy(rgba, at, x * 4, x * 4 + 4);
      } else if (channels === 3) {
        rgba[at] = recon[x * 3];
        rgba[at + 1] = recon[x * 3 + 1];
        rgba[at + 2] = recon[x * 3 + 2];
        rgba[at + 3] = 255;
      } else {
        const value = recon[x];
        rgba[at] = value;
        rgba[at + 1] = value;
        rgba[at + 2] = value;
        rgba[at + 3] = 255;
      }
    }
    previous = recon;
  }

  return {
    width: header.width,
    height: header.height,
    colorType: header.colorType,
    bitDepth: header.bitDepth,
    channels,
    rgba,
  };
}

/**
 * Encode an 8-bit, non-interlaced PNG.
 * `filters` is either one filter type for every row or an array of per-row types (for tests).
 */
export function encodePng({width, height, rgba, colorType = 6, filters = 0}) {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1) {
    throw new PngError('invalid_ihdr', 'width and height must be positive integers');
  }
  const channels = channelsFor(colorType);
  const stride = width * channels;
  if (!Buffer.isBuffer(rgba) || rgba.length !== stride * height) {
    throw new PngError('invalid_input', `pixel buffer must be ${stride * height} bytes for this geometry`);
  }
  const rows = [];
  let previous = null;
  for (let y = 0; y < height; y++) {
    const recon = rgba.subarray(y * stride, (y + 1) * stride);
    const filter = Array.isArray(filters) ? filters[y] : filters;
    const encoded = Buffer.alloc(stride);
    for (let i = 0; i < stride; i++) {
      const left = i >= channels ? recon[i - channels] : 0;
      const up = previous ? previous[i] : 0;
      const upLeft = previous && i >= channels ? previous[i - channels] : 0;
      encoded[i] = (recon[i] - predictor(filter, left, up, upLeft) + 256) & 0xff;
    }
    rows.push(Buffer.from([filter]), encoded);
    previous = recon;
  }

  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = colorType;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;
  return Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdr),
    encodeChunk('IDAT', deflateSync(Buffer.concat(rows))),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
}

export function normaliseThreshold(value) {
  if (typeof value === 'string' && value.trim() === '') {
    throw new PngError('invalid_threshold', 'threshold must be a number in [0, 1], got an empty string');
  }
  const threshold = value === undefined || value === null ? DEFAULT_THRESHOLD : Number(value);
  if (!Number.isFinite(threshold) || threshold < 0 || threshold > 1) {
    throw new PngError('invalid_threshold', `threshold must be a number in [0, 1], got ${value}`);
  }
  return threshold;
}

/**
 * Compare two PNG buffers pixel by pixel (RGBA, alpha included).
 * `pass` only means "ratio <= threshold"; see the module header for what that does not claim.
 */
export function diffPngPair(baselineBuffer, candidateBuffer, options = {}) {
  const threshold = normaliseThreshold(options.threshold);
  const baseline = decodePng(baselineBuffer);
  const candidate = decodePng(candidateBuffer);
  if (baseline.width !== candidate.width || baseline.height !== candidate.height) {
    throw new PngError(
      'dimension_mismatch',
      `baseline ${baseline.width}x${baseline.height} vs candidate ${candidate.width}x${candidate.height}`,
    );
  }
  const totalPixels = baseline.width * baseline.height;
  const diff = Buffer.alloc(totalPixels * 4);
  let differingPixels = 0;
  for (let i = 0; i < totalPixels; i++) {
    const at = i * 4;
    const same =
      baseline.rgba[at] === candidate.rgba[at] &&
      baseline.rgba[at + 1] === candidate.rgba[at + 1] &&
      baseline.rgba[at + 2] === candidate.rgba[at + 2] &&
      baseline.rgba[at + 3] === candidate.rgba[at + 3];
    const colour = same ? DIFF_SAME : DIFF_CHANGED;
    diff[at] = colour[0];
    diff[at + 1] = colour[1];
    diff[at + 2] = colour[2];
    diff[at + 3] = colour[3];
    if (!same) differingPixels++;
  }
  const ratio = differingPixels / totalPixels;
  return {
    width: baseline.width,
    height: baseline.height,
    totalPixels,
    differingPixels,
    ratio,
    threshold,
    pass: ratio <= threshold,
    diffPng: encodePng({width: baseline.width, height: baseline.height, rgba: diff, colorType: 6}),
  };
}

export function sha256(buffer) {
  return createHash('sha256').update(buffer).digest('hex');
}

const USAGE = [
  'usage: node tests/diff_dashboard_screenshots.mjs --baseline <png> --candidate <png> [options]',
  '',
  'options:',
  '  --threshold <0..1>  max differing-pixel ratio that counts as within threshold (default 0)',
  '  --diff <png>        write a diff image (red = differing pixel, grey = identical)',
  '  --json              print only the JSON summary',
  '  --help              show this message',
  '',
  'exit codes: 0 within threshold, 1 exceeds threshold, 2 usage or invalid input',
].join('\n');

function parseArgs(argv) {
  const options = {threshold: DEFAULT_THRESHOLD, json: false, help: false};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const next = () => {
      if (i + 1 >= argv.length) throw new PngError('invalid_argument', `${arg} needs a value`);
      return argv[++i];
    };
    switch (arg) {
      case '--baseline':
        options.baseline = next();
        break;
      case '--candidate':
        options.candidate = next();
        break;
      case '--diff':
        options.diff = next();
        break;
      case '--threshold':
        options.threshold = next();
        break;
      case '--json':
        options.json = true;
        break;
      case '--help':
      case '-h':
        options.help = true;
        break;
      default:
        throw new PngError('invalid_argument', `unknown option ${arg}`);
    }
  }
  return options;
}

export function pathComparisonKey(absolute, platform = process.platform) {
  const canonical = platform === 'win32' ? absolute.replaceAll('\\', '/') : absolute;
  return platform === 'win32' ? canonical.toLowerCase() : canonical;
}

function normalisedPath(path) {
  const absolute = (() => {
    try {
      return realpathSync(path);
    } catch {
      return resolve(path);
    }
  })();
  return pathComparisonKey(absolute);
}

function fileIdentity(path, allowMissing = false) {
  let info;
  try {
    info = statSync(path, {bigint: true});
  } catch (error) {
    if (allowMissing && error.code === 'ENOENT') return null;
    throw new PngError('unsafe_diff_target', `cannot inspect file identity for ${path}: ${error.message}`);
  }
  if (info.ino <= 0n || info.dev < 0n) {
    throw new PngError('unsafe_diff_target', `file identity is unavailable for ${path}`);
  }
  return info;
}

function writesOverAnInput(diffPath, inputs) {
  const target = normalisedPath(diffPath);
  if (inputs.some((input) => normalisedPath(input) === target)) return true;
  const targetIdentity = fileIdentity(diffPath, true);
  if (!targetIdentity) return false;
  return inputs.some((input) => {
    const identity = fileIdentity(input);
    return identity.dev === targetIdentity.dev && identity.ino === targetIdentity.ino;
  });
}

function readPng(path, label) {
  let buffer;
  try {
    buffer = readFileSync(path);
  } catch (error) {
    throw new PngError('unreadable_input', `cannot read ${label} ${path}: ${error.message}`);
  }
  return buffer;
}

/** CLI entry point. Returns the process exit code so tests can assert it directly. */
export function main(argv, io = {stdout: (line) => console.log(line), stderr: (line) => console.error(line)}) {
  let options;
  try {
    options = parseArgs(argv);
    if (options.help) {
      io.stdout(USAGE);
      return 0;
    }
    if (!options.baseline || !options.candidate) {
      throw new PngError('invalid_argument', 'both --baseline and --candidate are required');
    }
    const threshold = normaliseThreshold(options.threshold);
    const baselineBytes = readPng(options.baseline, 'baseline');
    const candidateBytes = readPng(options.candidate, 'candidate');
    if (options.diff && writesOverAnInput(options.diff, [options.baseline, options.candidate])) {
      throw new PngError('invalid_argument', 'refusing to write the diff image over an input image');
    }
    const result = diffPngPair(baselineBytes, candidateBytes, {threshold});
    if (options.diff) {
      try {
        writeFileSync(options.diff, result.diffPng);
      } catch (error) {
        throw new PngError('unwritable_diff', `cannot write diff ${options.diff}: ${error.message}`);
      }
    }
    const summary = {
      baseline: options.baseline,
      candidate: options.candidate,
      baselineSha256: sha256(baselineBytes),
      candidateSha256: sha256(candidateBytes),
      width: result.width,
      height: result.height,
      totalPixels: result.totalPixels,
      differingPixels: result.differingPixels,
      ratio: Number(result.ratio.toFixed(6)),
      threshold: result.threshold,
      thresholdConfigured: result.threshold > 0,
      pass: result.pass,
      diffPath: options.diff ?? null,
      meaning: 'pixel comparison against a configured threshold; not a visual-regression verdict',
    };
    if (options.json) io.stdout(JSON.stringify(summary, null, 2));
    else {
      io.stdout(
        `baseline=${options.baseline} candidate=${options.candidate} ${result.width}x${result.height} ` +
          `differing=${result.differingPixels}/${result.totalPixels} ratio=${summary.ratio} ` +
          `threshold=${result.threshold} thresholdConfigured=${summary.thresholdConfigured} ` +
          `${result.pass ? 'WITHIN_THRESHOLD' : 'EXCEEDS_THRESHOLD'}` +
          (summary.diffPath ? ` diff=${summary.diffPath}` : ''),
      );
    }
    return result.pass ? 0 : 1;
  } catch (error) {
    const code = error instanceof PngError ? error.code : 'unexpected_error';
    const message = error instanceof Error ? error.message : String(error);
    io.stderr(JSON.stringify({error: code, message}));
    return 2;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main(process.argv.slice(2));
}
