// Tile transition playground: a grid of wikiart thumbnails, paged with ←/→.
// Every page change runs one transition effect per tile. An effect draws one
// tile at local progress t (0..1) from the old image A to the new image B.
// Things that leave the tile (pieces, particles, flying cards) are drawn with
// g.later(fn), so they pass over tiles that are already at rest.

const D = 'data/';
const meta = await fetch(D + 'meta.json').then(r => r.json());
const COUNT = meta.paths.length;

// ---------- settings ----------
const STORE = 'art-space-tiles-v1';
const DEF = { fx: 'magic', dur: 1400, stag: 'effect', spread: 0.45, rand: false, size: 150, gap: 8, panel: true };
const P = Object.assign({}, DEF, JSON.parse(localStorage.getItem(STORE) || '{}'));
const save = () => localStorage.setItem(STORE, JSON.stringify(P));

// ---------- helpers ----------
const clamp = (x, a = 0, b = 1) => x < a ? a : x > b ? b : x;
const seg = (t, a, b) => clamp((t - a) / (b - a));
const lerp = (a, b, t) => a + (b - a) * t;
const TAU = Math.PI * 2;
const E = {
  lin: t => t,
  in2: t => t * t,
  in3: t => t * t * t,
  out2: t => 1 - (1 - t) * (1 - t),
  out3: t => 1 - (1 - t) ** 3,
  io: t => t < .5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2,
  back: t => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2; },
  bounce: t => {
    const n = 7.5625, d = 2.75;
    if (t < 1 / d) return n * t * t;
    if (t < 2 / d) return n * (t -= 1.5 / d) * t + .75;
    if (t < 2.5 / d) return n * (t -= 2.25 / d) * t + .9375;
    return n * (t -= 2.625 / d) * t + .984375;
  },
};
const rnd = (a = 0, b = 1) => a + Math.random() * (b - a);

function mulberry(seed) {
  return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
}
const ORDER = (() => {   // fixed shuffle so pages mix styles
  const a = new Uint32Array(COUNT), r = mulberry(7);
  for (let i = 0; i < COUNT; i++) a[i] = i;
  for (let i = COUNT - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return a;
})();

const ok = I => I && I.complete && I.naturalWidth > 0;
function crop(I) {   // centred square crop of the source
  if (!I._c) { const w = I.naturalWidth, h = I.naturalHeight, m = Math.min(w, h); I._c = [(w - m) / 2, (h - m) / 2, m]; }
  return I._c;
}
function part(ctx, I, u0, v0, u1, v1, x, y, w, h) {
  const [sx, sy, m] = crop(I);
  ctx.drawImage(I, sx + u0 * m, sy + v0 * m, (u1 - u0) * m, (v1 - v0) * m, x, y, w, h);
}
// draw image I centred at (cx,cy), size w×h, rotated; shade darkens it
function img(ctx, I, cx, cy, w, h, rot = 0, alpha = 1, shade = 0) {
  if (!ok(I) || alpha <= 0 || w === 0 || h === 0) return;
  ctx.save();
  ctx.globalAlpha *= Math.min(1, alpha);
  ctx.translate(cx, cy);
  if (rot) ctx.rotate(rot);
  if (w < 0 || h < 0) ctx.scale(Math.sign(w), Math.sign(h));
  w = Math.abs(w); h = Math.abs(h);
  part(ctx, I, 0, 0, 1, 1, -w / 2, -h / 2, w, h);
  if (shade > 0) { ctx.fillStyle = `rgba(0,0,0,${shade})`; ctx.fillRect(-w / 2, -h / 2, w, h); }
  ctx.restore();
}
const colCanvas = document.createElement('canvas');
const colCtx = colCanvas.getContext('2d', { willReadFrequently: true });
function colors(I, n) {   // n×n average colours of the crop, as css strings
  if (!ok(I)) return null;
  I._col ??= {};
  if (!I._col[n]) {
    colCanvas.width = colCanvas.height = n;
    part(colCtx, I, 0, 0, 1, 1, 0, 0, n, n);
    const d = colCtx.getImageData(0, 0, n, n).data, out = [];
    for (let i = 0; i < n * n; i++) out.push(`rgb(${d[i * 4]},${d[i * 4 + 1]},${d[i * 4 + 2]})`);
    I._col[n] = out;
  }
  return I._col[n];
}
function cells(n, f) { const out = []; for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) out.push(f(i, j, out.length)); return out; }

