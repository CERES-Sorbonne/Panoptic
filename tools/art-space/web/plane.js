// Flat full-screen grid looking into the 3D image grid.
// Every screen cell holds a 3D cell coordinate; moves rewrite those coordinates
// and redraw at once (no animation).
import { loadParams, saveParams, buildPanel } from './params.js';

const SCHEMA = [
  { group: 'View' },
  { key: 'mode', label: 'depth mode', type: 'select', options: ['rings', 'plane'], def: 'rings', apply: 'none' },
  { key: 'size', label: 'image size (px)', type: 'range', min: 40, max: 400, step: 2, def: 150, apply: 'view' },
  { key: 'gap', label: 'gap (px)', type: 'range', min: 0, max: 30, step: 1, def: 2, apply: 'view' },
  { key: 'cover', label: 'fill cells (crop)', type: 'check', def: true, apply: 'style' },
  { key: 'depthShade', label: 'shade by depth', type: 'range', min: 0, max: 0.2, step: 0.01, def: 0.06, apply: 'style' },
  { key: 'bg', label: 'background', type: 'color', def: '#0b0b0e', apply: 'style' },

  { key: 'minimap', label: 'minimap size', type: 'range', min: 0, max: 400, step: 10, def: 200, apply: 'none' },
  { key: 'cube', label: '3D cube size', type: 'range', min: 0, max: 400, step: 10, def: 180, apply: 'none' },
  { key: 'cubeYaw', label: 'cube rotation', type: 'range', min: -90, max: 90, step: 1, def: -35, apply: 'none' },
  { key: 'legend', label: 'style legend (rows)', type: 'range', min: 0, max: 27, step: 1, def: 8, apply: 'none' },

  { group: 'Motion' },
  { key: 'hold', label: 'repeat when held (ms)', type: 'range', min: 40, max: 1000, step: 10, def: 180, apply: 'none' },
  { key: 'zStep', label: 'depth step (cells)', type: 'range', min: 1, max: 5, step: 1, def: 1, apply: 'none' },
  { key: 'skipEmpty', label: 'skip empty cells', type: 'check', def: true, apply: 'none' },

  { group: '3D layout' },
  { key: 'gridRes', label: 'grid cells / axis', type: 'range', min: 10, max: 120, step: 1, def: 44, apply: 'layout' },
  { key: 'equalize', label: 'spread (equalize)', type: 'range', min: 0, max: 1, step: 0.05, def: 1, apply: 'layout' },
  { key: 'axes', label: 'depth axis', type: 'select', options: ['xyz', 'xzy', 'yzx'], def: 'xyz', apply: 'layout' },
  { key: 'density', label: 'images kept', type: 'range', min: 0.02, max: 1, step: 0.01, def: 1, apply: 'layout' },
  { key: 'style', label: 'style filter', type: 'select', options: ['all'], def: 'all', apply: 'layout' },
];
const STORE = 'art-space-plane-v3';

const D = '/data/';
const meta = await (await fetch(D + 'meta.json')).json();
const raw = new Float32Array(await (await fetch(D + 'pos3d.f32')).arrayBuffer());
const N = meta.paths.length;
SCHEMA.find(s => s.key === 'style').options = ['all', ...meta.styles];
const P = loadParams(SCHEMA, STORE);
if (P.style !== 'all' && !meta.styles.includes(P.style)) P.style = 'all';

const ranked = new Float32Array(N * 3);
for (let a = 0; a < 3; a++) {
  const order = Array.from({ length: N }, (_, i) => i).sort((i, j) => raw[i * 3 + a] - raw[j * 3 + a]);
  order.forEach((i, r) => { ranked[i * 3 + a] = (r / (N - 1)) * 2 - 1; });
}
const hash = i => { let h = Math.imul(i ^ 0x9e3779b9, 0x85ebca6b); h ^= h >>> 13; h = Math.imul(h, 0xc2b2ae35); return ((h ^ (h >>> 16)) >>> 0) / 4294967296; };

