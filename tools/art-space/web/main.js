import * as THREE from 'three';
import { SCHEMA, loadParams, saveParams, buildPanel } from './params.js';

const D = '/data/';
const P = loadParams();

// ---------- data ----------
const meta = await (await fetch(D + 'meta.json')).json();
const raw = new Float32Array(await (await fetch(D + 'pos3d.f32')).arrayBuffer());
const aspect = new Float32Array(await (await fetch(D + 'aspect.f32')).arrayBuffer());
const N = meta.paths.length;
const COLS = meta.atlas / meta.tile;
const PAGES = Math.ceil(N / meta.perAtlas);
SCHEMA.find(s => s.key === 'style').options = ['all', ...meta.styles];
if (P.style !== 'all' && !meta.styles.includes(P.style)) P.style = 'all';

// per-axis rank in [-1, 1]: used to spread clumpy UMAP output over the grid
const ranked = new Float32Array(N * 3);
for (let a = 0; a < 3; a++) {
  const order = Array.from({ length: N }, (_, i) => i).sort((i, j) => raw[i * 3 + a] - raw[j * 3 + a]);
  order.forEach((i, r) => { ranked[i * 3 + a] = (r / (N - 1)) * 2 - 1; });
}
const hash = i => { let h = Math.imul(i ^ 0x9e3779b9, 0x85ebca6b); h ^= h >>> 13; h = Math.imul(h, 0xc2b2ae35); return ((h ^ (h >>> 16)) >>> 0) / 4294967296; };
const styleColor = meta.styles.map((_, k) => new THREE.Color().setHSL((k * 0.618) % 1, 0.65, 0.55));