// ---------- effects ----------
// draw(ctx, A, B, r, t, s, g): r = tile rect {x,y,w,cx,cy}; s = per-tile state (fresh each transition);
// g = {dir, W, H, CX, CY, now, later(fn), col, row}
const FX = {
  fade: {
    name: 'crossfade', stag: 'none',
    draw(ctx, A, B, r, t) { img(ctx, A, r.cx, r.cy, r.w, r.w); img(ctx, B, r.cx, r.cy, r.w, r.w, 0, E.io(t)); },
  },
  slide: {
    name: 'slide', stag: 'none', speed: .7,
    draw(ctx, A, B, r, t, s, g) {
      const dx = -g.dir * g.W * E.io(t);
      img(ctx, A, r.cx + dx, r.cy, r.w, r.w);
      img(ctx, B, r.cx + dx + g.dir * g.W, r.cy, r.w, r.w);
    },
  },
  fly: {
    name: 'fly away', stag: 'sweep',
    init(s) { s.rot = rnd(-1, 1); s.vx = rnd(-.5, .5); s.up = rnd(.2, .45); },
    draw(ctx, A, B, r, t, s, g) {
      const p = seg(t, 0, .65), q = seg(t, .35, 1);
      if (q > 0) { const k = E.back(q); img(ctx, B, r.cx, r.cy, r.w * k, r.w * k, -(1 - q) * s.rot); }
      if (p < 1) g.later(() => {
        const x = r.cx - g.dir * g.W * .9 * p * p + s.vx * r.w * 2 * p;
        const y = r.cy - s.up * g.H * p + g.H * 1.4 * p * p;
        const k = 1 + .35 * Math.sin(p * Math.PI);
        img(ctx, A, x, y, r.w * k, r.w * k, s.rot * 3 * p);
      });
    },
  },
  flip: {
    name: 'card flip', stag: 'diagonal',
    draw(ctx, A, B, r, t, s, g) {
      const a = E.io(t) * Math.PI, c = Math.cos(a), lift = 1 + .12 * Math.sin(a), sh = .55 * Math.sin(a);
      if (c > 0) img(ctx, A, r.cx, r.cy, r.w * c * lift * g.dir, r.w * lift, 0, 1, sh);
      else img(ctx, B, r.cx, r.cy, -r.w * c * lift, r.w * lift, 0, 1, sh);
    },
  },
  cube: {
    name: 'cube turn', stag: 'sweep',
    draw(ctx, A, B, r, t, s, g) {
      const e = E.io(t), k = 1 - .14 * Math.sin(e * Math.PI), h = r.w * k;
      const wa = r.w * (1 - e) * k, wb = r.w * e * k, x0 = r.cx - r.w * k / 2;
      if (g.dir > 0) {   // A turns away to the left, B comes from the right
        img(ctx, A, x0 + wa / 2, r.cy, wa, h, 0, 1, e * .7);
        img(ctx, B, x0 + wa + wb / 2, r.cy, wb, h, 0, 1, (1 - e) * .7);
      } else {
        img(ctx, B, x0 + wb / 2, r.cy, wb, h, 0, 1, (1 - e) * .7);
        img(ctx, A, x0 + wb + wa / 2, r.cy, wa, h, 0, 1, e * .7);
      }
    },
  },
  crumble: {
    name: 'crumble', stag: 'random', speed: 1.3,
    init(s) {
      const n = 7;
      s.n = n;
      s.p = cells(n, (i, j) => ({ i, j, vx: rnd(-.4, .4), vy: rnd(-.35, 0), vr: rnd(-5, 5), d: rnd(0, .3) + (1 - j / n) * .12 }));
    },
    draw(ctx, A, B, r, t, s, g) {
      const q = seg(t, .3, .8);
      img(ctx, B, r.cx, r.cy, r.w * (.9 + .1 * q), r.w * (.9 + .1 * q), 0, q);
      if (!ok(A)) return;
      const n = s.n, c = r.w / n, shake = t > 0 && t < .35 ? 1.5 : 0;
      for (const p of s.p) {
        const pt = clamp((t - p.d) / .6);
        const x = r.x + p.i * c, y = r.y + p.j * c;
        if (pt <= 0) { part(ctx, A, p.i / n, p.j / n, (p.i + 1) / n, (p.j + 1) / n, x + rnd(-shake, shake), y + rnd(-shake, shake), c + .5, c + .5); continue; }
        if (pt >= 1) continue;
        g.later(() => {
          ctx.save();
          ctx.globalAlpha = 1 - pt ** 4;
          ctx.translate(x + c / 2 + p.vx * r.w * 2 * pt, y + c / 2 + p.vy * r.w * pt + g.H * .9 * pt * pt);
          ctx.rotate(p.vr * pt);
          const k = 1 - .3 * pt;
          part(ctx, A, p.i / n, p.j / n, (p.i + 1) / n, (p.j + 1) / n, -c * k / 2, -c * k / 2, c * k, c * k);
          ctx.restore();
        });
      }
    },
  },
  shatter: {
    name: 'glass shatter', stag: 'center', speed: 1.2,
    init(s) {
      const n = 4, pts = [];
      for (let j = 0; j <= n; j++) for (let i = 0; i <= n; i++) {
        const edgeI = i === 0 || i === n, edgeJ = j === 0 || j === n;
        pts.push([(i + (edgeI ? 0 : rnd(-.38, .38))) / n, (j + (edgeJ ? 0 : rnd(-.38, .38))) / n]);
      }
      const P = (i, j) => pts[j * (n + 1) + i];
      const ix = rnd(.3, .7), iy = rnd(.3, .7);
      s.tris = [];
      for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
        const a = P(i, j), b = P(i + 1, j), c = P(i + 1, j + 1), d = P(i, j + 1);
        for (const tri of Math.random() < .5 ? [[a, b, c], [a, c, d]] : [[a, b, d], [b, c, d]]) {
          const cx = (tri[0][0] + tri[1][0] + tri[2][0]) / 3, cy = (tri[0][1] + tri[1][1] + tri[2][1]) / 3;
          let dx = cx - ix, dy = cy - iy; const dl = Math.hypot(dx, dy) || 1; dx /= dl; dy /= dl;
          const sp = (1.3 - dl) * rnd(.7, 1.3);
          s.tris.push({ tri, cx, cy, vx: dx * sp, vy: dy * sp - .3, vr: rnd(-4, 4), d: dl * .15 });
        }
      }
    },
    draw(ctx, A, B, r, t, s, g) {
      const q = seg(t, .3, .9);
      img(ctx, B, r.cx, r.cy, r.w * (.85 + .15 * E.out2(q)), r.w * (.85 + .15 * E.out2(q)), 0, q);
      if (!ok(A)) return;
      const crack = seg(t, 0, .12);
      for (const p of s.tris) {
        const pt = seg(t, .12 + p.d, .85);
        if (pt >= 1) continue;
        const draw = () => {
          const ox = r.x + p.cx * r.w, oy = r.y + p.cy * r.w;
          ctx.save();
          ctx.globalAlpha = 1 - pt * pt;
          ctx.translate(ox + p.vx * r.w * 1.6 * pt, oy + p.vy * r.w * 1.6 * pt + g.H * .6 * pt * pt);
          ctx.rotate(p.vr * pt);
          ctx.scale(1 + pt * .3, 1 + pt * .3);
          ctx.translate(-ox, -oy);
          ctx.beginPath();
          for (const [u, v] of p.tri) ctx.lineTo(r.x + u * r.w, r.y + v * r.w);
          ctx.closePath();
          ctx.save(); ctx.clip(); part(ctx, A, 0, 0, 1, 1, r.x, r.y, r.w, r.w); ctx.restore();
          ctx.strokeStyle = `rgba(255,255,255,${.65 * crack * (1 - pt)})`; ctx.lineWidth = 1; ctx.stroke();
          ctx.restore();
        };
        pt > 0 ? g.later(draw) : draw();
      }
    },
  },
  magic: {
    name: 'magic', stag: 'random', speed: 1.6,
    init(s) {
      const n = 12;
      s.n = n;
      s.a = cells(n, () => ({ th: rnd(), ph: rnd(0, TAU), sw: rnd(.5, 1.5) }));
      s.b = cells(n, () => ({ d: rnd(0, .4), ang: rnd(0, TAU), rad: rnd(.5, 1.1), ph: rnd(0, TAU) }));
    },
    draw(ctx, A, B, r, t, s, g) {
      const n = s.n, c = r.w / n;
      // B materialises
      const q = seg(t, .45, 1), show = seg(q, .45, 1);
      if (show > 0) {
        img(ctx, B, r.cx, r.cy, r.w, r.w, 0, E.io(show));
        const flash = Math.sin(Math.PI * show) * .5;
        if (flash > 0) { ctx.save(); ctx.globalCompositeOperation = 'lighter'; ctx.fillStyle = `rgba(190,170,255,${flash * .5})`; ctx.fillRect(r.x, r.y, r.w, r.w); ctx.restore(); }
      }
      const cb = colors(B, n);
      if (q > 0 && q < 1 && cb) g.later(() => {
        ctx.save(); ctx.globalCompositeOperation = 'lighter';
        s.b.forEach((p, k) => {
          const qq = clamp((q - p.d) / .6);
          if (qq <= 0 || qq >= 1) return;
          const e = E.out3(qq), i = k % n, j = (k / n) | 0;
          const tx = r.x + (i + .5) * c, ty = r.y + (j + .5) * c;
          const a = p.ang + (1 - e) * 4, R = (1 - e) * r.w * p.rad;
          const tw = .6 + .4 * Math.sin(g.now / 60 + p.ph);
          ctx.globalAlpha = Math.sin(Math.PI * qq);
          ctx.fillStyle = cb[k];
          const z = c * .7 * tw;
          ctx.fillRect(tx + Math.cos(a) * R - z / 2, ty + Math.sin(a) * R - z / 2, z, z);
        });
        ctx.restore();
      });
      // A dissolves upward into sparks
      const ca = colors(A, n);
      if (!ok(A) || !ca) return;
      const p0 = seg(t, 0, .6);
      const free = [];
      s.a.forEach((p, k) => {
        const i = k % n, j = (k / n) | 0, rel = p.th * .55;
        if (p0 < rel) part(ctx, A, i / n, j / n, (i + 1) / n, (j + 1) / n, r.x + i * c, r.y + j * c, c + .5, c + .5);
        else free.push([p, k, clamp((p0 - rel) / .45)]);
      });
      if (free.length) g.later(() => {
        ctx.save(); ctx.globalCompositeOperation = 'lighter';
        for (const [p, k, pq] of free) {
          if (pq >= 1) continue;
          const i = k % n, j = (k / n) | 0;
          const a = p.ph + pq * 7 * p.sw;
          const x = r.x + (i + .5) * c + Math.sin(a) * r.w * .18 * pq;
          const y = r.y + (j + .5) * c - r.w * 1.1 * E.out2(pq);
          const tw = .55 + .45 * Math.sin(g.now / 50 + p.ph * 3);
          const z = c * (1 - pq) * tw + 1;
          ctx.globalAlpha = 1 - pq;
          ctx.fillStyle = ca[k];
          ctx.fillRect(x - z / 2, y - z / 2, z, z);
          if (k % 9 === 0) star(ctx, x, y, z * 2.2, `rgba(255,240,200,${(1 - pq) * tw})`);
        }
        ctx.restore();
      });
    },
  },
  pixels: {
    name: 'pixel dissolve', stag: 'none',
    init(s) { const n = 10; s.n = n; s.rank = cells(n, () => rnd()); },
    draw(ctx, A, B, r, t, s) {
      img(ctx, B, r.cx, r.cy, r.w, r.w);
      if (!ok(A)) return;
      const n = s.n, c = r.w / n;
      s.rank.forEach((k, idx) => {
        if (k < t) return;
        const i = idx % n, j = (idx / n) | 0;
        part(ctx, A, i / n, j / n, (i + 1) / n, (j + 1) / n, r.x + i * c, r.y + j * c, c + .5, c + .5);
      });
    },
  },
  dust: {
    name: 'disintegrate', stag: 'sweep', speed: 1.5,
    init(s) { const n = 14; s.n = n; s.p = cells(n, (i) => ({ i, r: rnd(), ph: rnd(0, TAU), vy: rnd(.3, 1) })); },
    draw(ctx, A, B, r, t, s, g) {
      img(ctx, B, r.cx, r.cy, r.w, r.w, 0, E.io(seg(t, .35, .85)));
      const ca = colors(A, s.n);
      if (!ok(A) || !ca) return;
      const n = s.n, c = r.w / n, free = [];
      s.p.forEach((p, k) => {
        const i = k % n, j = (k / n) | 0, u = g.dir > 0 ? i / n : 1 - i / n;
        const rel = (u * .55 + p.r * .45) * .55;
        if (t < rel) part(ctx, A, i / n, j / n, (i + 1) / n, (j + 1) / n, r.x + i * c, r.y + j * c, c + .5, c + .5);
        else free.push([p, k, i, j, clamp((t - rel) / .45)]);
      });
      if (free.length) g.later(() => {
        ctx.save();
        for (const [p, k, i, j, q] of free) {
          if (q >= 1) continue;
          const x = r.x + (i + .5) * c - g.dir * r.w * 1.2 * E.out2(q) + Math.sin(q * 9 + p.ph) * c;
          const y = r.y + (j + .5) * c - r.w * .5 * p.vy * q + Math.cos(q * 7 + p.ph) * c * .5;
          const z = c * (1 - q * .7);
          ctx.globalAlpha = (1 - q) ** 1.5;
          ctx.fillStyle = ca[k];
          ctx.fillRect(x - z / 2, y - z / 2, z, z);
        }
        ctx.restore();
      });
    },
  },
  burn: {
    name: 'burn', stag: 'random', speed: 1.5,
    init(s) {
      const n = 18, ox = rnd(), oy = rnd(), ph = [rnd(0, TAU), rnd(0, TAU), rnd(0, TAU)];
      s.n = n;
      s.v = cells(n, (i, j) => {
        const u = (i + .5) / n, v = (j + .5) / n;
        const noise = (Math.sin(u * 9 + ph[0]) + Math.sin(v * 11 + ph[1]) + Math.sin((u + v) * 7 + ph[2])) / 6 + .5;
        return clamp(Math.hypot(u - ox, v - oy) * .75 + noise * .35 + rnd(0, .08));
      });
    },
    draw(ctx, A, B, r, t, s, g) {
      img(ctx, B, r.cx, r.cy, r.w, r.w);
      if (!ok(A)) return;
      const n = s.n, c = r.w / n, th = t * 1.3 - .12, band = .07;
      const embers = [];
      s.v.forEach((v, k) => {
        if (v < th) return;
        const i = k % n, j = (k / n) | 0, x = r.x + i * c, y = r.y + j * c;
        part(ctx, A, i / n, j / n, (i + 1) / n, (j + 1) / n, x, y, c + .5, c + .5);
        if (v < th + band) {
          const h = (v - th) / band;   // 0 = burning now, 1 = just heating
          ctx.fillStyle = h < .4 ? `rgba(20,8,0,${.8 - h})` : `rgba(255,${120 + h * 100 | 0},20,${(1 - h) * .9})`;
          ctx.fillRect(x, y, c + .5, c + .5);
          if (h < .5) embers.push([x + c / 2, y + c / 2, k]);
        }
      });
      if (embers.length) g.later(() => {
        ctx.save(); ctx.globalCompositeOperation = 'lighter';
        for (const [x, y, k] of embers) {
          const f = (g.now / 700 + k * .37) % 1;
          ctx.fillStyle = `rgba(255,${150 + (k * 37) % 100},40,${1 - f})`;
          const z = 2.5 * (1 - f) + .5;
          ctx.fillRect(x + Math.sin(k + f * 6) * c * .6, y - f * c * 3, z, z);
          ctx.fillStyle = 'rgba(255,90,10,.35)';
          ctx.fillRect(x - c * .6, y - c * .6, c * 1.2, c * 1.2);
        }
        ctx.restore();
      });
    },
  },
  melt: {
    name: 'melt', stag: 'random', speed: 1.4,
    init(s) { const n = 16; s.n = n; s.sp = Array.from({ length: n }, () => rnd(.6, 1.5)); },
    draw(ctx, A, B, r, t, s, g) {
      img(ctx, B, r.cx, r.cy, r.w, r.w, 0, E.io(seg(t, .15, .7)));
      if (!ok(A)) return;
      const n = s.n, c = r.w / n;
      g.later(() => {
        for (let i = 0; i < n; i++) {
          const p = clamp(t * s.sp[i] * 1.1), off = g.H * 1.1 * p * p, stretch = 1 + p * 1.2;
          const a = 1 - seg(off, g.H * .3, g.H * .9);
          if (a <= 0) continue;
          ctx.globalAlpha = a;
          part(ctx, A, i / n, 0, (i + 1) / n, 1, r.x + i * c, r.y + off, c + .5, r.w * stretch);
        }
        ctx.globalAlpha = 1;
      });
    },
  },
  blinds: {
    name: 'venetian blinds', stag: 'diagonal',
    draw(ctx, A, B, r, t) {
      const n = 7, c = r.w / n;
      for (let j = 0; j < n; j++) {
        const p = E.io(clamp((t - j / n * .35) / .65)), a = p * Math.PI, k = Math.cos(a), sh = .6 * Math.sin(a);
        const I = k > 0 ? A : B; if (!ok(I)) continue;
        const h = c * Math.abs(k), y = r.y + (j + .5) * c - h / 2;
        part(ctx, I, 0, j / n, 1, (j + 1) / n, r.x, y, r.w, h + .5);
        if (sh > 0) { ctx.fillStyle = `rgba(0,0,0,${sh})`; ctx.fillRect(r.x, y, r.w, h + .5); }
      }
    },
  },
  glitch: {
    name: 'glitch', stag: 'random', speed: .8,
    draw(ctx, A, B, r, t) {
      const amp = Math.sin(Math.PI * t) ** 2;
      let I = t < .5 ? A : B;
      if (Math.random() < amp * .45) I = I === A ? B : A;
      if (!ok(I)) I = ok(A) ? A : B;
      if (!ok(I)) return;
      ctx.save();
      ctx.beginPath(); ctx.rect(r.x - r.w * .08, r.y, r.w * 1.16, r.w); ctx.clip();
      let v = 0;
      while (v < 1) {
        const h = Math.min(1 - v, rnd(.03, .22)), dx = Math.random() < amp ? rnd(-1, 1) * r.w * .18 * amp : 0;
        part(ctx, I, 0, v, 1, v + h, r.x + dx, r.y + v * r.w, r.w, h * r.w + .5);
        if (Math.random() < amp * .3) {   // inverted / coloured band
          ctx.globalCompositeOperation = Math.random() < .5 ? 'difference' : 'lighter';
          ctx.fillStyle = ['#fff', '#0ff', '#f0f', '#f00'][(Math.random() * 4) | 0];
          ctx.globalAlpha = .7 * amp;
          ctx.fillRect(r.x + dx, r.y + v * r.w, r.w, h * r.w);
          ctx.globalCompositeOperation = 'source-over'; ctx.globalAlpha = 1;
        }
        v += h;
      }
      ctx.restore();
    },
  },
  vortex: {
    name: 'vortex', stag: 'center', speed: 1.4,
    draw(ctx, A, B, r, t, s, g) {
      const dx = r.cx - g.CX, dy = r.cy - g.CY, R = Math.hypot(dx, dy), a0 = Math.atan2(dy, dx);
      const q = E.out3(seg(t, .45, 1));
      if (q > 0) {
        const a = a0 - (1 - q) * 3.5, RR = R * q;
        img(ctx, B, g.CX + Math.cos(a) * RR, g.CY + Math.sin(a) * RR, r.w * q, r.w * q, -(1 - q) * 4);
      }
      const p = E.in2(seg(t, 0, .55));
      if (p < 1) g.later(() => {
        const a = a0 + p * 3.5, RR = R * (1 - p);
        img(ctx, A, g.CX + Math.cos(a) * RR, g.CY + Math.sin(a) * RR, r.w * (1 - p), r.w * (1 - p), p * 4);
      });
    },
  },
  explode: {
    name: 'explode', stag: 'center', speed: 1.2,
    init(s) { s.rot = rnd(-2, 2); s.j = rnd(.8, 1.3); },
    draw(ctx, A, B, r, t, s, g) {
      const dx = r.cx - g.CX, dy = r.cy - g.CY;
      const q = seg(t, .35, 1), k = Math.max(0, E.back(q));
      if (q > 0) img(ctx, B, g.CX + dx * k, g.CY + dy * k, r.w * k, r.w * k);
      const p = E.out2(seg(t, 0, .7));
      if (p < 1) g.later(() => {
        const m = 1 + 3 * p * s.j;
        img(ctx, A, g.CX + dx * m, g.CY + dy * m, r.w * (1 + 1.5 * p), r.w * (1 + 1.5 * p), s.rot * p, 1 - p);
      });
    },
  },
  deal: {
    name: 'deal cards', stag: 'reading', speed: 1.8,
    init(s) { s.rot = rnd(-.8, .8); s.r0 = rnd(-1.5, 1.5); },
    draw(ctx, A, B, r, t, s, g) {
      const p = E.in2(seg(t, 0, .4));
      if (p < 1 && ok(A)) g.later(() => img(ctx, A, r.cx - g.dir * g.W * 1.2 * p, r.cy - g.H * .2 * p, r.w, r.w, -g.dir * p * 1.2 + s.rot * p));
      const q = seg(t, .25, 1);
      if (q <= 0) return;
      g.later(() => {
        const e = E.out3(seg(q, 0, .75));
        const sx = g.CX + g.dir * g.W * .25, sy = g.H + r.w;   // the deck
        const mx = (sx + r.cx) / 2, my = Math.min(sy, r.cy) - g.H * .35;
        const x = (1 - e) ** 2 * sx + 2 * (1 - e) * e * mx + e * e * r.cx;
        const y = (1 - e) ** 2 * sy + 2 * (1 - e) * e * my + e * e * r.cy;
        const f = seg(q, .6, 1), c = Math.cos(f * Math.PI), k = 1 + .25 * Math.sin(f * Math.PI);
        const rot = s.r0 * (1 - e);
        if (c > 0) cardBack(ctx, x, y, r.w * c * k, r.w * k, rot);
        else img(ctx, B, x, y, -r.w * c * k, r.w * k, rot, 1, .4 * Math.sin(f * Math.PI));
      });
    },
  },
  fold: {
    name: 'origami fold', stag: 'diagonal', speed: 1.4,
    draw(ctx, A, B, r, t, s, g) {
      const mid = r.cy, h2 = r.w / 2;
      const halfUp = (I, c, k = 1) => {   // top half rotated about the middle line; c = cos(angle)
        if (c > 0) { part(ctx, I, 0, 0, 1, .5, r.cx - r.w * k / 2, mid - h2 * c, r.w * k, h2 * c); ctx.fillStyle = `rgba(0,0,0,${(1 - c) * .5})`; ctx.fillRect(r.cx - r.w * k / 2, mid - h2 * c, r.w * k, h2 * c); }
        else backHalf(I, -c, k, .25 + .45 * (1 + c));
      };
      const backHalf = (I, c, k, sh, dy = 0, alpha = 1) => {   // folded-over top half, seen from behind (mirrored)
        const w = r.w * k, h = h2 * c * k;
        if (h <= 0) return;
        ctx.save(); ctx.globalAlpha *= alpha;
        ctx.translate(r.cx, mid + dy); ctx.scale(1, -1);
        part(ctx, I, 0, 0, 1, .5, -w / 2, -h, w, h);
        ctx.fillStyle = `rgba(20,16,10,${sh})`; ctx.fillRect(-w / 2, -h, w, h);
        ctx.restore();
      };
      const p1 = seg(t, 0, .35), p2 = seg(t, .35, .52);
      if (ok(A) && p2 < 1) {
        if (p2 === 0) {
          part(ctx, A, 0, .5, 1, 1, r.x, mid, r.w, h2);
          halfUp(A, Math.cos(E.io(p1) * Math.PI));
        } else {   // folded sheet drops away
          const k = 1 - E.in2(p2);
          g.later(() => backHalf(A, 1, k, .25 + .4 * p2, p2 * h2 * 1.5, 1 - p2));
        }
      }
      const q = seg(t, .5, 1);
      if (q > 0 && ok(B)) {
        ctx.globalAlpha = seg(q, 0, .15);
        part(ctx, B, 0, .5, 1, 1, r.x, mid, r.w, h2);
        halfUp(B, Math.cos((1 - E.io(seg(q, .1, 1))) * Math.PI));
        ctx.globalAlpha = 1;
      }
    },
  },
  portal: {
    name: 'portal', stag: 'random', speed: 1.2,
    init(s) { s.px = rnd(.3, .7); s.py = rnd(.3, .7); s.h = rnd(0, 360); },
    draw(ctx, A, B, r, t, s, g) {
      const e = E.io(t), R = e * r.w * 1.05, x = r.x + s.px * r.w, y = r.y + s.py * r.w;
      img(ctx, A, r.cx, r.cy, r.w, r.w, 0, 1, e * .5);
      if (R <= 0) return;
      ctx.save();
      ctx.beginPath(); ctx.rect(r.x, r.y, r.w, r.w); ctx.clip();
      ctx.beginPath(); ctx.arc(x, y, R, 0, TAU); ctx.save(); ctx.clip();
      img(ctx, B, r.cx, r.cy, r.w * (1.25 - .25 * e), r.w * (1.25 - .25 * e), (1 - e) * .6);
      ctx.restore();
      const ring = Math.sin(Math.PI * t);
      ctx.globalCompositeOperation = 'lighter';
      for (const [lw, al] of [[10, .15], [5, .35], [2, .9]]) {
        ctx.lineWidth = lw; ctx.strokeStyle = `hsla(${(s.h + g.now / 8) % 360},100%,65%,${al * ring})`;
        ctx.beginPath(); ctx.arc(x, y, R, 0, TAU); ctx.stroke();
      }
      ctx.restore();
    },
  },
  ripple: {
    name: 'water ripple', stag: 'center',
    draw(ctx, A, B, r, t, s, g) {
      const n = 24, c = r.w / n, amp = r.w * .07 * Math.sin(Math.PI * t), e = E.io(t);
      for (const [I, al] of [[A, 1], [B, e]]) {
        if (!ok(I)) continue;
        ctx.globalAlpha = al;
        for (let j = 0; j < n; j++) {
          const dx = amp * Math.sin(j * .9 + t * 14) * (I === A ? 1 : -1);
          part(ctx, I, 0, j / n, 1, (j + 1) / n, r.x + dx, r.y + j * c, r.w, c + .5);
        }
      }
      ctx.globalAlpha = 1;
    },
  },
  zoom: {
    name: 'zoom through', stag: 'none', speed: .9,
    draw(ctx, A, B, r, t, s, g) {
      const e = E.io(t), dx = r.cx - g.CX, dy = r.cy - g.CY;
      const kb = .25 + .75 * e;
      img(ctx, B, g.CX + dx * kb, g.CY + dy * kb, r.w * kb, r.w * kb, 0, e);
      const ka = 1 + 2.5 * e;
      if (e < 1) g.later(() => img(ctx, A, g.CX + dx * ka, g.CY + dy * ka, r.w * ka, r.w * ka, 0, 1 - e));
    },
  },
  confetti: {
    name: 'confetti', stag: 'random', speed: 1.8,
    init(s) { const n = 5; s.n = n; s.p = cells(n, (i, j) => ({ i, j, d: rnd(0, .3), spin: rnd(6, 16), ph: rnd(0, TAU), vx: rnd(-.6, .6), rot: rnd(-3, 3) })); },
    draw(ctx, A, B, r, t, s, g) {
      const q = seg(t, .3, .8);
      img(ctx, B, r.cx, r.cy, r.w * (.8 + .2 * E.back(q)), r.w * (.8 + .2 * E.back(q)), 0, q);
      if (!ok(A)) return;
      const n = s.n, c = r.w / n;
      for (const p of s.p) {
        const pt = clamp((t - p.d) / .7), x = r.x + (p.i + .5) * c, y = r.y + (p.j + .5) * c;
        if (pt <= 0) { part(ctx, A, p.i / n, p.j / n, (p.i + 1) / n, (p.j + 1) / n, x - c / 2, y - c / 2, c + .5, c + .5); continue; }
        if (pt >= 1) continue;
        g.later(() => {
          ctx.save();
          ctx.globalAlpha = 1 - pt ** 3;
          ctx.translate(x + p.vx * r.w * pt + Math.sin(pt * 6 + p.ph) * r.w * .12, y - r.w * .6 * Math.sin(pt * Math.PI) * .6 + g.H * .5 * pt * pt);
          ctx.rotate(p.rot * pt);
          const fx = Math.cos(pt * p.spin), k = .75;
          ctx.scale(fx, 1);
          part(ctx, A, p.i / n, p.j / n, (p.i + 1) / n, (p.j + 1) / n, -c * k / 2, -c * k / 2, c * k, c * k);
          if (fx < 0) { ctx.fillStyle = `hsla(${(p.ph * 57) % 360},80%,60%,.75)`; ctx.fillRect(-c * k / 2, -c * k / 2, c * k, c * k); }
          ctx.restore();
        });
      }
    },
  },
  domino: {
    name: 'domino', stag: 'sweep', speed: 1.3,
    draw(ctx, A, B, r, t, s, g) {
      const p = E.in2(seg(t, 0, .45)), q = seg(t, .45, 1);
      const L = r.x, R = r.x + r.w;
      if (ok(A) && p < 1) {   // falls toward the next tile, hinged on its far edge
        const w = r.w * Math.cos(p * Math.PI / 2), x = g.dir > 0 ? R - w : L;
        ctx.save(); ctx.translate(x + w / 2, r.cy); ctx.scale(1, 1 - .12 * Math.sin(p * Math.PI));
        part(ctx, A, 0, 0, 1, 1, -w / 2, -r.w / 2, w, r.w);
        ctx.fillStyle = `rgba(0,0,0,${p * .7})`; ctx.fillRect(-w / 2, -r.w / 2, w, r.w);
        ctx.restore();
      }
      if (ok(B) && q > 0) {   // stands up from the near edge, with a little bounce
        const e = Math.max(0, E.back(q)), w = r.w * Math.min(1.06, Math.sin(Math.min(1, e) * Math.PI / 2) * (e > 1 ? e : 1)), x = g.dir > 0 ? L : R - w;
        ctx.save(); part(ctx, B, 0, 0, 1, 1, x, r.y, w, r.w);
        ctx.fillStyle = `rgba(0,0,0,${(1 - Math.min(1, e)) * .7})`; ctx.fillRect(x, r.y, w, r.w); ctx.restore();
      }
    },
  },
  drop: {
    name: 'gravity drop', stag: 'random', speed: 1.4,
    init(s) { s.rot = rnd(-.5, .5); },
    draw(ctx, A, B, r, t, s, g) {
      const q = seg(t, .3, 1);
      if (q > 0) g.later(() => img(ctx, B, r.cx, r.cy - (r.cy + r.w) * (1 - E.bounce(q)), r.w, r.w));
      const p = E.in2(seg(t, 0, .55));
      if (p < 1) g.later(() => img(ctx, A, r.cx, r.cy + (g.H - r.y + r.w) * p, r.w, r.w, s.rot * p));
    },
  },
  spin: {
    name: 'spin swap', stag: 'diagonal',
    draw(ctx, A, B, r, t, s, g) {
      const e = E.io(t), k = 1 - .7 * Math.sin(Math.PI * e), rot = e * TAU * g.dir;
      img(ctx, e < .5 ? A : B, r.cx, r.cy, r.w * k, r.w * k, rot);
    },
  },
  wipe: {
    name: 'light wipe', stag: 'sweep', speed: .9,
    draw(ctx, A, B, r, t, s, g) {
      const e = E.io(t), cut = g.dir > 0 ? r.x + r.w * e : r.x + r.w * (1 - e);
      img(ctx, A, r.cx, r.cy, r.w, r.w);
      if (!ok(B)) return;
      ctx.save(); ctx.beginPath();
      g.dir > 0 ? ctx.rect(r.x, r.y, cut - r.x, r.w) : ctx.rect(cut, r.y, r.x + r.w - cut, r.w);
      ctx.clip(); img(ctx, B, r.cx, r.cy, r.w, r.w); ctx.restore();
      const glow = Math.sin(Math.PI * e);
      if (glow > 0) {
        const gr = ctx.createLinearGradient(cut - 14, 0, cut + 14, 0);
        gr.addColorStop(0, 'rgba(255,255,255,0)'); gr.addColorStop(.5, `rgba(255,255,255,${glow * .9})`); gr.addColorStop(1, 'rgba(255,255,255,0)');
        ctx.save(); ctx.globalCompositeOperation = 'lighter'; ctx.fillStyle = gr; ctx.fillRect(cut - 14, r.y, 28, r.w); ctx.restore();
      }
    },
  },
};
const FX_KEYS = Object.keys(FX);

