// 3D minimap of the cluster tree: a cone tree. The root is at the top; a node sits lower the
// smaller it is (height = log size), and around the axis at the middle of its range of the
// order (angle = where its images are), further out the deeper it is.
// Draws the top of the tree once (dim), then for the current view: the path from the root to
// the roots of the map (bright), the groups of the map (points) and the highlighted group.
import * as THREE from 'three';

export function createTree3D(canvas, T, opts = {}) {
  const { n, ROOT, L, R, size, start } = T;
  const SKELETON = opts.skeleton || 3000;   // nodes of the dim top of the tree
  const parent = new Int32Array(n + T.m).fill(-1);
  for (let i = 0; i < T.m; i++) { parent[L[i]] = n + i; parent[R[i]] = n + i; }
  const logN = Math.log(n);
  const pos = v => {   // node position
    const a = ((start(v) + size(v) / 2) / n) * Math.PI * 2;
    const h = Math.log(size(v)) / logN;          // 1 at the root, 0 for an image
    const r = 1.15 * Math.sqrt(1 - h);
    return [r * Math.cos(a), 2.2 * h - 1.1, r * Math.sin(a)];
  };

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(devicePixelRatio || 1);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 50);
  const ORANGE = 0xff7a1a, GREEN = 0x5cff8a, RED = 0xff2a3a;

  // the skeleton: biggest nodes first, until SKELETON nodes
  const seg = [];
  {
    const pool = [ROOT];
    for (let i = 0; i < pool.length && pool.length < SKELETON; i++) {
      const v = pool[i];
      if (v < n || size(v) < 2) continue;
      for (const c of [L[v - n], R[v - n]]) { seg.push(...pos(v), ...pos(c)); pool.push(c); }
    }
  }
  const lineGeo = a => { const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(a, 3)); return g; };
  scene.add(new THREE.LineSegments(lineGeo(seg), new THREE.LineBasicMaterial({ color: ORANGE, transparent: true, opacity: 0.18 })));
  // the axis and depth rings: the frame
  const frame = [0, 1.2, 0, 0, -1.2, 0];
  for (const h of [0.25, 0.5, 0.75]) {
    const r = 1.15 * Math.sqrt(1 - h), y = 2.2 * h - 1.1;
    for (let k = 0; k < 48; k++) {
      const a = (k / 48) * Math.PI * 2, b = ((k + 1) / 48) * Math.PI * 2;
      frame.push(r * Math.cos(a), y, r * Math.sin(a), r * Math.cos(b), y, r * Math.sin(b));
    }
  }
  scene.add(new THREE.LineSegments(lineGeo(frame), new THREE.LineBasicMaterial({ color: GREEN, transparent: true, opacity: 0.12 })));

  const pathLines = new THREE.LineSegments(lineGeo([]), new THREE.LineBasicMaterial({ color: ORANGE }));
  const groupPts = new THREE.Points(lineGeo([]), new THREE.PointsMaterial({ color: GREEN, size: 3, sizeAttenuation: false }));
  const hiLine = new THREE.LineSegments(lineGeo([]), new THREE.LineBasicMaterial({ color: RED }));
  const marker = new THREE.Mesh(new THREE.OctahedronGeometry(0.05), new THREE.MeshBasicMaterial({ color: RED, wireframe: true }));
  // explored: every map already opened (its roots), kept between visits; drawn in cyan with a point
  // at each, so the unexplored branches are the plain dim ones
  const STORE = opts.store || 'tree3d-explored';
  const explored = new Set(JSON.parse(localStorage.getItem(STORE) || '[]'));
  const CYAN = 0x3ad8ff;
  const doneLines = new THREE.LineSegments(lineGeo([]), new THREE.LineBasicMaterial({ color: CYAN, transparent: true, opacity: 0.7 }));
  const donePts = new THREE.Points(lineGeo([]), new THREE.PointsMaterial({ color: CYAN, size: 5, sizeAttenuation: false }));
  // cleared: a zone seen down to its images. Marked: the roots of a flattened map, and every image shown
  // as its own group; a node is cleared when it or an ancestor is marked, or both its children are cleared
  const CSTORE = STORE + '-cleared';
  const marked = new Set(JSON.parse(localStorage.getItem(CSTORE) || '[]'));
  let memo = new Map();
  function down(v) {   // marked, or both children cleared (iterative: the tree can be deep)
    if (memo.has(v)) return memo.get(v);
    const stack = [v];
    while (stack.length) {
      const u = stack[stack.length - 1];
      if (memo.has(u)) { stack.pop(); continue; }
      if (marked.has(u)) { memo.set(u, true); stack.pop(); continue; }
      if (u < n) { memo.set(u, false); stack.pop(); continue; }
      const a = L[u - n], b = R[u - n];
      if (memo.get(a) === false || memo.get(b) === false) { memo.set(u, false); stack.pop(); continue; }
      if (memo.has(a) && memo.has(b)) { memo.set(u, true); stack.pop(); continue; }
      stack.push(memo.has(a) ? b : a);
    }
    return memo.get(v);
  }
  const cleared = v => { for (let u = v; u >= 0; u = parent[u]) if (marked.has(u)) return true; return down(v); };
  function markCleared(nodes) {
    let changed = false;
    for (const v of nodes) if (!marked.has(v)) { marked.add(v); changed = true; }
    if (!changed) return;
    memo = new Map(); localStorage.setItem(CSTORE, JSON.stringify([...marked])); drawExplored();
  }
  const GOLD = 0xffd84a;
  const clearLines = new THREE.LineSegments(lineGeo([]), new THREE.LineBasicMaterial({ color: GOLD }));
  const clearPts = new THREE.Points(lineGeo([]), new THREE.PointsMaterial({ color: GOLD, size: 6, sizeAttenuation: false }));
  scene.add(clearLines, clearPts);
  let doneKey = '';
  function drawExplored() {
    const key = [...explored].join(',') + '|' + marked.size;
    if (key === doneKey) return; doneKey = key;
    const seen = new Set(), a = [], pts = [];
    for (let v of explored) {
      pts.push(...pos(v));
      while (parent[v] >= 0 && !seen.has(v)) { seen.add(v); a.push(...pos(parent[v]), ...pos(v)); v = parent[v]; }
    }
    doneLines.geometry.dispose(); doneLines.geometry = lineGeo(a);
    donePts.geometry.dispose(); donePts.geometry = lineGeo(pts);
    // cleared zones in gold: up from every marked node while the parent is cleared too; a point at each top
    const cs = new Set(), ca = [], cp = [];
    for (const m0 of marked) {
      let v = m0;
      while (parent[v] >= 0 && !cs.has(v) && cleared(parent[v])) { cs.add(v); ca.push(...pos(parent[v]), ...pos(v)); v = parent[v]; }
      if (!cs.has(v)) { cs.add(v); if (v >= n) cp.push(...pos(v)); }
    }
    clearLines.geometry.dispose(); clearLines.geometry = lineGeo(ca);
    clearPts.geometry.dispose(); clearPts.geometry = lineGeo(cp);
  }
  scene.add(doneLines, donePts, pathLines, groupPts, hiLine, marker);

  // rotation: slow spin, drag to turn
  let yaw = 0, pitch = 0.35, spin = true, drag = null, focusY = 0;
  canvas.addEventListener('pointerdown', e => { drag = [e.clientX, e.clientY]; spin = false; canvas.setPointerCapture(e.pointerId); e.stopPropagation(); });
  canvas.addEventListener('pointermove', e => {
    if (!drag) return;
    yaw += (e.clientX - drag[0]) * 0.01; pitch = Math.max(-1.2, Math.min(1.2, pitch + (e.clientY - drag[1]) * 0.01));
    drag = [e.clientX, e.clientY];
  });
  canvas.addEventListener('pointerup', () => { drag = null; });
  canvas.addEventListener('dblclick', () => { spin = true; });

  let W = 0, H = 0;
  function resize(w, h) {
    if (w === W && h === H) return;
    W = w; H = h; renderer.setSize(w, h, false); canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
    camera.aspect = w / h; camera.updateProjectionMatrix();
  }
  let t0 = performance.now();
  function frameLoop(t) {
    requestAnimationFrame(frameLoop);
    if (!W || canvas.offsetParent === null) return;
    const dt = (t - t0) / 1000; t0 = t;
    if (spin) yaw += dt * 0.25;
    const d = 4.2;
    camera.position.set(d * Math.cos(pitch) * Math.sin(yaw), focusY * 0.5 + d * Math.sin(pitch), d * Math.cos(pitch) * Math.cos(yaw));
    camera.lookAt(0, focusY * 0.5, 0);
    marker.rotation.y += dt * 2;
    marker.scale.setScalar(1 + 0.3 * Math.sin(t / 180));
    renderer.render(scene, camera);
  }
  requestAnimationFrame(frameLoop);

  const chainUp = (v, out) => { while (parent[v] >= 0) { out.push(...pos(parent[v]), ...pos(v)); v = parent[v]; } return out; };
  // roots: the roots of the current map; groups: its groups; g: the highlighted group (or undefined)
  function update(roots, groups, g) {
    if (roots.some(v => !explored.has(v)) && roots[0] !== ROOT) {
      roots.forEach(v => explored.add(v));
      localStorage.setItem(STORE, JSON.stringify([...explored]));
    }
    drawExplored();
    const seen = new Set(), a = [];
    for (let v of roots) {
      while (parent[v] >= 0 && !seen.has(v)) { seen.add(v); a.push(...pos(parent[v]), ...pos(v)); v = parent[v]; }
    }
    // roots down to the groups of the map, thinner: one line per group
    for (const u of groups) {
      let v = u;
      while (parent[v] >= 0 && !roots.includes(v) && !seen.has(v)) { seen.add(v); a.push(...pos(parent[v]), ...pos(v)); v = parent[v]; }
    }
    pathLines.geometry.dispose(); pathLines.geometry = lineGeo(a);
    groupPts.geometry.dispose(); groupPts.geometry = lineGeo(groups.flatMap(pos));
    hiLine.geometry.dispose(); hiLine.geometry = lineGeo(g === undefined ? [] : chainUp(g, []));
    marker.visible = g !== undefined;
    if (g !== undefined) marker.position.set(...pos(g));
    focusY = pos(roots[0])[1];
  }
  const clearExplored = () => { explored.clear(); marked.clear(); memo = new Map(); localStorage.removeItem(STORE); localStorage.removeItem(CSTORE); doneKey = null; drawExplored(); };
  return { resize, update, clearExplored, explored, cleared, markCleared };
}