// ---------- renderer ----------
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
document.body.prepend(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(P.fov, 1, 0.05, 2000);
camera.rotation.order = 'YXZ';

const uniforms = {
  uSize: { value: 1 }, uTint: { value: 0 }, uTunnel: { value: 0 }, uTunnelLen: { value: 10 },
  uFogNear: { value: 10 }, uFogFar: { value: 60 }, uNearFade: { value: 0.5 }, uBg: { value: new THREE.Color() },
};

const VERT = /* glsl */`
  uniform float uSize, uTunnel, uTunnelLen, uFogNear, uFogFar, uNearFade, uBias, uTile;
  attribute vec3 iPos; attribute vec2 iUv; attribute float iAspect; attribute vec3 iColor; attribute float iSeed;
  varying vec2 vUv; varying float vFog; varying vec3 vColor;
  void main() {
    vec4 mv = modelViewMatrix * vec4(iPos, 1.0);
    float depth = -mv.z;
    // the opening: things close ahead slide away from the line of sight, far things stay centered
    if (uTunnel > 0.0 && depth > 0.0) {
      float R = uTunnel * exp(-depth / uTunnelLen);
      float d = length(mv.xy);
      vec2 dir = d > 1e-4 ? mv.xy / d : vec2(cos(iSeed * 6.2832), sin(iSeed * 6.2832));
      mv.xy = dir * sqrt(d * d + R * R);
    }
    vec2 wh = iAspect > 1.0 ? vec2(1.0, 1.0 / iAspect) : vec2(iAspect, 1.0);
    mv.xy += position.xy * wh * uSize;
    mv.z += uBias;
    gl_Position = projectionMatrix * mv;
    // atlas tiles are square center crops: show the part matching the card's shape
    vec2 local = uv - 0.5;
    if (uTile < 1.0) local.y = -local.y; // atlas is uploaded without flipY
    vec2 crop = uTile < 1.0 ? wh / max(wh.x, wh.y) : vec2(1.0);
    vUv = iUv + (0.5 + local * crop) * uTile;
    vFog = (1.0 - smoothstep(uFogNear, uFogFar, depth)) * smoothstep(0.0, uNearFade + 1e-4, depth);
    vColor = iColor;
  }`;
const FRAG = /* glsl */`
  uniform sampler2D uMap; uniform vec3 uBg; uniform float uTint;
  varying vec2 vUv; varying float vFog; varying vec3 vColor;
  void main() {
    if (vFog < 0.01) discard;
    vec3 c = texture2D(uMap, vUv).rgb;
    c = mix(c, c * 0.4 + vColor * 0.6, uTint);
    gl_FragColor = vec4(mix(uBg, c, vFog), 1.0);
    #include <colorspace_fragment>
  }`;

function cardMaterial(tex, tile, bias) {
  return new THREE.ShaderMaterial({
    uniforms: { ...uniforms, uMap: { value: tex }, uTile: { value: tile }, uBias: { value: bias } },
    vertexShader: VERT, fragmentShader: FRAG,
  });
}
const quad = new THREE.PlaneGeometry(1, 1);

function cardGeometry(count) {
  const g = new THREE.InstancedBufferGeometry();
  g.index = quad.index; g.setAttribute('position', quad.attributes.position); g.setAttribute('uv', quad.attributes.uv);
  for (const [name, size] of [['iPos', 3], ['iUv', 2], ['iAspect', 1], ['iColor', 3], ['iSeed', 1]])
    g.setAttribute(name, new THREE.InstancedBufferAttribute(new Float32Array(Math.max(count, 1) * size), size));
  g.instanceCount = count;
  return g;
}

// atlas pages: one instanced mesh each
const loader = new THREE.TextureLoader();
const pageTex = await Promise.all(Array.from({ length: PAGES }, (_, p) => loader.loadAsync(`${D}atlas/${p}.jpg`)));
for (const t of pageTex) { t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8; t.flipY = false; }
const pages = pageTex.map(t => {
  const m = new THREE.Mesh(cardGeometry(0), cardMaterial(t, meta.tile / meta.atlas, 0));
  m.frustumCulled = false; scene.add(m); return m;
});
document.getElementById('loading').remove();

// ---------- layout ----------
let world = new Float32Array(N * 3);   // world position per image
let shown = new Int32Array(0);          // ids currently placed
let half = new THREE.Vector3();         // half extent of the volume

function layout() {
  const G = P.grid ? P.gridRes : 0;
  const perm = { xyz: [0, 1, 2], xzy: [0, 2, 1], yzx: [1, 2, 0] }[P.axes];
  const styleIdx = P.style === 'all' ? -1 : meta.styles.indexOf(P.style);
  const ids = [];
  for (let i = 0; i < N; i++) if ((styleIdx < 0 || meta.style[i] === styleIdx) && hash(i) < P.density) ids.push(i);
  const st = [P.stretchX, P.stretchY, P.stretchZ];
  const scale = (G || 40) / 2 * P.spacing;
  const src = i => perm.map(a => raw[i * 3 + a] * (1 - P.equalize) + ranked[i * 3 + a] * P.equalize);
  // normalise the kept points to [-1, 1] so a style filter still fills the volume
  const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
  const v = ids.map(i => { const q = src(i); for (let a = 0; a < 3; a++) { lo[a] = Math.min(lo[a], q[a]); hi[a] = Math.max(hi[a], q[a]); } return q; });
  for (const q of v) for (let a = 0; a < 3; a++) q[a] = ((q[a] - lo[a]) / (hi[a] - lo[a] || 1)) * 2 - 1;

  if (!G) {
    ids.forEach((i, k) => { for (let a = 0; a < 3; a++) world[i * 3 + a] = v[k][a] * scale * st[a]; });
  } else {
    // grid: each image takes the nearest free cell to its embedding position
    const cap = G * G * G;
    if (ids.length > cap) { ids.length = cap; v.length = cap; }
    const used = new Uint8Array(cap);
    const order = ids.map((_, k) => k).sort((a, b) => hash(ids[a] + 7) - hash(ids[b] + 7));
    for (const k of order) {
      const t = v[k].map(x => Math.min(G - 1e-3, (x + 1) / 2 * G));
      const c = t.map(Math.floor);
      let best = -1, bestD = 1e9;
      for (let r = 0; best < 0 && r < G; r++) {
        for (let dx = -r; dx <= r; dx++) for (let dy = -r; dy <= r; dy++) for (let dz = -r; dz <= r; dz++) {
          if (Math.max(Math.abs(dx), Math.abs(dy), Math.abs(dz)) !== r) continue;
          const x = c[0] + dx, y = c[1] + dy, z = c[2] + dz;
          if (x < 0 || y < 0 || z < 0 || x >= G || y >= G || z >= G) continue;
          const cell = (x * G + y) * G + z;
          if (used[cell]) continue;
          const d = (x + .5 - t[0]) ** 2 + (y + .5 - t[1]) ** 2 + (z + .5 - t[2]) ** 2;
          if (d < bestD) { bestD = d; best = cell; }
        }
      }
      used[best] = 1;
      const i = ids[k], x = Math.floor(best / (G * G)), y = Math.floor(best / G) % G, z = best % G;
      [x, y, z].forEach((g, a) => { world[i * 3 + a] = (g + 0.5 - G / 2) * P.spacing * st[a]; });
    }
  }
  shown = Int32Array.from(ids);
  half.set(scale * st[0], scale * st[1], scale * st[2]);

  // fill the per-page instance buffers
  const byPage = Array.from({ length: PAGES }, () => []);
  for (const i of shown) byPage[Math.floor(i / meta.perAtlas)].push(i);
  byPage.forEach((list, p) => {
    const m = pages[p]; m.geometry.dispose(); m.geometry = cardGeometry(list.length);
    writeInstances(m.geometry, list, true);
  });
  hires.clear();
}

function writeInstances(g, list, atlas) {
  const A = g.attributes;
  list.forEach((i, k) => {
    A.iPos.array.set(world.subarray(i * 3, i * 3 + 3), k * 3);
    if (atlas) {
      const r = i % meta.perAtlas;
      A.iUv.array[k * 2] = (r % COLS) / COLS; A.iUv.array[k * 2 + 1] = Math.floor(r / COLS) / COLS;
    }
    A.iAspect.array[k] = aspect[i] || 1;
    const c = styleColor[meta.style[i]]; A.iColor.array.set([c.r, c.g, c.b], k * 3);
    A.iSeed.array[k] = hash(i);
  });
  for (const a of Object.values(A)) a.needsUpdate = true;
}

// ---------- sharp near images ----------
const hires = {
  slots: [], cache: new Map(), loading: new Set(),
  clear() { for (const s of this.slots) { s.mesh.visible = false; s.id = -1; } },
  ensure(n) {
    while (this.slots.length < n) {
      const mesh = new THREE.Mesh(cardGeometry(1), cardMaterial(null, 1, 0.002));
      mesh.frustumCulled = false; mesh.visible = false; mesh.renderOrder = 1; scene.add(mesh);
      this.slots.push({ mesh, id: -1 });
    }
    for (let k = n; k < this.slots.length; k++) { this.slots[k].mesh.visible = false; this.slots[k].id = -1; }
  },
  texture(i) {
    if (this.cache.has(i)) { const t = this.cache.get(i); this.cache.delete(i); this.cache.set(i, t); return t; }
    if (!this.loading.has(i) && this.loading.size < 24) {
      this.loading.add(i);
      loader.load(`${D}thumbs/${i}.jpg`, t => {
        t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8;
        this.loading.delete(i); this.cache.set(i, t);
        while (this.cache.size > Math.max(200, P.hiresCount * 3)) {
          const [old, ot] = this.cache.entries().next().value;
          if (this.slots.some(s => s.id === old)) break;
          ot.dispose(); this.cache.delete(old);
        }
      }, undefined, () => this.loading.delete(i));
    }
    return null;
  },
};

const vp = new THREE.Vector3();
let centerId = -1;
function updateHires() {
  hires.ensure(P.hiresCount);
  const m = camera.matrixWorldInverse.elements;
  const tanY = Math.tan(THREE.MathUtils.degToRad(P.fov / 2)) * 1.15, tanX = tanY * camera.aspect;
  const near = [];
  let bestC = 1e9; centerId = -1;
  for (const i of shown) {
    const x = world[i * 3], y = world[i * 3 + 1], z = world[i * 3 + 2];
    const cz = -(m[2] * x + m[6] * y + m[10] * z + m[14]);
    if (cz <= 0.05 || cz > P.hiresDist) continue;
    const cx = m[0] * x + m[4] * y + m[8] * z + m[12], cy = m[1] * x + m[5] * y + m[9] * z + m[13];
    const sx = Math.abs(cx) / cz, sy = Math.abs(cy) / cz;
    if (sx > tanX + P.size / cz || sy > tanY + P.size / cz) continue;
    near.push([cz, i]);
    const c = (sx * sx + sy * sy) * cz * 0.2 + cz * 0.02;
    if (cz < P.fogFar && sx < 0.25 && sy < 0.25 && c < bestC) { bestC = c; centerId = i; }
  }
  near.sort((a, b) => a[0] - b[0]);
  const want = near.slice(0, P.hiresCount).map(e => e[1]);
  const wantSet = new Set(want);
  const free = hires.slots.filter(s => !wantSet.has(s.id));
  const have = new Set(hires.slots.map(s => s.id));
  for (const i of want) {
    if (have.has(i)) continue;
    const tex = hires.texture(i);
    if (!tex) continue;
    const s = free.pop(); if (!s) break;
    s.id = i; s.mesh.material.uniforms.uMap.value = tex; s.mesh.visible = true;
    writeInstances(s.mesh.geometry, [i], false);
  }
  for (const s of free) { s.mesh.visible = false; if (!wantSet.has(s.id)) s.id = -1; }
}

// ---------- uniforms / camera ----------
function applyUniforms() {
  uniforms.uSize.value = P.size; uniforms.uTint.value = P.tint;
  uniforms.uTunnel.value = P.tunnel; uniforms.uTunnelLen.value = P.tunnelLen;
  uniforms.uFogNear.value = P.fogNear; uniforms.uFogFar.value = Math.max(P.fogFar, P.fogNear + 1);
  uniforms.uNearFade.value = P.nearFade; uniforms.uBg.value.set(P.bg);
  renderer.setClearColor(P.bg);
  camera.fov = P.fov; camera.rotation.x = THREE.MathUtils.degToRad(-P.tilt); camera.updateProjectionMatrix();
}
function resetCamera() { const o = P.grid && P.gridRes % 2 === 0 ? P.spacing / 2 : 0; camera.position.set(o * P.stretchX, o * P.stretchY, half.z + P.spacing * 4); vel.set(0, 0, 0); }

// ---------- menu ----------
const panel = document.getElementById('panel');
let layoutTimer = 0;
buildPanel(panel, P, (key, kind) => {
  saveParams(P);
  if (kind === 'layout') { clearTimeout(layoutTimer); layoutTimer = setTimeout(() => { layout(); if (key === '*') resetCamera(); }, 150); }
  applyUniforms();
});

// ---------- keyboard ----------
const keys = new Set();
const typing = () => ['SELECT', 'INPUT'].includes(document.activeElement?.tagName) && document.activeElement.type !== 'range' && document.activeElement.type !== 'checkbox';
addEventListener('keydown', e => {
  if (typing()) return;
  if (e.key === 'Tab') { e.preventDefault(); panel.classList.toggle('hidden'); return; }
  if (e.key.toLowerCase() === 'r') resetCamera();
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  if (e.key.startsWith('Arrow')) e.preventDefault();
  keys.add(e.key.length === 1 ? e.key.toLowerCase() : e.key);
});
addEventListener('keyup', e => keys.delete(e.key.length === 1 ? e.key.toLowerCase() : e.key));
addEventListener('blur', () => keys.clear());

// ---------- loop ----------
const vel = new THREE.Vector3();
const hud = { name: document.querySelector('#hud .name'), style: document.querySelector('#hud .style') };
function resize() { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); }
addEventListener('resize', resize); resize();

