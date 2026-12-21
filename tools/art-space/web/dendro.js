// Cluster map: a flat grid of groups cut from a binary cluster tree (tree.bin, see tree.py).
// A map shows some groups of the tree (its roots) split into about P.groups subgroups: the
// biggest (or most spread out) group is split in two until there are enough (DendroMap's
// "max node count" cut). Subgroups are laid out in tree order along a space-filling
// curve, so groups that are close in the tree sit close on the map.
// Going deeper opens the selected groups as a new map (the highlighted group when none is
// selected), centred on the subgroup that holds the image you were looking at; going back
// reopens the parent map on the group you left.
import { loadParams, saveParams, buildPanel } from './params.js';
import { gilbert } from './gilbert.js';
import { createTree3D } from './tree3d.js';

const SCHEMA = [
  { group: 'View' },
  { key: 'theme', label: 'theme', type: 'select', options: ['dark', 'light'], def: 'dark', apply: 'style' },
  { key: 'size', label: 'image size (px)', type: 'range', min: 40, max: 400, step: 2, def: 150, apply: 'view' },
  { key: 'gap', label: 'gap (px)', type: 'range', min: 0, max: 30, step: 1, def: 8, apply: 'view' },
  { key: 'ratio', label: 'real image ratio', type: 'check', def: false, apply: 'map' },
  { key: 'cover', label: 'fill cells (crop)', type: 'check', def: true, apply: 'style' },
  { key: 'showCount', label: 'group sizes', type: 'check', def: true, apply: 'style' },
  { key: 'bg', label: 'background', type: 'color', def: '#0b0b0e', apply: 'style' },
  { key: 'minimap', label: 'minimap size', type: 'range', min: 0, max: 400, step: 10, def: 180, apply: 'none' },
  { key: 'tree3d', label: '3D tree size', type: 'range', min: 0, max: 500, step: 10, def: 260, apply: 'none' },
  { key: 'legend', label: 'style legend (rows)', type: 'range', min: 0, max: 27, step: 1, def: 6, apply: 'none' },

  { group: 'Map' },
  { key: 'fill', label: 'cells per map', type: 'select', options: ['one group per screen cell', 'groups per map'], def: 'one group per screen cell', apply: 'map' },
  { key: 'groups', label: 'groups per map', type: 'range', min: 4, max: 600, step: 1, def: 80, apply: 'map' },
  { key: 'zones', label: 'cluster boxes (0 = none)', type: 'range', min: 0, max: 60, step: 1, def: 0, apply: 'style' },
  { key: 'split', label: 'split first', type: 'select', options: ['largest', 'most spread'], def: 'largest', apply: 'map' },

  { group: 'Motion' },
  { key: 'hold', label: 'repeat when held (ms)', type: 'range', min: 40, max: 1000, step: 10, def: 160, apply: 'none' },
];
const STORE = 'art-space-dendro-v1';

const D = 'data/';   // relative, so the page also works under a GitHub Pages subpath
const [meta, buf] = await Promise.all([
  fetch(D + 'meta.json').then(r => r.json()),
  fetch(D + 'tree.bin').then(r => { if (!r.ok) throw new Error('tree.bin missing: run tree.py'); return r.arrayBuffer(); }),
]);
const P = loadParams(SCHEMA, STORE);
// width / height of each image (aspect.f32 from bake.py); only the local bake has it
const aspect = await fetch(D + 'aspect.f32').then(r => (r.ok ? r.arrayBuffer() : null)).then(b => (b && b.byteLength === meta.names.length * 4 ? new Float32Array(b) : null), () => null);
if (!aspect) SCHEMA.splice(SCHEMA.findIndex(s => s.key === 'ratio'), 1);
const ratioOn = () => !!(aspect && P.ratio && !flat);
const clampAsp = a => Math.min(4, Math.max(0.25, a || 1));
// the mean image shape (width / height): with real ratios a screen cell is that wide, so a typical
// row of images is as wide as the screen when it is as tall as a cell
const ASP = aspect ? Float32Array.from(aspect, clampAsp).reduce((s, v) => s + v, 0) / aspect.length : 1;

// ---------- tree ----------
// ids: 0..n-1 images, n..n+m-1 internal nodes; every node is the range [start, start + size) of `order`
const [n, ROOT, m] = new Int32Array(buf, 0, 3);
const arr = k => new Int32Array(buf, 12 + k * m * 4, m);
const L = arr(0), R = arr(1), SZ = arr(2), REP = arr(3), ST = arr(4);
const SSE = new Float32Array(buf, 12 + 5 * m * 4, m);
const order = new Int32Array(buf, 12 + 6 * m * 4, n);
const posOf = new Int32Array(n); order.forEach((id, i) => { posOf[id] = i; });
const size = v => (v < n ? 1 : SZ[v - n]);
const rep = v => (v < n ? v : REP[v - n]);
const start = v => (v < n ? posOf[v] : ST[v - n]);
const holds = (v, p) => p >= start(v) && p < start(v) + size(v);

// a level: its roots, in tree order
const lvSize = roots => roots.reduce((k, v) => k + size(v), 0);
const lvRep = roots => rep(roots.reduce((a, b) => (size(b) > size(a) ? b : a)));   // the image of the biggest root

// split the group with the biggest key in two until there are `count` groups (images never split)
function cut(roots, count) {
  const key = P.split === 'most spread' ? (u => SSE[u - n]) : size;
  const pool = roots.slice();
  while (pool.length < count) {
    let best = -1, bk = -1;
    for (let i = 0; i < pool.length; i++) { const u = pool[i]; if (u >= n && key(u) > bk) { bk = key(u); best = i; } }
    if (best < 0) break;
    const u = pool[best]; pool[best] = L[u - n]; pool.push(R[u - n]);
  }
  return pool.sort((a, b) => start(a) - start(b));
}