// ---------- 3D grid: cell -> image id ----------
let G = 0, occ = new Int32Array(0);
function layout() {
  G = P.gridRes;
  occ = new Int32Array(G * G * G).fill(-1);
  const perm = { xyz: [0, 1, 2], xzy: [0, 2, 1], yzx: [1, 2, 0] }[P.axes];
  const si = P.style === 'all' ? -1 : meta.styles.indexOf(P.style);
  const ids = [];
  for (let i = 0; i < N; i++) if ((si < 0 || meta.style[i] === si) && hash(i) < P.density) ids.push(i);
  const v = ids.map(i => perm.map(a => raw[i * 3 + a] * (1 - P.equalize) + ranked[i * 3 + a] * P.equalize));
  const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
  for (const q of v) for (let a = 0; a < 3; a++) { lo[a] = Math.min(lo[a], q[a]); hi[a] = Math.max(hi[a], q[a]); }
  const order = ids.map((_, k) => k).sort((a, b) => hash(ids[a] + 7) - hash(ids[b] + 7)).slice(0, G * G * G);
  for (const k of order) {
    const t = v[k].map((x, a) => Math.min(G - 1e-3, (x - lo[a]) / (hi[a] - lo[a] || 1) * G));
    const c = t.map(Math.floor);
    let best = -1, bestD = 1e9;
    for (let r = 0; best < 0 && r < G; r++) {
      for (let dx = -r; dx <= r; dx++) for (let dy = -r; dy <= r; dy++) for (let dz = -r; dz <= r; dz++) {
        if (Math.max(Math.abs(dx), Math.abs(dy), Math.abs(dz)) !== r) continue;
        const x = c[0] + dx, y = c[1] + dy, z = c[2] + dz;
        if (x < 0 || y < 0 || z < 0 || x >= G || y >= G || z >= G) continue;
        const cell = (x * G + y) * G + z;
        if (occ[cell] >= 0) continue;
        const d = (x + .5 - t[0]) ** 2 + (y + .5 - t[1]) ** 2 + (z + .5 - t[2]) ** 2;
        if (d < bestD) { bestD = d; best = cell; }
      }
    }
    occ[best] = ids[k];
  }
}
const inside = c => c[0] >= 0 && c[1] >= 0 && c[2] >= 0 && c[0] < G && c[1] < G && c[2] < G;
const imageAt = c => inside(c) ? occ[(c[0] * G + c[1]) * G + c[2]] : -1;

// ---------- screen grid ----------
const view = document.getElementById('view');
let W = 0, H = 0, hx = 0, hy = 0;   // size, half size
let cells = [];        // screen cell index -> 3D coordinate [x, y, z]
let els = [];          // screen cell index -> element

// ring of a screen cell: square rings around the one center cell (ring 0); on a wide screen the outer rings are cut at the top and bottom
// rings are centred on the screen centre: depth steps go straight into it
const ring = (x, y) => Math.max(Math.abs(x), Math.abs(y));
const onScreen = (x, y) => Math.abs(x) <= hx && Math.abs(y) <= hy;
const idx = (x, y) => (y + hy) * W + (x + hx);
const sx = i => (i % W) - hx, sy = i => Math.floor(i / W) - hy;
const sgn = Math.sign;

function setupView() {
  // enough fixed-size cells to cover the whole window (edge cells are cut), odd counts so there is a center cell
  const odd = n => (n % 2 ? n : n + 1);
  W = odd(Math.ceil(innerWidth / P.size)); H = odd(Math.ceil(innerHeight / P.size));
  hx = (W - 1) / 2; hy = (H - 1) / 2;
  document.body.style.background = P.bg;
  view.innerHTML = '';
  els = [];
  const w = P.size, h = P.size;
  offX = (innerWidth - W * w) / 2; offY = (innerHeight - H * h) / 2;
  for (let i = 0; i < W * H; i++) {
    const el = document.createElement('div');
    el.className = 'cell' + (P.cover ? ' cover' : '');
    Object.assign(el.style, { left: `${offX + (i % W) * w + P.gap / 2}px`, top: `${offY + Math.floor(i / W) * h + P.gap / 2}px`, width: `${w - P.gap}px`, height: `${h - P.gap}px` });
    const im = document.createElement('img'); im.decoding = 'sync'; el.append(im);   // sync: no blank frame when the src changes
    view.append(el); els.push(el);
  }
  els[idx(0, 0)].classList.add('center');
}
let offX = 0, offY = 0;