applyUniforms(); layout(); resetCamera();
let last = performance.now();
let frame = 0, lastCenter = -2;
renderer.setAnimationLoop(() => {
  const now = performance.now(), dt = Math.min((now - last) / 1000, 0.05); last = now;
  const k = keys.has('Shift') ? P.boost : 1;
  const want = new THREE.Vector3(
    (keys.has('d') || keys.has('ArrowRight') ? 1 : 0) - (keys.has('q') || keys.has('a') || keys.has('ArrowLeft') ? 1 : 0),
    (keys.has('z') || keys.has('w') ? 1 : 0) - (keys.has('s') ? 1 : 0),
    0);
  want.multiplyScalar(P.panSpeed * k);
  want.z = ((keys.has('ArrowDown') ? 1 : 0) - (keys.has('ArrowUp') ? 1 : 0)) * P.flySpeed * k - P.cruise;
  // glide: velocity eases toward the wanted one
  vel.lerp(want, 1 - Math.exp(-P.damping * dt));
  camera.translateX(vel.x * dt); camera.translateY(vel.y * dt); camera.translateZ(vel.z * dt);
  camera.updateMatrixWorld();
  if (frame++ % 6 === 0) updateHires();
  if (centerId !== lastCenter) {
    lastCenter = centerId;
    hud.name.textContent = centerId < 0 ? '' : meta.names[centerId].replace(/[-_]/g, ' ');
    hud.style.textContent = centerId < 0 ? '' : meta.styles[meta.style[centerId]].replace(/_/g, ' ');
  }
  renderer.render(scene, camera);
});