// ---------- maps ----------
// "one group per screen cell": the screen holds only whole cells, and a map has exactly one group per cell
// (fewer when the group runs out of images). There is no panning: the keys move the highlight.
// A full map wraps around at its edges, so it can be shown centred on any of its cells.
// Otherwise ("groups per map") a map has P.groups groups, plain edges, and the view pans over it.
const fixed = () => P.fill === 'one group per screen cell';
const K = (x, y) => x + ',' + y;
const mod = (a, b) => ((a % b) + b) % b;
// a map close to the window's shape; groups follow the curve, the tail of the last row stays empty
function dims(count) {
  if (fixed()) {   // a small map must fit on the screen: at most MW columns and MH rows
    const c = Math.max(Math.ceil(count / MH), Math.min(count, MW, Math.round(Math.sqrt(count * MW / MH))));
    return [c, Math.ceil(count / c)];
  }
  const c = Math.min(count, Math.max(1, Math.round(Math.sqrt(count * VW() / innerHeight))));
  return [c, Math.ceil(count / c)];
}
const maps = new Map();   // roots -> map, until the map settings change
function mapOf(roots) {
  const key = roots.join(',');
  if (maps.has(key)) return maps.get(key);
  const total = fixed() ? MW * MH : P.groups;
  const groups = cut(roots, total);
  const wrap = fixed() && groups.length === MW * MH;
  const [cols, rows] = wrap ? [MW, MH] : dims(groups.length), curve = gilbert(cols, rows);
  const grid = new Map(), cell = new Map();
  groups.forEach((g, i) => { grid.set(K(...curve[i]), g); cell.set(g, curve[i]); });
  const mp = { roots, groups, cols, rows, grid, cell, wrap };
  maps.set(key, mp);
  return mp;
}
// the cell of the group holding position p of the order
function cellHolding(mp, p) {
  for (const g of mp.groups) if (holds(g, p)) return mp.cell.get(g).slice();
  return [0, 0];
}

// state: the roots of each level from the top down to the current map, the map cell at the screen
// centre (cam), and the highlight as an offset from the screen centre (always 0, 0 when the view pans)
let path = [[ROOT]], cam = [0, 0], sel = [0, 0];
let saved = [];   // saved[i]: { cam, sel } of map i when we went deeper from it
const top = () => path[path.length - 1];
const here = () => mapOf(top());
const hiGroup = () => groupAt(cam[0] + sel[0], cam[1] + sel[1]);
const groupAt = (x, y) => { const mp = here(); return mp.wrap ? mp.grid.get(K(mod(x, mp.cols), mod(y, mp.rows))) : mp.grid.get(K(x, y)); };

// ---------- flat plane (F): every image of the current map, one per cell ----------
// The images in tree order along the same kind of curve, so each group of the map is one compact
// patch; lines show where one group of the map ends and the next begins. The view pans over it.
let flat = null;
function flatOf(roots) {
  const k = lvSize(roots), mp = mapOf(roots);
  const cols = Math.min(k, Math.max(1, Math.round(Math.sqrt(k * VW() / innerHeight)))), rows = Math.ceil(k / cols);
  const curve = gilbert(cols, rows), img = new Int32Array(cols * rows).fill(-1), grp = new Int32Array(cols * rows).fill(-1);
  const at = new Int32Array(n).fill(-1);   // order position -> cell
  let i = 0;
  mp.groups.forEach((g, gi) => {   // the map's groups split the roots in tree order
    for (let q = start(g); q < start(g) + size(g); q++, i++) {
      const c = curve[i][1] * cols + curve[i][0];
      img[c] = order[q]; grp[c] = gi; at[q] = c;
    }
  });
  // overview for the minimap: one pixel per image, coloured by its style
  const pic = document.createElement('canvas'); pic.width = cols; pic.height = rows;
  const data = new ImageData(cols, rows);
  img.forEach((v, c) => data.data.set([...(v < 0 ? [14, 14, 18] : styleRGB[meta.style[v]]), 255], c * 4));
  pic.getContext('2d').putImageData(data, 0, 0);
  return { roots, k, cols, rows, img, grp, at, pic };
}
const inFlat = (x, y) => x >= 0 && y >= 0 && x < flat.cols && y < flat.rows;
const flatAt = (x, y) => (inFlat(x, y) ? flat.img[y * flat.cols + x] : -1);
const flatGrp = (x, y) => (inFlat(x, y) ? flat.grp[y * flat.cols + x] : -1);

// ---------- screen ----------
const view = document.getElementById('view');
const side = document.getElementById('side');
const SB = () => side.offsetWidth;   // the info column: the images get the rest of the window
const VW = () => innerWidth - SB();
const SIDE_IN = () => side.clientWidth - 16;
let W = 0, H = 0, hx = 0, hy = 0, els = [];
let MW = 1, MH = 1;   // the screen of a "one group per screen cell" map: whole cells only
let cs = 0, csx = 0, csy = 0, offX = 0, offY = 0;   // cell size (csx × csy on screen: a one-screen map stretches its cells to fill it) and where the grid starts on the window
function setupView() {
  // at least 3 × 3 cells, even in a tiny window (a 1-cell map would only hold the group itself)
  const size = Math.max(16, Math.min(P.size, VW() / 3, innerHeight / 3));
  const oddDown = k => Math.max(3, k % 2 ? k : k - 1);
  MW = oddDown(Math.floor(VW() / (size * (ratioOn() ? ASP : 1)))); MH = oddDown(Math.floor(innerHeight / size));
  view.style.setProperty('--gap', `${P.gap}px`);
  cs = size;
  if (fixed() && !flat) {
    // only whole cells, odd counts for a centre cell, stretched a little to fill the window
    W = MW; H = MH;
    csx = VW() / W; csy = innerHeight / H; cs = Math.min(csx, csy);
  } else {
    // enough cells to cover the window (edge cells are cut)
    const odd = k => (k % 2 ? k : k + 1);
    const a = ratioOn() ? ASP : 1;
    W = odd(Math.ceil(VW() / (size * a))); H = odd(Math.ceil(innerHeight / size));
    csx = cs * a; csy = cs;
  }
  hx = (W - 1) / 2; hy = (H - 1) / 2;
  offX = SB() + (VW() - W * csx) / 2; offY = (innerHeight - H * csy) / 2;
  view.innerHTML = ''; els = [];
  for (let i = 0; i < W * H; i++) {
    const el = document.createElement('div');
    el.className = 'cell';
    const sw = csx - P.gap, sh = csy - P.gap;
    el.grid = el.base = [offX - SB() + (i % W) * csx + P.gap / 2, offY + Math.floor(i / W) * csy + P.gap / 2, sw, sh];
    place(el, 0, 0, 0, 0);
    const im = document.createElement('img'); im.decoding = 'sync'; im.draggable = false;
    const c = document.createElement('span'); c.className = 'count num';
    const edge = document.createElement('span'); edge.className = 'edge';
    const pick = document.createElement('span'); pick.className = 'pick';
    const seen = document.createElement('span'); seen.className = 'seen';
    el.append(im, c, edge, pick, seen);
    el.parts = { img: im, count: c, edge, pick, seen };
    const sx = (i % W) - hx, sy = Math.floor(i / W) - hy;
    el.onclick = () => {
      if (mouseMode()) return;   // handled by the pointer events below
      if (flat) { if (sx || sy) flatMove(cam[0] + sx, cam[1] + sy); else leaveFlat(true); }
      else if (sx === sel[0] && sy === sel[1]) deeper();
      else if (fixed()) select(sx, sy);
      else moveTo(cam[0] + sx, cam[1] + sy);
    };
    view.append(el); els.push(el);
  }
}

