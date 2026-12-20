// Every tunable of the viewer. `apply` says what must be redone when it changes:
// layout = recompute positions, uniform = shader only, hires = near image pool.
export const SCHEMA = [
  { group: 'Layout' },
  { key: 'grid', label: 'snap to grid', type: 'check', def: true, apply: 'layout' },
  { key: 'gridRes', label: 'grid cells / axis', type: 'range', min: 10, max: 120, step: 1, def: 48, apply: 'layout' },
  { key: 'equalize', label: 'spread (equalize)', type: 'range', min: 0, max: 1, step: 0.05, def: 0.6, apply: 'layout' },
  { key: 'spacing', label: 'cell spacing', type: 'range', min: 0.5, max: 4, step: 0.05, def: 1.3, apply: 'layout' },
  { key: 'stretchX', label: 'stretch X', type: 'range', min: 0.2, max: 3, step: 0.05, def: 1, apply: 'layout' },
  { key: 'stretchY', label: 'stretch Y', type: 'range', min: 0.2, max: 3, step: 0.05, def: 1, apply: 'layout' },
  { key: 'stretchZ', label: 'stretch depth', type: 'range', min: 0.2, max: 5, step: 0.05, def: 1.5, apply: 'layout' },
  { key: 'axes', label: 'depth axis', type: 'select', options: ['xyz', 'xzy', 'yzx'], def: 'xyz', apply: 'layout' },
  { key: 'density', label: 'images kept', type: 'range', min: 0.02, max: 1, step: 0.01, def: 1, apply: 'layout' },
  { key: 'style', label: 'style filter', type: 'select', options: ['all'], def: 'all', apply: 'layout' },

  { group: 'Cards' },
  { key: 'size', label: 'card size', type: 'range', min: 0.2, max: 3, step: 0.05, def: 1, apply: 'uniform' },
  { key: 'tint', label: 'style tint', type: 'range', min: 0, max: 1, step: 0.05, def: 0, apply: 'uniform' },
  { key: 'hiresCount', label: 'sharp images', type: 'range', min: 0, max: 400, step: 10, def: 120, apply: 'hires' },
  { key: 'hiresDist', label: 'sharp distance', type: 'range', min: 2, max: 80, step: 1, def: 25, apply: 'hires' },

  { group: 'Opening (tunnel)' },
  { key: 'tunnel', label: 'opening radius', type: 'range', min: 0, max: 20, step: 0.1, def: 3, apply: 'uniform' },
  { key: 'tunnelLen', label: 'opening reach', type: 'range', min: 1, max: 80, step: 0.5, def: 6, apply: 'uniform' },

  { group: 'Fog / depth' },
  { key: 'fogNear', label: 'fog start', type: 'range', min: 0, max: 200, step: 1, def: 4, apply: 'uniform' },
  { key: 'fogFar', label: 'fog end', type: 'range', min: 5, max: 400, step: 1, def: 26, apply: 'uniform' },
  { key: 'nearFade', label: 'near fade', type: 'range', min: 0, max: 5, step: 0.05, def: 0.6, apply: 'uniform' },
  { key: 'bg', label: 'background', type: 'color', def: '#0b0b0e', apply: 'uniform' },

  { group: 'Camera' },
  { key: 'fov', label: 'field of view', type: 'range', min: 20, max: 120, step: 1, def: 70, apply: 'uniform' },
  { key: 'tilt', label: 'tilt (table)', type: 'range', min: -60, max: 60, step: 1, def: 0, apply: 'uniform' },

  { group: 'Motion' },
  { key: 'panSpeed', label: 'pan speed', type: 'range', min: 1, max: 60, step: 0.5, def: 10, apply: 'none' },
  { key: 'flySpeed', label: 'fly speed', type: 'range', min: 1, max: 80, step: 0.5, def: 12, apply: 'none' },
  { key: 'boost', label: 'shift boost', type: 'range', min: 1, max: 10, step: 0.5, def: 4, apply: 'none' },
  { key: 'damping', label: 'glide damping', type: 'range', min: 0.5, max: 20, step: 0.5, def: 5, apply: 'none' },
  { key: 'cruise', label: 'auto cruise', type: 'range', min: -10, max: 10, step: 0.1, def: 0, apply: 'none' },
];

export function loadParams(schema = SCHEMA, store = 'art-space-params-v2') {
  const p = Object.fromEntries(schema.filter(s => s.key).map(s => [s.key, s.def]));
  try { Object.assign(p, JSON.parse(localStorage.getItem(store) || '{}')); } catch {}
  return p;
}

export function saveParams(p, store = 'art-space-params-v2') { localStorage.setItem(store, JSON.stringify(p)); }

// Builds the side menu; calls onChange(key, applyKind) after each edit.
export function buildPanel(el, p, onChange, schema = SCHEMA) {
  el.innerHTML = '';
  for (const s of schema) {
    if (s.group) { const h = document.createElement('h3'); h.textContent = s.group; el.append(h); continue; }
    const row = document.createElement('div'); row.className = 'row';
    const lab = document.createElement('label'); lab.textContent = s.label; row.append(lab);
    let input, out;
    if (s.type === 'range') {
      input = Object.assign(document.createElement('input'), { type: 'range', min: s.min, max: s.max, step: s.step, value: p[s.key] });
      out = document.createElement('span'); out.className = 'num'; out.textContent = p[s.key];
      input.oninput = () => { p[s.key] = +input.value; out.textContent = input.value; onChange(s.key, s.apply); };
    } else if (s.type === 'check') {
      input = Object.assign(document.createElement('input'), { type: 'checkbox', checked: p[s.key] });
      input.onchange = () => { p[s.key] = input.checked; onChange(s.key, s.apply); };
    } else if (s.type === 'select') {
      input = document.createElement('select');
      for (const o of s.options) input.append(new Option(o, o));
      input.value = p[s.key];
      input.onchange = () => { p[s.key] = input.value; onChange(s.key, s.apply); };
    } else if (s.type === 'color') {
      input = Object.assign(document.createElement('input'), { type: 'color', value: p[s.key] });
      input.oninput = () => { p[s.key] = input.value; onChange(s.key, s.apply); };
    }
    // give the keyboard back to navigation as soon as the pointer is released
    // (not for dropdowns: blurring on pointerup closes their list as it opens)
    if (s.type !== 'select') input.addEventListener('pointerup', () => setTimeout(() => input.blur(), 0));
    input.addEventListener('change', () => input.blur());
    row.append(input); if (out) row.append(out);
    el.append(row);
  }
  const reset = document.createElement('button'); reset.textContent = 'reset all';
  reset.onclick = () => { for (const s of schema) if (s.key) p[s.key] = s.def; buildPanel(el, p, onChange, schema); onChange('*', 'layout'); };
  el.append(reset);
}