function star(ctx, x, y, z, col) {
  ctx.strokeStyle = col; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(x - z, y); ctx.lineTo(x + z, y); ctx.moveTo(x, y - z); ctx.lineTo(x, y + z); ctx.stroke();
}
function cardBack(ctx, cx, cy, w, h, rot) {
  ctx.save(); ctx.translate(cx, cy); ctx.rotate(rot);
  const aw = Math.abs(w);
  ctx.fillStyle = '#7a1f2b'; ctx.fillRect(-aw / 2, -h / 2, aw, h);
  ctx.strokeStyle = '#e8c46a'; ctx.lineWidth = 2; ctx.strokeRect(-aw / 2 + 5, -h / 2 + 5, aw - 10, h - 10);
  ctx.beginPath(); ctx.moveTo(0, -h / 4); ctx.lineTo(aw / 4, 0); ctx.lineTo(0, h / 4); ctx.lineTo(-aw / 4, 0); ctx.closePath(); ctx.stroke();
  ctx.restore();
}

// ---------- images ----------
const cache = new Map();   // dataset index -> Image
function load(idx) {
  let I = cache.get(idx);
  if (!I) {
    I = new Image();
    I.decoding = 'async';
    I._p = new Promise(res => { I.onload = I.onerror = () => res(I); });
    I.src = `${D}thumbs/${idx}.jpg`;
    cache.set(idx, I);
    if (cache.size > 1500) for (const k of cache.keys()) { cache.delete(k); if (cache.size <= 1200) break; }
  } else { cache.delete(idx); cache.set(idx, I); }
  return I;
}
const pageImgs = start => Array.from({ length: L.n }, (_, k) => start + k < COUNT ? load(ORDER[start + k]) : null);
const ready = (imgs, ms = 2000) => Promise.race([Promise.all(imgs.map(I => I?._p)), new Promise(r => setTimeout(r, ms))]);