// View state: cells[i] = the 3D cell shown by screen cell i. cells is always rebuilt from `hole`:
// flat at hole.base (the 3D cell at the screen centre), then hole.k ring steps.
// So the tunnel stays centred on the screen and moves with the camera, and panning back
// or stepping back shows exactly what was there before.
let hole = { base: [0, 0, 0], k: 0 };
function resetCells() { recenter([Math.floor(G / 2), Math.floor(G / 2), 0]); }

// ---------- drawing ----------
// keep the images one step away (beyond each edge, one slice deeper / nearer) decoded in memory
const cache = new Map();
function want(id) {
  if (id < 0) return;
  if (cache.has(id)) { const v = cache.get(id); cache.delete(id); cache.set(id, v); return; }
  const im = new Image(); im.decoding = 'async'; im.src = `${D}thumbs/${id}.jpg`;
  im.decode().catch(() => {});
  cache.set(id, im);
  while (cache.size > 3000) cache.delete(cache.keys().next().value);
}
function preloadAround() {
  for (let i = 0; i < W * H; i++) {
    const [x, y, z] = cells[i];
    want(imageAt([x, y, z]));
    for (const dz of [-P.zStep, P.zStep]) want(imageAt([x, y, z + dz]));
  }
  // what one pan brings in: the whole view one cell away (pictures change where the ring depth changes, not only at the edges)
  const [x, y, z] = hole.base;
  for (const [dx, dy] of [[-1, 0], [1, 0], [0, -1], [0, 1]])
    for (const c of buildCells([x + dx, y + dy, z], hole.k).cells) want(imageAt(c));
}

function draw() {
  const zc = cells[idx(0, 0)][2];
  els.forEach((el, i) => {
    const id = imageAt(cells[i]), img = el.firstChild;
    const src = id < 0 ? '' : `${D}thumbs/${id}.jpg`;
    if (img.getAttribute('src') !== src) { if (src) img.src = src; else img.removeAttribute('src'); }
    img.style.visibility = id < 0 ? 'hidden' : '';
    el.style.filter = P.depthShade ? `brightness(${Math.max(0.25, 1 - Math.abs(cells[i][2] - zc) * P.depthShade)})` : '';
  });
  setTimeout(preloadAround, 0);
  hudUpdate();
}

// ---------- moves ----------
const clampZ = z => Math.max(0, Math.min(G - 1, z));
// depth one step further along dir, skipping holes if asked; never leaves the volume
function deeper(x, y, z, dir) {
  let n = clampZ(z + dir * P.zStep);
  if (P.skipEmpty) for (let k = 0; k < 6 && imageAt([x, y, n]) < 0 && clampZ(n + dir) !== n; k++) n += dir;
  return n;
}

// avoid showing one 3D cell twice: try further along `dir` (x / y), then deeper
function unique(c, used, dir) {
  const key = q => q.join(',');
  // stay on the same depth: search sideways, in the move direction first, then around
  const tries = [dir, [1, 0], [-1, 0], [0, 1], [0, -1]].filter(d => d[0] || d[1]);
  for (let k = 1; k <= 8 && used.has(key(c)); k++)
    for (const d of tries) { const q = [c[0] + d[0] * k, c[1] - d[1] * k, c[2]]; if (!used.has(key(q))) { c = q; break; } }
  used.add(key(c));
  return c;
}

function pan(dx, dy) {           // dx, dy: direction the view moves in screen cells
  // the camera moves one cell and takes the tunnel with it; the center never leaves the volume,
  // so the screen stays inside what the minimap shows
  const [x, y, z] = hole.base, nx = x + dx, ny = y - dy;
  if (nx < 0 || ny < 0 || nx >= G || ny >= G) return;
  hole.base = [nx, ny, z];
  rebuild();
}

function planeStep(dir) {
  const c = cells[idx(0, 0)], z = deeper(c[0], c[1], c[2], dir);
  if (cells.every(q => q[2] === z)) return;   // at the front or back: nothing moves
  recenter([c[0], c[1], z]);
}