// a cell at its grid place, pulled in by l t r b px on each side
function place(el, l, t, r, b) {
  const [x, y, w, h] = el.base;
  Object.assign(el.style, { left: `${x + l}px`, top: `${y + t}px`, width: `${w - l - r}px`, height: `${h - t - b}px` });
  // the zone line runs down the middle of the gutter
  const e = el.parts?.edge, g = P.gap / 2;
  if (e) Object.assign(e.style, { left: `${-(g + l)}px`, top: `${-(g + t)}px`, right: `${-(g + r)}px`, bottom: `${-(g + b)}px` });
}
// where each screen cell sits (el.base, view coordinates, gap excluded). Square cells by default.
// With the real image ratio, every screen row is a justified row: its cells are as wide as their
// images at one row height, centred. A row is at most as tall as fills the grid width; within that,
// the rows share the grid height as evenly as they can (the shortest rows give their spare height
// to the others). No image is cropped and little space is lost.
function layoutCells() {
  if (nestedOn()) { nestedLayout(); return; }
  boxes.innerHTML = '';
  if (!ratioOn()) { els.forEach(el => { el.base = el.grid; }); return; }
  const gw = W * csx, gh = H * csy, g2 = P.gap / 2, rows = [];
  let total = 0;
  for (let r = 0; r < H; r++) {
    const a = [];
    for (let c = 0; c < W; c++) {
      const g = groupAt(cam[0] + c - hx, cam[1] + r - hy);
      a.push(g === undefined ? ASP : clampAsp(aspect[rep(g)]));
    }
    const ih = Math.max(1, gw - W * P.gap) / a.reduce((x, y) => x + y, 0);   // image height of a full-width row
    rows.push({ a, ih }); total += ih;
  }
  // every row gets min(its full-width height, t), t such that the rows fill the height
  const room = Math.max(1, gh - H * P.gap), caps = rows.map(r => r.ih).sort((x, y) => x - y);
  let t = Infinity;
  if (total > room) {
    let used = 0;
    for (let i = 0; i < H; i++) {
      const tt = (room - used) / (H - i);
      if (tt <= caps[i]) { t = tt; break; }
      used += caps[i];
    }
  }
  const hs = rows.map(r => Math.min(r.ih, t));
  let y = offY + Math.max(0, (room - hs.reduce((x, v) => x + v, 0)) / 2);
  rows.forEach(({ a }, r) => {
    const h = hs[r], rowW = a.reduce((s, v) => s + v * h + P.gap, 0);
    let x = offX - SB() + (gw - rowW) / 2;
    a.forEach((v, c) => { els[r * W + c].base = [x + g2, y + g2, v * h, h]; x += v * h + P.gap; });
    y += h + P.gap;
  });
}
// nested boxes: the screen is cut like the tree, one box per split holding its two halves side by
// side (cut across the longer side, in proportion to how many groups each half holds), each box
// framed and labelled with its image count, the groups as cells inside the innermost boxes
const boxes = document.createElement('div'); boxes.id = 'boxes';
let boxRects = [];   // [x, y, w, h, node] of each drawn box, outer boxes first
const nestedOn = () => P.zones > 0 && !flat;
function nestedLayout() {
  const at = new Map();   // group -> screen cell index (first copy only)
  els.forEach((el, i) => {
    const g = groupAt(cam[0] + (i % W) - hx, cam[1] + Math.floor(i / W) - hy);
    if (g !== undefined && !at.has(g)) at.set(g, i);
    el.base = [-9999, -9999, 0, 0];
  });
  const inMap = new Set(here().groups);
  // the tree under the roots, cut down to the groups on screen; a split with one half off screen passes through
  const build = v => {
    if (inMap.has(v) || v < n) return at.has(v) ? { g: v, k: 1 } : null;
    const a = build(L[v - n]), b = build(R[v - n]);
    if (!a || !b) return a || b;
    return { v, kids: [a, b], k: a.k + b.k };
  };
  const tops = top().map(build).filter(Boolean);
  // the boxed clusters: the roots split top-down (biggest first) into P.zones groups, and every
  // split above them, up to the map's own roots
  const clusters = cut(top(), P.zones), boxed = new Set();
  for (const c of clusters) for (const r of top()) {
    let v = r;
    while (v >= n && holds(v, start(c))) {
      boxed.add(v);
      if (v === c) break;
      v = holds(L[v - n], start(c)) ? L[v - n] : R[v - n];
    }
  }
  const root = tops.length === 1 ? tops[0] : tops.reduce((a, b) => ({ v: -1, kids: [a, b], k: a.k + b.k }));
  const PAD = 4, HEAD = 15, g2 = P.gap / 2;
  let html = '';
  boxRects = [];
  const box = (t, x, y, w, h, depth) => {
    if (t.g !== undefined) { els[at.get(t.g)].base = [x + g2, y + g2, Math.max(1, w - P.gap), Math.max(1, h - P.gap)]; return; }
    const label = boxed.has(t.v) && w > 90 && h > 40;
    if (boxed.has(t.v)) {
      boxRects.push([x, y, w, h, t.v]);
      html += `<div class="box" data-i="${boxRects.length - 1}" style="left:${x}px;top:${y}px;width:${w}px;height:${h}px;--d:${depth}">` +
        (label ? `<span><b class="num">${size(t.v).toLocaleString('en')}</b> images</span>` : '') + '</div>';
      x += PAD; w -= 2 * PAD; h -= PAD + (label ? HEAD : PAD); y += label ? HEAD : PAD;
    }
    const [a, b] = t.kids, f = a.k / t.k;
    if (w >= h) { const c = Math.round(w * f); box(a, x, y, c, h, depth + 1); box(b, x + c, y, w - c, h, depth + 1); }
    else { const c = Math.round(h * f); box(a, x, y, w, c, depth + 1); box(b, x, y + c, w, h - c, depth + 1); }
  };
  if (root) box(root, 4, 4, VW() - 8, innerHeight - 8, 0);
  boxes.innerHTML = html;
  if (boxes.parentNode !== view) view.prepend(boxes);
  hotBox();
}
// the screen cell (offset from the centre) whose place, gap included, holds a window point
function cellAt(x, y) {
  x -= SB();
  const i = els.findIndex(el => { const [l, t, w, h] = el.base, g = P.gap / 2; return x >= l - g && x < l + w + g && y >= t - g && y < t + h + g; });
  return i < 0 ? null : [(i % W) - hx, Math.floor(i / W) - hy];
}
// light mode ignores the background colour param (a dark default would defeat it)
const light = () => P.theme === 'light';
const bg = () => (light() ? '#ecebe6' : P.bg);
const fg = () => (light() ? '#1d1712' : '#fff');
const thumb = id => `${D}thumbs/${id}.jpg`;
function draw() {
  document.body.classList.toggle('light', light());
  document.body.style.background = bg();
  view.classList.toggle('nocount', !P.showCount);
  view.style.display = flat ? 'none' : ''; fc.style.display = flat ? '' : 'none';
  if (flat) { renderFlat(); hudUpdate(); return; }
  layoutCells();
  view.classList.toggle('ratio', ratioOn());
  els.forEach((el, i) => {
    const g = groupAt(cam[0] + (i % W) - hx, cam[1] + Math.floor(i / W) - hy), { img, count, edge } = el.parts;
    el.classList.toggle('off', g === undefined);
    el.classList.toggle('group', g !== undefined && g >= n);
    el.classList.toggle('cover', P.cover);
    el.classList.toggle('center', (i % W) - hx === sel[0] && Math.floor(i / W) - hy === sel[1]);
    place(el, 0, 0, 0, 0);
    showPick(el, g);
    el.parts.seen.className = 'seen' + (g === undefined ? '' : seenOf(g));
    if (g === undefined) { img.removeAttribute('src'); img.style.visibility = 'hidden'; count.textContent = ''; return; }
    const src = thumb(rep(g));
    if (img.getAttribute('src') !== src) img.src = src;
    img.style.visibility = '';
    // the group's size; how many of them are selected when only some are
    const k = picked(g);
    count.textContent = g < n ? '' : (k && k < size(g) ? `${k.toLocaleString('en')} / ` : '') + size(g).toLocaleString('en');
  });
  hudUpdate();
  setTimeout(preload, 0);
}
// keep what the next move shows decoded: the cells around the screen, and the map inside the centre group
const cache = new Map();
function want(id) {
  if (cache.has(id)) { const v = cache.get(id); cache.delete(id); cache.set(id, v); return; }
  const im = new Image(); im.decoding = 'async'; im.src = thumb(id); im.decode().catch(() => {});
  cache.set(id, im);
  while (cache.size > 2000) cache.delete(cache.keys().next().value);
}
function preload() {
  if (flat) return;   // the flat canvas loads what it shows
  for (let y = -hy - 2; y <= hy + 2; y++) for (let x = -hx - 2; x <= hx + 2; x++) {
    const g = groupAt(cam[0] + x, cam[1] + y); if (g !== undefined) want(rep(g));
  }
  const nx = nextLevel();
  if (nx) {
    const mp = mapOf(nx.roots), c = cellHolding(mp, nx.p);
    for (const [k, u] of mp.grid) { const [x, y] = k.split(',').map(Number); if (Math.abs(x - c[0]) <= hx + 1 && Math.abs(y - c[1]) <= hy + 1) want(rep(u)); }
  }
}