// ---------- layout ----------
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
let W, H, L;
function layout() {
  const dpr = devicePixelRatio || 1;
  W = innerWidth; H = innerHeight;
  cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const aw = W - (P.panel ? 250 : 0), m = 24, s = P.size, gp = P.gap;
  const cols = Math.max(1, Math.floor((aw - 2 * m + gp) / (s + gp))), rows = Math.max(1, Math.floor((H - 2 * m - 20 + gp) / (s + gp)));
  const x0 = (aw - cols * (s + gp) + gp) / 2, y0 = (H - 20 - rows * (s + gp) + gp) / 2;
  const rects = [];
  for (let j = 0; j < rows; j++) for (let i = 0; i < cols; i++) {
    const x = x0 + i * (s + gp), y = y0 + j * (s + gp);
    rects.push({ x, y, w: s, cx: x + s / 2, cy: y + s / 2, col: i, row: j });
  }
  L = { cols, rows, n: cols * rows, rects, CX: x0 + (cols * (s + gp) - gp) / 2, CY: y0 + (rows * (s + gp) - gp) / 2 };
}

// ---------- state ----------
let start = 0, cur = [], trans = null, last = null, slow = false, effectIdx = Math.max(0, FX_KEYS.indexOf(P.fx));

function delays(mode, dir) {
  const { cols, rows, rects } = L;
  return rects.map(({ col, row, cx, cy }) => {
    switch (mode) {
      case 'sweep': { const u = cols > 1 ? col / (cols - 1) : 0; return dir > 0 ? u : 1 - u; }
      case 'diagonal': { const u = (col + row) / Math.max(1, cols + rows - 2); return dir > 0 ? u : 1 - u; }
      case 'reading': { const u = (row * cols + col) / Math.max(1, L.n - 1); return dir > 0 ? u : 1 - u; }
      case 'random': return Math.random();
      case 'center': { const m = Math.hypot(L.CX - rects[0].cx, L.CY - rects[0].cy) || 1; return Math.hypot(cx - L.CX, cy - L.CY) / m; }
      default: return 0;
    }
  });
}