// one step toward the center: maps ring r to ring r - 1
function inward(x, y) {
  const r = ring(x, y);
  if (r === 0) return null;
  return [Math.abs(x) >= r ? x - sgn(x) : x, Math.abs(y) >= r ? y - sgn(y) : y];
}
// one straight step outward: where the content of (x, y) goes on a forward step
function outward(x, y) {
  const r = ring(x, y);
  let ax = Math.abs(x) === r && x !== 0 ? sgn(x) : 0, ay = Math.abs(y) === r && y !== 0 ? sgn(y) : 0;
  if (!ax && !ay) ay = 1;   // the center image moves down
  if (ax && ay) ay = 0; // corners leave sideways
  return [x + ax, y + ay];
}

// one forward ring step on a screen of 3D cells; null when the deepest part is at the back
function ringStep(cur) {
  const core = cur.filter((_, i) => ring(sx(i), sy(i)) === 0);
  if (core.length && core.every(c => c[2] >= G - 1)) return null;
  const next = new Array(W * H), used = new Set();
  // 1. every image moves straight out by one ring; the ones pushed off screen are gone
  for (let i = 0; i < W * H; i++) {
    const o = outward(sx(i), sy(i));
    used.add(cur[i].join(','));
    if (onScreen(o[0], o[1])) next[idx(o[0], o[1])] = cur[i];
  }
  // 2. the centre goes one step deeper (same x / y)
  for (let i = 0; i < W * H; i++) if (ring(sx(i), sy(i)) === 0 && !next[i]) {
    const c = cur[i]; next[i] = unique([c[0], c[1], deeper(c[0], c[1], c[2], 1)], used, [0, 0]);
  }
  // 3. a ring is bigger than the one inside it: the extra cells show the 3D neighbour in that direction
  for (let i = 0; i < W * H; i++) if (!next[i]) {
    const x = sx(i), y = sy(i), s = inward(x, y);
    if (!s || !onScreen(s[0], s[1])) { const c = cur[i]; next[i] = unique([c[0], c[1], deeper(c[0], c[1], c[2], 1)], used, [0, 0]); continue; }
    const c = cur[idx(s[0], s[1])];
    next[i] = unique([c[0] + (x - s[0]), c[1] - (y - s[1]), c[2]], used, [x - s[0], y - s[1]]);
  }
  return next;
}
// the screen for a hole: flat at base, then k ring steps (fewer if the back is reached first)
function buildCells(base, k) {
  const [x, y, z] = base;
  let cur = [];
  for (let i = 0; i < W * H; i++) cur.push([x + sx(i), y - sy(i), z]);
  let done = 0;
  for (; done < k; done++) { const n = ringStep(cur); if (!n) break; cur = n; }
  return { cells: cur, k: done };
}
function rebuild() {
  const b = buildCells(hole.base, hole.k);
  cells = b.cells; hole.k = b.k;
  draw();
}

function ringForward() {
  const next = ringStep(cells);
  if (!next) return;
  hole.k++; cells = next; draw();
}

// one ring step back; when already flat, the flat view steps nearer
function ringBack() {
  if (hole.k === 0) { planeStep(-1); return; }
  hole.k--; rebuild();
}

// ---------- HUD ----------
const hud = { name: document.querySelector('#hud .name'), style: document.querySelector('#hud .style'), pos: document.querySelector('#hud .pos') };
function hudUpdate() {
  const c = cells[idx(0, 0)], id = imageAt(c);
  hud.name.textContent = id < 0 ? '' : meta.names[id].replace(/[-_]/g, ' ');
  hud.style.textContent = id < 0 ? '' : meta.styles[meta.style[id]].replace(/_/g, ' ');
  hud.pos.textContent = `${P.mode} · x ${c[0]} y ${c[1]} z ${c[2]} / ${G}`;
  drawMinimap();
}