// ---------- moves ----------
function moveTo(x, y) {
  const mp = here();
  if (mp.wrap) { x = mod(x, mp.cols); y = mod(y, mp.rows); }
  else { x = Math.max(0, Math.min(mp.cols - 1, x)); y = Math.max(0, Math.min(mp.rows - 1, y)); }
  if (groupAt(x, y) === undefined) return;   // the empty tail of the last row
  if (x === cam[0] && y === cam[1]) return;
  cam = [x, y]; draw();
}
// move the highlight on a screen that does not pan
function select(x, y) {
  x = Math.max(-hx, Math.min(hx, x)); y = Math.max(-hy, Math.min(hy, y));
  if (groupAt(cam[0] + x, cam[1] + y) === undefined) return;
  if (x === sel[0] && y === sel[1]) return;
  sel = [x, y]; draw();
}
const pan = (dx, dy) => (flat ? flatMove(cam[0] + dx, cam[1] + dy) : fixed() ? select(sel[0] + dx, sel[1] + dy) : moveTo(cam[0] + dx, cam[1] + dy));

function flatMove(x, y) {
  x = Math.max(0, Math.min(flat.cols - 1, x)); y = Math.max(0, Math.min(flat.rows - 1, y));
  if (flatAt(x, y) < 0 || (x === cam[0] && y === cam[1])) return;
  cam = [x, y]; fx = x + 0.5; fy = y + 0.5; draw();
}
// F: flatten the current map into all its images, centred on the highlighted image
function toggleFlat() {
  if (flat) { leaveFlat(false); return; }
  const g = hiGroup();
  const p = g === undefined ? start(top()[0]) : posOf[rep(g)];
  const f = flatOf(top());
  f.saved = { cam: cam.slice(), sel: sel.slice(), p };
  flat = f; setupView();
  const c = f.at[p]; cam = [c % f.cols, Math.floor(c / f.cols)]; sel = [0, 0];
  fz = Math.max(minZoom(), Math.min(P.size, 400)); fx = cam[0] + 0.5; fy = cam[1] + 0.5;
  zoom('zoomOut'); draw();
}
// back to the map, the group holding the centre image highlighted; open: go into that group, centred on the image
function leaveFlat(open) {
  const id = flatAt(...cam), s = flat.saved, p = id < 0 ? s.p : posOf[id];
  flat = null; setupView();
  if (p === s.p) { cam = s.cam; sel = s.sel; } else openAt(p);
  if (open && deeper(p)) return;
  zoom('zoomIn'); draw();
}

// show the current map with the group holding order position p highlighted, in the centre if it can be
function openAt(p) {
  const mp = here(), c = cellHolding(mp, p);
  if (!fixed() || mp.wrap) { cam = c; sel = [0, 0]; return; }
  // a map smaller than the screen: shown whole and centred, the highlight on the group
  cam = [Math.floor((mp.cols - 1) / 2), Math.floor((mp.rows - 1) / 2)];
  sel = [c[0] - cam[0], c[1] - cam[1]];
}