function begin(A, B, dir, key) {
  const fx = FX[key], mode = P.stag === 'effect' ? fx.stag : P.stag;
  trans = { A, B, dir, key, fx, t0: performance.now(), elapsed: 0, dur: P.dur * (fx.speed || 1), d: delays(mode, dir), st: A.map(() => null), mode };
  last = { A, B, dir };
}

let navToken = 0;
async function nav(d) {
  if (trans) { cur = trans.B; trans = null; }
  const ns = start + d * L.n;
  if (ns < 0 || ns >= COUNT) return;
  const tok = ++navToken;
  const B = pageImgs(ns);
  await ready(B);
  if (tok !== navToken) return;
  if (trans) { cur = trans.B; trans = null; }
  const A = cur;
  start = ns;
  cur = B;
  if (P.rand) { effectIdx = (effectIdx + 1 + Math.floor(Math.random() * (FX_KEYS.length - 1))) % FX_KEYS.length; selectFx(effectIdx); }
  begin(A, B, d, FX_KEYS[effectIdx]);
  pageImgs(start + L.n); pageImgs(start - L.n >= 0 ? start - L.n : 0);   // prefetch
  hud();
}
function replay() { if (last) { if (trans) trans = null; begin(last.A, last.B, last.dir, FX_KEYS[effectIdx]); } }