// ---------- minimap: the current depth slice seen from the front, plus a depth bar ----------
const styleRGB = meta.styles.map((_, k) => {
  const h = (k * 0.618) % 1, f = n => { const t = (n + h * 12) % 12; return Math.round(255 * (0.55 - 0.65 * 0.45 * Math.max(-1, Math.min(t - 3, 9 - t, 1)))); };
  return [f(0), f(8), f(4)];
});
const mini = document.getElementById('minimap'), mctx = mini.getContext('2d');
let sliceZ = -1, sliceImg = null;
const mapMargin = () => Math.max(hx, hy) + 1;   // room around the volume for the screen frame
function drawMinimap() {
  const S = P.minimap;
  mini.style.display = S ? '' : 'none';
  // the slice shown is the depth of the centre image: it follows panning one ring at a time,
  // so a depth step continues from it without a jump
  const c = cells[idx(0, 0)], z = clampZ(c[2]);
  if (!S) { drawCube(c, z); drawLegend(z); return; }
  const bar = 14, pad = 6, dpr = devicePixelRatio || 1;
  if (mini.width !== (S + bar + pad) * dpr) {
    mini.width = (S + bar + pad) * dpr; mini.height = S * dpr;
    mini.style.width = `${S + bar + pad}px`; mini.style.height = `${S}px`; sliceZ = -1;
  }
  if (z !== sliceZ || !sliceImg || sliceImg.width !== G) {
    // one pixel per grid cell, coloured by the style of the image in it
    sliceImg = new ImageData(G, G); sliceZ = z;
    for (let x = 0; x < G; x++) for (let y = 0; y < G; y++) {
      const id = occ[(x * G + y) * G + z], o = ((G - 1 - y) * G + x) * 4;
      const rgb = id < 0 ? [22, 22, 26] : styleRGB[meta.style[id]];
      sliceImg.data.set([rgb[0], rgb[1], rgb[2], 255], o);
    }
  }
  mctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  mctx.clearRect(0, 0, S + bar + pad, S);
  const tmp = drawMinimap.tmp || (drawMinimap.tmp = document.createElement('canvas'));
  tmp.width = G; tmp.height = G; tmp.getContext('2d').putImageData(sliceImg, 0, 0);
  mctx.imageSmoothingEnabled = false;
  // a margin around the volume, wide enough for the screen frame when the center is at an edge
  const m = mapMargin(), k = S / (G + 2 * m);
  const X = x => (x + m) * k, Y = y => (G - 1 - y + m) * k;
  mctx.fillStyle = '#0e0e12'; mctx.fillRect(0, 0, S, S);
  mctx.globalAlpha = 0.85; mctx.drawImage(tmp, m * k, m * k, G * k, G * k); mctx.globalAlpha = 1;
  mctx.strokeStyle = 'rgba(255,255,255,.25)'; mctx.lineWidth = 1; mctx.strokeRect(m * k, m * k, G * k, G * k);
  // the screen as it really is: one square per screen cell, at its own 3D x / y, coloured by its image
  for (const q of cells) {
    if (q[0] < 0 || q[1] < 0 || q[0] >= G || q[1] >= G) continue;
    const id = imageAt(q), rgb = id < 0 ? [0, 0, 0] : styleRGB[meta.style[id]];
    mctx.fillStyle = `rgb(${rgb})`; mctx.fillRect(X(q[0]), Y(q[1]), k, k);
  }
  // what the screen covers, and the center cell
  mctx.strokeStyle = '#fff'; mctx.lineWidth = 1.5;
  mctx.strokeRect(X(c[0] - hx), Y(c[1] + hy), W * k, H * k);
  mctx.fillStyle = '#fff'; mctx.beginPath(); mctx.arc(X(c[0]) + k / 2, Y(c[1]) + k / 2, Math.max(2.5, k * 0.6), 0, 7); mctx.fill();
  // depth bar: whole depth, band = depths on screen, line = center
  const bx = S + pad;
  let zmin = Infinity, zmax = -Infinity;
  for (const q of cells) { zmin = Math.min(zmin, q[2]); zmax = Math.max(zmax, q[2]); }
  mctx.fillStyle = '#26262c'; mctx.fillRect(bx, 0, bar, S);
  mctx.fillStyle = 'rgba(150,170,220,.45)'; mctx.fillRect(bx, zmin / G * S, bar, Math.max(2, (zmax - zmin + 1) / G * S));
  mctx.fillStyle = '#fff'; mctx.fillRect(bx - 2, (z + 0.5) / G * S - 1, bar + 4, 2);
  drawCube(c, z);
  drawLegend(z);
}