function zoom(cls) { view.classList.remove('zoomIn', 'zoomOut'); void view.offsetWidth; view.classList.add(cls); }
// what going deeper opens: the selected groups, or the highlighted group when none is selected,
// and the image position to centre on (the highlighted group's image when it is part of it)
function nextLevel() {
  const mp = here(), g = hiGroup(), picks = mp.groups.filter(u => picked(u) === size(u));
  let roots, p;
  if (picks.length) {
    roots = picks;
    p = g !== undefined && picks.includes(g) ? posOf[rep(g)] : posOf[lvRep(picks)];
  } else {
    if (g === undefined) return null;
    if (g < n) return null;
    roots = [g]; p = posOf[rep(g)];
  }
  // nothing left to split: the new map would be this one
  const nm = mapOf(roots);
  if (nm.groups.length === mp.groups.length && nm.groups.every((u, i) => u === mp.groups[i])) return null;
  return { roots, p };
}
// open the next level, centred on the subgroup holding image position p when it is inside it
function deeper(p) {
  const nx = nextLevel();
  if (!nx) return false;
  saved[path.length - 1] = { cam: cam.slice(), sel: sel.slice() };
  path.push(nx.roots); clearPick();
  openAt(typeof p === 'number' && nx.roots.some(v => holds(v, p)) ? p : nx.p);
  zoom('zoomIn'); draw();
  return true;
}
// the innermost box under a window point
// (never the map's own root: zooming into it would open this same map)
const boxAt = (cx, cy) => { const x = cx - SB(), r = top(); return boxRects.findLastIndex(([l, t, w, h, v]) => !r.includes(v) && x >= l && x < l + w && cy >= t && cy < t + h); };
// the box under the pointer looks hovered, over its images too (not with cmd / ctrl: then the image is the target)
let ptr = null;
function hotBox() {
  const i = ptr && !ptr.mod ? boxAt(ptr.x, ptr.y) : -1;
  for (const el of boxes.children) el.classList.toggle('hot', +el.dataset.i === i);
  view.classList.toggle('boxhot', i >= 0);   // the box is the target: no single-cell highlight
}
addEventListener('pointermove', e => { ptr = { x: e.clientX, y: e.clientY, mod: e.metaKey || e.ctrlKey }; hotBox(); });
const modKey = e => { if (ptr && (e.key === 'Meta' || e.key === 'Control')) { ptr.mod = e.type === 'keydown'; hotBox(); } };
addEventListener('keydown', modKey); addEventListener('keyup', modKey);
view.addEventListener('pointerleave', () => { ptr = null; hotBox(); });
// zoom into the innermost box under a window point: its cluster becomes the next map
function openBoxAt(cx, cy) {
  const b = boxRects[boxAt(cx, cy)];
  if (!b || flat) return false;
  const v = b[4], g = hiGroup();
  saved[path.length - 1] = { cam: cam.slice(), sel: sel.slice() };
  path.push([v]); clearPick();
  openAt(g !== undefined && holds(v, start(g)) ? posOf[rep(g)] : posOf[rep(v)]);
  zoom('zoomIn'); draw();
  return true;
}
view.addEventListener('click', e => { if (!mouseMode() && !e.target.closest('.cell')) openBoxAt(e.clientX, e.clientY); });
// back to the map `level` (0 = top), as it was when we left it
function goTo(level) {
  if (level < 0 || level >= path.length - 1) return;
  if (flat) { flat = null; setupView(); }
  const from = path[level + 1], s = saved[level];
  path = path.slice(0, level + 1); saved.length = level; clearPick();
  if (s) { cam = s.cam; sel = s.sel; } else openAt(start(from[0]));
  zoom('zoomOut'); draw();
}
const back = () => goTo(path.length - 2);

// ---------- HUD: centre image, path, minimap, style mix ----------
const styleRGB = meta.styles.map((_, k) => {
  const h = (k * 0.618) % 1, f = q => { const t = (q + h * 12) % 12; return Math.round(255 * (0.55 - 0.65 * 0.45 * Math.max(-1, Math.min(t - 3, 9 - t, 1)))); };
  return [f(0), f(8), f(4)];
});
const hud = { name: document.querySelector('#hud .name'), style: document.querySelector('#hud .style'), pos: document.querySelector('#hud .pos') };
const crumbs = document.getElementById('crumbs');
const help = document.getElementById('help'), HELP = help.textContent;
function hudUpdate() {
  const mp = here();
  let g, id;
  if (flat) {
    id = flatAt(...cam); const gi = flatGrp(...cam); g = gi < 0 ? undefined : mp.groups[gi];
    hud.pos.textContent = `level ${path.length - 1} · flat: all ${flat.k.toLocaleString('en')} images (F: back to the map) · `
      + `${g === undefined ? '' : `in a group of ${size(g).toLocaleString('en')} · `}cell ${cam[0]},${cam[1]}`;
  } else {
    g = hiGroup(); id = g === undefined ? -1 : rep(g);
    hud.pos.textContent = `level ${path.length - 1} · ${g === undefined ? '' : `group of ${size(g).toLocaleString('en')} · `}`
      + `map of ${mp.groups.length} groups (${mp.cols}×${mp.rows}) · cell ${mod(cam[0] + sel[0], mp.cols)},${mod(cam[1] + sel[1], mp.rows)}`;
  }
  hud.name.textContent = id < 0 ? '' : meta.names[id].replace(/[-_]/g, ' ');
  hud.style.textContent = id < 0 ? '' : meta.styles[meta.style[id]].replace(/_/g, ' ');
  crumbs.innerHTML = '';
  path.forEach((v, i) => {
    const c = document.createElement('div');
    c.className = 'crumb' + (i === path.length - 1 ? ' here' : '');
    c.classList.toggle('many', v.length > 1);
    c.innerHTML = `<img src="${thumb(lvRep(v))}"><span class="num">${lvSize(v).toLocaleString('en')}</span>`
      + (v.length > 1 ? `<span class="roots num">${v.length}</span>` : '');
    c.onclick = () => goTo(i);
    crumbs.append(c);
  });
  if (flat) drawFlatMinimap(); else drawMinimap(mp);
  tree3dEl.parentElement.style.display = P.tree3d ? '' : 'none';
  if (flat) tree3d.markCleared(top()); else tree3d.markCleared(mp.groups.filter(u => u < n));
  if (P.tree3d) { tree3d.resize(Math.min(P.tree3d, SIDE_IN() - 2), Math.min(P.tree3d, SIDE_IN() - 2)); tree3d.update(top(), mp.groups, g); }
  drawLegend(g);
  pickUpdate();
  help.textContent = flat
    ? 'drag: pan · scroll: zoom · hover: highlight · click: select / unselect · double-click: into its group · F / Esc: back to the map · Tab: menu'
    : mouseMode()
    ? 'hover: highlight · click: select · drag: add a rectangle · shift-drag: remove a rectangle · scroll: into the selection, else the hovered box (cmd/ctrl: the hovered image) / back out · click a box: into it · F: flatten · Tab: menu'
    : HELP;
}