// ---------- render ----------
let prev = performance.now();
function frame(now) {
  const dt = now - prev; prev = now;
  ctx.clearRect(0, 0, W, H);
  if (trans) {
    trans.elapsed += dt / (slow ? 4 : 1);
    const T = clamp(trans.elapsed / trans.dur), spread = trans.mode === 'none' ? 0 : P.spread;
    const later = [];
    const g = { dir: trans.dir, W, H, CX: L.CX, CY: L.CY, now, later: fn => later.push(fn) };
    for (let k = 0; k < L.n; k++) {
      const r = L.rects[k], A = trans.A[k] ?? null, B = trans.B[k] ?? null;
      const t = spread >= 1 ? 1 : clamp((T - trans.d[k] * spread) / (1 - spread));
      if (!trans.st[k]) { trans.st[k] = {}; trans.fx.init?.(trans.st[k], r, g); }
      g.col = r.col; g.row = r.row;
      ctx.save();
      trans.fx.draw(ctx, A, B, r, t, trans.st[k], g);
      ctx.restore();
    }
    for (const fn of later) { ctx.save(); fn(); ctx.restore(); }
    if (T >= 1) trans = null;
  } else {
    for (let k = 0; k < L.n; k++) { const r = L.rects[k]; img(ctx, cur[k], r.cx, r.cy, r.w, r.w); }
  }
  requestAnimationFrame(frame);
}