// ---------- 3D cube: the volume, the current slice, the screen frame and the center ----------
const cube = document.getElementById('cube'), cctx = cube.getContext('2d');
function drawCube(c, z) {
  const S = P.cube;
  cube.style.display = S ? '' : 'none';
  if (!S) return;
  const dpr = devicePixelRatio || 1;
  if (cube.width !== S * dpr) { cube.width = cube.height = S * dpr; cube.style.width = cube.style.height = `${S}px`; }
  cctx.setTransform(dpr, 0, 0, dpr, 0, 0); cctx.clearRect(0, 0, S, S);
  const yaw = P.cubeYaw * Math.PI / 180, pitch = 0.42;
  // grid coords -> centered unit cube -> rotate (yaw around up, then pitch) -> screen; depth z goes away from the viewer
  const pr = (x, y, zz) => {
    let X = x / G - 0.5, Y = y / G - 0.5, Z = zz / G - 0.5;
    const x1 = X * Math.cos(yaw) + Z * Math.sin(yaw), z1 = -X * Math.sin(yaw) + Z * Math.cos(yaw);
    const y1 = Y * Math.cos(pitch) - z1 * Math.sin(pitch);
    return [S / 2 + x1 * S * 0.55, S / 2 - y1 * S * 0.55];
  };
  const poly = (pts, stroke, fill, w = 1) => {
    cctx.beginPath(); pts.forEach((q, i) => { const [u, v] = pr(...q); i ? cctx.lineTo(u, v) : cctx.moveTo(u, v); }); cctx.closePath();
    if (fill) { cctx.fillStyle = fill; cctx.fill(); }
    if (stroke) { cctx.strokeStyle = stroke; cctx.lineWidth = w; cctx.stroke(); }
  };
  const face = zz => [[0, 0, zz], [G, 0, zz], [G, G, zz], [0, G, zz]];
  poly(face(G), 'rgba(255,255,255,.25)');
  for (const [x, y] of [[0, 0], [G, 0], [G, G], [0, G]]) poly([[x, y, 0], [x, y, G]], 'rgba(255,255,255,.25)');
  // current slice, then the front face over it
  poly(face(z + 0.5), 'rgba(150,170,220,.8)', 'rgba(150,170,220,.18)');
  poly(face(0), 'rgba(255,255,255,.45)');
  // screen frame on the slice (clipped to the volume) and the center
  const cl = v => Math.max(0, Math.min(G, v));
  const x0 = cl(c[0] - hx), x1 = cl(c[0] + hx + 1), y0 = cl(c[1] - hy), y1 = cl(c[1] + hy + 1);
  poly([[x0, y0, z + 0.5], [x1, y0, z + 0.5], [x1, y1, z + 0.5], [x0, y1, z + 0.5]], '#fff', 'rgba(255,255,255,.15)', 1.5);
  const [u, v] = pr(c[0] + 0.5, c[1] + 0.5, z + 0.5);
  cctx.fillStyle = '#fff'; cctx.beginPath(); cctx.arc(u, v, 3, 0, 7); cctx.fill();
  cctx.fillStyle = '#8a8a96'; cctx.font = '10px system-ui';
  const [fu, fv] = pr(0, 0, 0); cctx.fillText('front', fu - 10, fv + 12);
}

// ---------- legend: the styles of the current slice, most common first ----------
const legend = document.getElementById('legend');
let legendKey = '';
function drawLegend(z) {
  const key = `${z},${G},${P.legend},${P.style},${P.density}`;
  if (key === legendKey) return;
  legendKey = key;
  if (!P.legend) { legend.innerHTML = ''; return; }
  const count = new Map();
  for (let x = 0; x < G; x++) for (let y = 0; y < G; y++) {
    const id = occ[(x * G + y) * G + z]; if (id < 0) continue;
    const st = meta.style[id]; count.set(st, (count.get(st) || 0) + 1);
  }
  const rows = [...count].sort((a, b) => b[1] - a[1]).slice(0, P.legend);
  legend.innerHTML = rows.map(([st, n]) => `<div><i style="background:rgb(${styleRGB[st]})"></i>${meta.styles[st].replace(/_/g, ' ')}<span class="num">${n}</span></div>`).join('');
}