const tree3dEl = document.getElementById('tree3d');
const tree3d = createTree3D(tree3dEl, { n, m, ROOT, L, R, size, start }, { store: STORE + '-explored' });
document.getElementById('forget').onclick = () => { tree3d.clearExplored(); draw(); };
// ' all': the group was opened as a map · ' in': a group inside it was
function seenOf(g) {
  if (g < n) return '';   // a single image: nothing to explore, no seen marks
  if (tree3d.cleared(g)) return ' done';
  if (tree3d.explored.has(g)) return ' all';
  const a = start(g), b = a + size(g);
  for (const v of tree3d.explored) if (start(v) >= a && start(v) + size(v) <= b) return ' in';
  return '';
}
const mini = document.getElementById('minimap'), mctx = mini.getContext('2d');
let miniK = 1;
function drawMinimap(mp) {
  const S = fixed() ? 0 : Math.min(P.minimap, SIDE_IN() - 10);   // no minimap when the screen is the whole map
  mini.style.display = S ? '' : 'none';
  if (!S) return;
  const k = miniK = S / Math.max(mp.cols, mp.rows), w = mp.cols * k, h = mp.rows * k, dpr = devicePixelRatio || 1;
  if (mini.width !== Math.round(w * dpr) || mini.height !== Math.round(h * dpr)) {
    mini.width = Math.round(w * dpr); mini.height = Math.round(h * dpr); mini.style.width = `${w}px`; mini.style.height = `${h}px`;
  }
  mctx.setTransform(dpr, 0, 0, dpr, 0, 0); mctx.clearRect(0, 0, w, h);
  // each group coloured by the style of its image, bigger groups brighter
  const big = Math.log(Math.max(...mp.groups.map(size)) + 1);
  for (const [key, g] of mp.grid) {
    const [x, y] = key.split(',').map(Number);
    mctx.globalAlpha = 0.35 + 0.65 * Math.log(size(g) + 1) / big;
    mctx.fillStyle = `rgb(${styleRGB[meta.style[rep(g)]]})`; mctx.fillRect(x * k, y * k, Math.max(1, k - 0.5), Math.max(1, k - 0.5));
  }
  mctx.globalAlpha = 1;
  mctx.strokeStyle = fg(); mctx.lineWidth = 1.5;
  if (!mp.wrap) mctx.strokeRect((cam[0] - hx) * k, (cam[1] - hy) * k, W * k, H * k);   // a wrapped map is the whole screen
  mctx.fillStyle = fg(); mctx.beginPath(); mctx.arc((cam[0] + 0.5) * k, (cam[1] + 0.5) * k, Math.max(2.5, k * 0.3), 0, 7); mctx.fill();
}
// the flat plane: one pixel per image, the screen frame and the centre
function drawFlatMinimap() {
  const S = Math.min(P.minimap, SIDE_IN() - 10), f = flat;
  mini.style.display = S ? '' : 'none';
  if (!S) return;
  const k = miniK = S / Math.max(f.cols, f.rows), w = f.cols * k, h = f.rows * k, dpr = devicePixelRatio || 1;
  if (mini.width !== Math.round(w * dpr) || mini.height !== Math.round(h * dpr)) {
    mini.width = Math.round(w * dpr); mini.height = Math.round(h * dpr); mini.style.width = `${w}px`; mini.style.height = `${h}px`;
  }
  mctx.setTransform(dpr, 0, 0, dpr, 0, 0); mctx.clearRect(0, 0, w, h);
  mctx.imageSmoothingEnabled = k < 1; mctx.drawImage(f.pic, 0, 0, w, h);
  mctx.strokeStyle = fg(); mctx.lineWidth = 1.5;
  const vw = VW() / fz, vh = innerHeight / fz;
  mctx.strokeRect((fx - vw / 2) * k, (fy - vh / 2) * k, vw * k, vh * k);
  mctx.fillStyle = fg(); mctx.beginPath(); mctx.arc((cam[0] + 0.5) * k, (cam[1] + 0.5) * k, 3, 0, 7); mctx.fill();
}
mini.addEventListener('pointerdown', e => {
  const r = mini.getBoundingClientRect(), pad = 4;
  const x = Math.floor((e.clientX - r.left - pad) / miniK), y = Math.floor((e.clientY - r.top - pad) / miniK);
  if (flat) flatMove(x, y); else moveTo(x, y);
});

// the styles inside the centre group, most common first
const legend = document.getElementById('legend');
function drawLegend(g) {
  if (!P.legend || g === undefined) { legend.innerHTML = ''; return; }
  const count = new Map(), a = start(g), k = size(g);
  for (let i = a; i < a + k; i++) { const st = meta.style[order[i]]; count.set(st, (count.get(st) || 0) + 1); }
  const rows = [...count].sort((p, q) => q[1] - p[1]).slice(0, P.legend);
  legend.innerHTML = `<div class="t">in this group</div>` + rows.map(([st, c]) =>
    `<div><i style="background:rgb(${styleRGB[st]})"></i>${meta.styles[st].replace(/_/g, ' ')}<span class="num">${c.toLocaleString('en')}</span></div>`).join('');
}

// ---------- selection ----------
// one flag per position of the order; a group is selected when all its images are, partly when some are
const chosen = new Uint8Array(n);
let prefix = new Int32Array(n + 1);   // prefix[i] = selected among order positions < i
function recount() { for (let i = 0; i < n; i++) prefix[i + 1] = prefix[i] + chosen[i]; }
const picked = v => prefix[start(v) + size(v)] - prefix[start(v)];
function setPicked(groups, on) {
  for (const g of groups) chosen.fill(on ? 1 : 0, start(g), start(g) + size(g));
  recount(); draw();
}
function showPick(el, g) {
  const k = g === undefined ? 0 : picked(g), all = k && k === size(g);
  el.parts.pick.className = 'pick' + (all ? ' all' : k ? ' some' : '');
  el.parts.pick.style.setProperty('--f', g === undefined ? 0 : k / size(g));
}
const pickInfo = document.getElementById('picked');
function pickUpdate() {
  const k = prefix[n];
  pickInfo.style.display = k ? '' : 'none';
  pickInfo.firstChild.textContent = `${k.toLocaleString('en')} image${k === 1 ? '' : 's'} selected `;
}
// a selection belongs to one map: changing level drops it
function clearPick() { if (prefix[n]) { chosen.fill(0); recount(); } }
pickInfo.querySelector('button').onclick = () => { clearPick(); draw(); };