// ---------- UI ----------
const $ = id => document.getElementById(id);
const fxBox = $('fx');
FX_KEYS.forEach((k, i) => {
  const b = document.createElement('button');
  b.textContent = FX[k].name;
  b.onclick = () => { selectFx(i); replay(); };
  fxBox.appendChild(b);
});
function selectFx(i) {
  effectIdx = (i + FX_KEYS.length) % FX_KEYS.length;
  P.fx = FX_KEYS[effectIdx]; save();
  [...fxBox.children].forEach((b, j) => b.classList.toggle('on', j === effectIdx));
  hud();
}
const STAG = ['effect', 'none', 'sweep', 'diagonal', 'reading', 'random', 'center'];
$('stag').innerHTML = STAG.map(s => `<option value="${s}">${s === 'effect' ? 'effect default' : s}</option>`).join('');
function bind(id, key, fmt, onChange) {
  const el = $(id), v = $(id + 'V');
  const show = () => { if (v) v.textContent = fmt ? fmt(P[key]) : P[key]; };
  if (el.type === 'checkbox') el.checked = P[key]; else el.value = P[key];
  show();
  el.addEventListener('input', () => {
    P[key] = el.type === 'checkbox' ? el.checked : el.tagName === 'SELECT' ? el.value : +el.value;
    show(); save(); onChange?.();
  });
}
bind('dur', 'dur', v => `${v} ms`);
bind('stag', 'stag');
bind('spread', 'spread', v => (+v).toFixed(2));
bind('rand', 'rand');
const regrid = () => { trans = null; layout(); start = Math.floor(start / L.n) * L.n; cur = pageImgs(start); hud(); };
bind('size', 'size', v => `${v} px`, regrid);
bind('gap', 'gap', v => `${v} px`, regrid);
$('panel').classList.toggle('hidden', !P.panel);

