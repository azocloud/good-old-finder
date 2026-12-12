import { Buffer } from 'node:buffer';
import { existsSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { deflateSync } from 'node:zlib';

const SIZES = [16, 48, 128];
const ORANGE_BG = [194, 73, 13, 255]; // #c2490d
const ORANGE_ACCENT = [217, 94, 24, 255]; // #d95e18
const WHITE = [255, 255, 255, 255];
const TRANSPARENT = [0, 0, 0, 0];

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(bytes) {
  let crc = 0xffffffff;
  for (let i = 0; i < bytes.length; i += 1) {
    crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function makeChunk(type, data) {
  const typeBytes = Buffer.from(type, 'ascii');
  const lenBuf = Buffer.alloc(4);
  lenBuf.writeUInt32BE(data.length, 0);

  const crcInput = Buffer.concat([typeBytes, data]);
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(crcInput), 0);

  return Buffer.concat([lenBuf, typeBytes, data, crcBuf]);
}

function isInsideRoundedRect(x, y, size, margin, radius) {
  const min = margin;
  const max = size - margin - 1;
  if (x < min || x > max || y < min || y > max) return false;

  const innerMin = min + radius;
  const innerMax = max - radius;
  const dx = x < innerMin ? innerMin - x : x > innerMax ? x - innerMax : 0;
  const dy = y < innerMin ? innerMin - y : y > innerMax ? y - innerMax : 0;
  return dx * dx + dy * dy <= radius * radius;
}

function isGlyphPixel(nx, ny) {
  // Stylized ring with a right-side crossbar forming a clean "G" emblem
  const dx = nx - 0.5;
  const dy = ny - 0.5;
  const dist = Math.hypot(dx, dy);
  const inRing = dist <= 0.28 && dist >= 0.16;
  const inGap = dx > 0.04 && dy < -0.04 && dy > -0.18;
  const inBar = dx >= 0.0 && dx <= 0.27 && Math.abs(dy - 0.03) <= 0.065;
  return (inRing && !inGap) || inBar;
}

function encodePngRgba(size) {
  const stride = size * 4 + 1;
  const raw = Buffer.alloc(stride * size);
  const margin = Math.max(1, Math.round(size * 0.06));
  const radius = Math.max(2, Math.round(size * 0.22));

  for (let y = 0; y < size; y += 1) {
    const rowOffset = y * stride;
    raw[rowOffset] = 0; // filter type 0 (None)
    for (let x = 0; x < size; x += 1) {
      const inside = isInsideRoundedRect(x, y, size, margin, radius);
      let rgba = TRANSPARENT;
      if (inside) {
        const nx = (x + 0.5) / size;
        const ny = (y + 0.5) / size;
        if (isGlyphPixel(nx, ny)) {
          rgba = WHITE;
        } else {
          rgba = ny < 0.45 ? ORANGE_ACCENT : ORANGE_BG;
        }
      }
      const pxOffset = rowOffset + 1 + x * 4;
      raw[pxOffset] = rgba[0];
      raw[pxOffset + 1] = rgba[1];
      raw[pxOffset + 2] = rgba[2];
      raw[pxOffset + 3] = rgba[3];
    }
  }

  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // color type RGBA
  ihdr[10] = 0; // compression
  ihdr[11] = 0; // filter
  ihdr[12] = 0; // interlace

  const idat = deflateSync(raw, { level: 9 });
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

  return Buffer.concat([
    signature,
    makeChunk('IHDR', ihdr),
    makeChunk('IDAT', idat),
    makeChunk('IEND', Buffer.alloc(0)),
  ]);
}

export async function generateIcons(outputDir, options = {}) {
  const force = Boolean(options.force);
  await mkdir(outputDir, { recursive: true });
  let generated = 0;
  for (const size of SIZES) {
    const outPath = resolve(outputDir, `icon-${size}.png`);
    if (!force && existsSync(outPath)) {
      continue;
    }
    const png = encodePngRgba(size);
    await writeFile(outPath, png);
    generated += 1;
  }
  return generated;
}

const currentFile = fileURLToPath(import.meta.url);
if (process.argv[1] && resolve(process.argv[1]) === currentFile) {
  const extensionRoot = resolve(dirname(currentFile), '..');
  const iconsDir = resolve(extensionRoot, 'assets', 'icons');
  const force = process.argv.includes('--force');
  const generated = await generateIcons(iconsDir, { force });
  if (generated > 0) {
    console.log(`Generated ${generated} PNG icon(s) in ${iconsDir}`);
  } else {
    console.log(`Preserved existing custom PNG icons in ${iconsDir} (pass --force to overwrite)`);
  }
}