// ---------- input ----------
const ACTIONS = {
  q: () => pan(-1, 0), a: () => pan(-1, 0), ArrowLeft: () => pan(-1, 0),
  d: () => pan(1, 0), ArrowRight: () => pan(1, 0),
  z: () => pan(0, -1), w: () => pan(0, -1),
  s: () => pan(0, 1),
  ArrowUp: () => (P.mode === 'rings' ? ringForward() : planeStep(1)),
  ArrowDown: () => (P.mode === 'rings' ? ringBack() : planeStep(-1)),
};
const held = new Map();
const panel = document.getElementById('panel');
function keyName(e) { return e.key.length === 1 ? e.key.toLowerCase() : e.key; }
addEventListener('keydown', e => {
  const t = document.activeElement;
  if (t && t.tagName === 'SELECT') return;
  if (e.key === 'Tab') { e.preventDefault(); panel.classList.toggle('hidden'); return; }
  const k = keyName(e);
  if (k === 'r') { resetCells(); return; }
  if (k === ' ') { e.preventDefault(); P.mode = P.mode === 'rings' ? 'plane' : 'rings'; saveParams(P, STORE); buildPanel(panel, P, onParam, SCHEMA); hudUpdate(); return; }
  const act = ACTIONS[k];
  if (!act || e.metaKey || e.ctrlKey || e.altKey) return;
  e.preventDefault();
  if (t && t !== document.body) t.blur();
  if (held.has(k)) return;
  act();
  held.set(k, setInterval(act, Math.max(P.hold, 40)));
});
addEventListener('keyup', e => {
  if (e.key === 'Meta') { for (const t of held.values()) clearInterval(t); held.clear(); }
  const k = keyName(e); clearInterval(held.get(k)); held.delete(k); });
addEventListener('blur', () => { for (const t of held.values()) clearInterval(t); held.clear(); });

// ---------- params ----------
let timer = 0;
function onParam(key, kind) {
  saveParams(P, STORE);
  clearTimeout(timer);
  timer = setTimeout(() => {
    if (kind === 'layout') { layout(); legendKey = ''; sliceZ = -1; sliceImg = null; resetCells(); }
    else if (kind === 'style') {
      document.body.style.background = P.bg;
      for (const el of els) el.classList.toggle('cover', P.cover);
      draw();
    }
    else if (kind === 'view') { setupView(); rebuild(); }
    else hudUpdate();
  }, kind === 'layout' ? 150 : 30);
}
// a flat view centred on c
function recenter(c) {
  if (!c) return;
  const x = Math.max(0, Math.min(G - 1, c[0])), y = Math.max(0, Math.min(G - 1, c[1])), z = clampZ(c[2]);
  hole = { base: [x, y, z], k: 0 };
  rebuild();
}
buildPanel(panel, P, onParam, SCHEMA);

// click the minimap to jump there: the square picks x / y, the bar picks depth
mini.addEventListener('pointerdown', e => {
  const r = mini.getBoundingClientRect(), pad = 4;   // canvas CSS padding
  const px = e.clientX - r.left - pad, py = e.clientY - r.top - pad, S = P.minimap;
  const c = cells[idx(0, 0)].slice();
  const m = mapMargin(), k = S / (G + 2 * m);
  if (px < S) { c[0] = Math.floor(px / k) - m; c[1] = G - 1 - (Math.floor(py / k) - m); }
  else c[2] = Math.floor(py / S * G);
  for (let a = 0; a < 3; a++) c[a] = Math.max(0, Math.min(G - 1, c[a]));
  recenter(c);
});
addEventListener('resize', () => { setupView(); rebuild(); });

layout(); setupView(); resetCells();