// ---------- mouse ("one group per screen cell", not flat) ----------
// hover: highlight · click: select / unselect a group · drag: add a rectangle · shift-drag: remove one
// wheel up: into the selected groups, else the hovered box (cmd / ctrl: the hovered image) · wheel down: back out
const mouseMode = () => fixed() && !flat;
const rubber = document.getElementById('rubber');
let drag = null;
view.addEventListener('pointerdown', e => {
  if (!mouseMode() || e.button !== 0) return;
  e.preventDefault();   // no native image drag, no text selection
  drag = { x: e.clientX, y: e.clientY, remove: e.shiftKey, moved: false };
  view.setPointerCapture(e.pointerId);
});
view.addEventListener('pointermove', e => {
  if (!mouseMode()) return;
  if (!drag) {   // hover moves the highlight
    const c = cellAt(e.clientX, e.clientY);
    if (c && (c[0] !== sel[0] || c[1] !== sel[1]) && groupAt(cam[0] + c[0], cam[1] + c[1]) !== undefined) { sel = c; draw(); }
    return;
  }
  if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 6) return;
  drag.moved = true;
  const l = Math.min(drag.x, e.clientX), t = Math.min(drag.y, e.clientY);
  Object.assign(rubber.style, { display: 'block', left: `${l}px`, top: `${t}px`, width: `${Math.abs(e.clientX - drag.x)}px`, height: `${Math.abs(e.clientY - drag.y)}px` });
  rubber.classList.toggle('remove', drag.remove);
});
view.addEventListener('pointerup', e => {
  if (!drag) return;
  const d = drag; drag = null; rubber.style.display = 'none';
  if (!d.moved) {   // click: toggle the group under the pointer (or zoom into the box under it)
    const c = cellAt(e.clientX, e.clientY), g = c && groupAt(cam[0] + c[0], cam[1] + c[1]);
    if (!c) { openBoxAt(e.clientX, e.clientY); return; }
    if (g !== undefined && g !== null) setPicked([g], picked(g) < size(g));
    return;
  }
  // every cell the rectangle touches
  const l = Math.min(d.x, e.clientX) - SB(), r = Math.max(d.x, e.clientX) - SB();
  const t = Math.min(d.y, e.clientY), b = Math.max(d.y, e.clientY);
  const groups = [];
  els.forEach((el, i) => {
    const [x, y, w, h] = el.base;
    if (x > r || x + w < l || y > b || y + h < t) return;
    const g = groupAt(cam[0] + (i % W) - hx, cam[1] + Math.floor(i / W) - hy);
    if (g !== undefined) groups.push(g);
  });
  setPicked(groups, !d.remove);
});
view.addEventListener('dragstart', e => e.preventDefault());
view.addEventListener('pointercancel', () => { drag = null; rubber.style.display = 'none'; });
// one step per wheel gesture: trackpads send many small events
let wheelSum = 0, wheelQuiet = 0;
view.addEventListener('wheel', e => {
  if (!mouseMode()) return;
  e.preventDefault();
  const now = performance.now();
  if (now < wheelQuiet) return;
  wheelSum += e.deltaY;
  if (Math.abs(wheelSum) < 40) return;
  const c = cellAt(e.clientX, e.clientY);
  if (c && groupAt(cam[0] + c[0], cam[1] + c[1]) !== undefined) sel = c;
  // in: the selection when there is one, else the hovered image's group with cmd / ctrl,
  // else the innermost cluster box under the pointer (the hovered group when no box holds it)
  if (wheelSum >= 0) back();
  else if (prefix[n] || e.metaKey || e.ctrlKey || !openBoxAt(e.clientX, e.clientY)) deeper();
  wheelSum = 0; wheelQuiet = now + 350;
}, { passive: false });