function hud() {
  if (!L) return;
  const pages = Math.ceil(COUNT / L.n), fx = FX[FX_KEYS[effectIdx]];
  $('hud').innerHTML = `page <span class="num">${(start / L.n | 0) + 1}</span> / <span class="num">${pages}</span> · effect <b>${fx.name}</b>`
    + `${P.rand ? ' (random)' : ''}${slow ? ' · <b>slow motion</b>' : ''} · ←/→ pages, ↑/↓ effects, space replay`;
}

addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT' && e.target.type !== 'range' && e.target.type !== 'checkbox') return;
  const k = e.key;
  if (k === 'ArrowRight') nav(1);
  else if (k === 'ArrowLeft') nav(-1);
  else if (k === 'ArrowDown') { selectFx(effectIdx + 1); replay(); }
  else if (k === 'ArrowUp') { selectFx(effectIdx - 1); replay(); }
  else if (k === ' ') replay();
  else if (k === 's' || k === 'S') { slow = !slow; hud(); }
  else if (k === 'r' || k === 'R') { P.rand = !P.rand; $('rand').checked = P.rand; save(); hud(); }
  else if (k === 'h' || k === 'H') { P.panel = !P.panel; save(); $('panel').classList.toggle('hidden', !P.panel); regrid(); }
  else return;
  e.preventDefault();
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
});
addEventListener('resize', regrid);

layout();
cur = pageImgs(0);
selectFx(effectIdx);
pageImgs(L.n);
requestAnimationFrame(frame);