// ---------- flat plane: one canvas, free zoom about the pointer and drag to pan ----------
const fc = document.getElementById('flatc'), fctx = fc.getContext('2d');
let fz = 1, fx = 0, fy = 0;   // cell size (px), and the point of the plane (in cells) at the centre of the view
const minZoom = () => 0.8 * Math.min(VW() / flat.cols, innerHeight / flat.rows);   // the whole plane, and a margin
const tex = new Map();   // id -> Image, most recently drawn last
function texOf(id) {
  let im = tex.get(id);
  if (im) { tex.delete(id); tex.set(id, im); }
  else {
    im = new Image(); im.decoding = 'async'; im.onload = schedule; im.src = thumb(id); tex.set(id, im);
    while (tex.size > 9000) tex.delete(tex.keys().next().value);
  }
  return im.complete && im.naturalWidth ? im : null;
}
let raf = 0;
function schedule() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (flat) renderFlat(); }); }
function renderFlat() {
  const w = VW(), h = innerHeight, dpr = devicePixelRatio || 1, f = flat;
  if (fc.width !== Math.round(w * dpr) || fc.height !== Math.round(h * dpr)) {
    fc.width = Math.round(w * dpr); fc.height = Math.round(h * dpr); fc.style.width = `${w}px`; fc.style.height = `${h}px`;
  }
  const c = fctx; c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.fillStyle = bg(); c.fillRect(0, 0, w, h);
  const x0 = fx - w / 2 / fz, y0 = fy - h / 2 / fz, sx = X => (X - x0) * fz, sy = Y => (Y - y0) * fz;
  // far away: one coloured pixel per image (its style)
  c.imageSmoothingEnabled = false; c.drawImage(f.pic, sx(0), sy(0), f.cols * fz, f.rows * fz);
  const a0 = Math.max(0, Math.floor(x0)), a1 = Math.min(f.cols - 1, Math.floor(x0 + w / fz));
  const b0 = Math.max(0, Math.floor(y0)), b1 = Math.min(f.rows - 1, Math.floor(y0 + h / fz));
  const gap = fz >= 30 ? Math.min(P.gap, fz * 0.06) : 0, inner = fz - gap;
  c.imageSmoothingEnabled = true;
  if (fz >= 12 && (a1 - a0 + 1) * (b1 - b0 + 1) < 8000) {
    for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
      const id = f.img[y * f.cols + x];
      if (id < 0) continue;
      const px = sx(x) + gap / 2, py = sy(y) + gap / 2, im = texOf(id);
      if (!im) continue;   // still loading: its style colour shows
      if (gap) { c.fillStyle = bg(); c.fillRect(sx(x), sy(y), fz, fz); }
      const iw = im.naturalWidth, ih = im.naturalHeight;
      if (P.cover) { const q = Math.min(iw, ih); c.drawImage(im, (iw - q) / 2, (ih - q) / 2, q, q, px, py, inner, inner); }
      else { const r = Math.min(inner / iw, inner / ih); c.drawImage(im, px + (inner - iw * r) / 2, py + (inner - ih * r) / 2, iw * r, ih * r); }
    }
  }
  // selected images
  if (prefix[n]) {
    c.fillStyle = 'rgba(92,255,138,.28)'; c.strokeStyle = light() ? '#0d8a3a' : '#5cff8a'; c.lineWidth = fz >= 12 ? 2 : 0;
    for (let y = b0; y <= b1; y++) for (let x = a0; x <= a1; x++) {
      const id = f.img[y * f.cols + x];
      if (id >= 0 && chosen[posOf[id]]) { c.fillRect(sx(x), sy(y), fz, fz); if (fz >= 12) c.strokeRect(sx(x) + gap / 2 + 1, sy(y) + gap / 2 + 1, inner - 2, inner - 2); }
    }
  }
  // the highlighted image
  if (flatAt(...cam) >= 0) {
    c.strokeStyle = '#ff7a1a'; c.lineWidth = 2; c.strokeRect(sx(cam[0]) - 2, sy(cam[1]) - 2, fz + 4, fz + 4);
    c.strokeStyle = '#ff2a3a'; c.lineWidth = 3; const t = Math.min(16, fz / 2 + 4), X = sx(cam[0]) - 5, Y = sy(cam[1]) - 5, Z = fz + 10;
    c.beginPath(); c.moveTo(X, Y + t); c.lineTo(X, Y); c.lineTo(X + t, Y); c.moveTo(X + Z, Y + Z - t); c.lineTo(X + Z, Y + Z); c.lineTo(X + Z - t, Y + Z); c.stroke();
  }
}
const flatCell = e => { const r = fc.getBoundingClientRect(); return [Math.floor(fx + (e.clientX - r.left - r.width / 2) / fz), Math.floor(fy + (e.clientY - r.top - r.height / 2) / fz)]; };
let fdrag = null;
fc.addEventListener('pointerdown', e => {
  if (e.button !== 0) return;
  e.preventDefault(); fc.setPointerCapture(e.pointerId);
  fdrag = { x: e.clientX, y: e.clientY, fx, fy, moved: false };
});
fc.addEventListener('pointermove', e => {
  if (fdrag) {
    if (!fdrag.moved && Math.hypot(e.clientX - fdrag.x, e.clientY - fdrag.y) < 4) return;
    fdrag.moved = true; fc.style.cursor = 'grabbing';
    fx = fdrag.fx - (e.clientX - fdrag.x) / fz; fy = fdrag.fy - (e.clientY - fdrag.y) / fz;
    renderFlat(); drawFlatMinimap(); return;
  }
  const [x, y] = flatCell(e);
  if (flatAt(x, y) >= 0 && (x !== cam[0] || y !== cam[1])) { cam = [x, y]; renderFlat(); hudUpdate(); }
});
fc.addEventListener('pointerup', e => {
  const d = fdrag; fdrag = null; fc.style.cursor = '';
  if (!d || d.moved) return;
  const [x, y] = flatCell(e), id = flatAt(x, y);   // click: select / unselect the image
  if (id < 0) return;
  const q = posOf[id]; chosen[q] ^= 1; recount(); renderFlat(); hudUpdate();
});
fc.addEventListener('pointercancel', () => { fdrag = null; fc.style.cursor = ''; });
fc.addEventListener('dblclick', e => { const [x, y] = flatCell(e); if (flatAt(x, y) >= 0) { cam = [x, y]; leaveFlat(true); } });
fc.addEventListener('wheel', e => {
  e.preventDefault();
  const r = fc.getBoundingClientRect(), mx = e.clientX - r.left - r.width / 2, my = e.clientY - r.top - r.height / 2;
  const wx = fx + mx / fz, wy = fy + my / fz;   // the plane point under the pointer stays under it
  const k = e.ctrlKey ? 0.01 : 0.0015;   // pinch on a trackpad comes as ctrl + wheel
  fz = Math.max(minZoom(), Math.min(600, fz * Math.exp(-e.deltaY * k)));
  fx = wx - mx / fz; fy = wy - my / fz;
  renderFlat(); drawFlatMinimap();
}, { passive: false });

// ---------- input ----------
const ACTIONS = {
  q: () => pan(-1, 0), a: () => pan(-1, 0), ArrowLeft: () => pan(-1, 0),
  d: () => pan(1, 0), ArrowRight: () => pan(1, 0),
  z: () => pan(0, -1), w: () => pan(0, -1),
  s: () => pan(0, 1),
};
const ONCE = {
  ArrowUp: () => (flat ? leaveFlat(true) : deeper()), Enter: () => (flat ? leaveFlat(true) : deeper()),
  ArrowDown: () => (flat ? leaveFlat(false) : back()), Backspace: () => (flat ? leaveFlat(false) : back()),
  Escape: () => flat && leaveFlat(false), f: toggleFlat, r: () => goTo(0),
};
const held = new Map();
const panel = document.getElementById('panel');
const keyName = e => (e.key.length === 1 ? e.key.toLowerCase() : e.key);
addEventListener('keydown', e => {
  const t = document.activeElement;
  if (t && t.tagName === 'SELECT') return;
  if (e.key === 'Tab') { e.preventDefault(); panel.classList.toggle('hidden'); return; }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = keyName(e);
  if (ONCE[k]) { e.preventDefault(); if (!e.repeat) ONCE[k](); return; }
  const act = ACTIONS[k];
  if (!act) return;
  e.preventDefault();
  if (t && t !== document.body) t.blur();
  if (held.has(k)) return;
  act();
  held.set(k, setInterval(act, Math.max(P.hold, 40)));
});
addEventListener('keyup', e => { const k = keyName(e); clearInterval(held.get(k)); held.delete(k); });
addEventListener('blur', () => { for (const t of held.values()) clearInterval(t); held.clear(); });

// ---------- params ----------
let timer = 0;
// rebuild the screen and the maps, keeping the highlighted image highlighted
function relayout() {
  let p;
  if (flat) { const id = flatAt(...cam); p = id < 0 ? flat.saved.p : posOf[id]; flat = null; }
  else { const g = hiGroup(); p = g === undefined ? start(top()[0]) : posOf[rep(g)]; }
  maps.clear(); saved = [];
  setupView(); openAt(p); draw();
}
function onParam(key, kind) {
  saveParams(P, STORE);
  clearTimeout(timer);
  timer = setTimeout(() => {
    if (kind === 'map' || kind === 'view') relayout();   // the cell count sets the map size
    else if (kind === 'style') draw();
    else hudUpdate();
  }, 60);
}
buildPanel(panel, P, onParam, SCHEMA);
panel.classList.add('hidden');
addEventListener('resize', relayout);

setupView();
openAt(posOf[rep(ROOT)]);
draw();
