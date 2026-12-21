// Tile transitions on the GPU (WebGL2). The two pages of a transition live in one
// texture array: bank 0 and bank 1, one layer per tile. An effect is a list of
// passes; each pass is a shader pair drawn with no vertex buffers: positions come
// from gl_VertexID / gl_InstanceID (tile index, piece index, particle index).
//   tile   : one quad per tile (may extend past the tile), fragment-shader effects
//   pieces : G×G pieces per tile; each quad covers 3×3 cells and the fragment
//            shader keeps only its own Voronoi cell, so pieces are irregular rocks
//   points : G×G particles per tile, moved in the vertex shader
//   full   : one full-screen quad
// The vertex shaders compute where things are at time t: no state is kept per frame.

const D = 'data/';
const meta = await fetch(D + 'meta.json').then(r => r.json());
const COUNT = meta.paths.length;

// ---------- settings ----------
const STORE = 'art-space-tiles-gl-v1';
const DEF = { fx: 'explode', dur: 1, stag: 'effect', spread: 0.4, rand: false, size: 150, gap: 8, dens: 2.5, panel: true };
const P = Object.assign({}, DEF, JSON.parse(localStorage.getItem(STORE) || '{}'));
const save = () => localStorage.setItem(STORE, JSON.stringify(P));

function mulberry(seed) {
  return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
}
const ORDER = (() => {
  const a = new Uint32Array(COUNT), r = mulberry(7);
  for (let i = 0; i < COUNT; i++) a[i] = i;
  for (let i = COUNT - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return a;
})();

// ---------- GLSL ----------
const HDR = /* glsl */`#version 300 es
precision highp float; precision highp int; precision highp sampler2DArray;
uniform vec2 uRes, uOrigin, uCenter;
uniform float uDpr, uT, uTime, uDir, uSpread, uSize, uGap, uSeed, uTexRes;
uniform int uStag, uCols, uRows, uG, uBankA, uBankB, uCountA, uCountB, uSide, uMode;
uniform sampler2DArray uTex;
const float PI = 3.14159265;
float h11(float p){ p = fract(p*.1031); p *= p + 33.33; p *= p + p; return fract(p); }
float h12(vec2 p){ vec3 q = fract(vec3(p.xyx)*.1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y)*q.z); }
vec2 h22(vec2 p){ vec3 q = fract(vec3(p.xyx)*vec3(.1031, .1030, .0973)); q += dot(q, q.yzx + 33.33); return fract((q.xx + q.yz)*q.zy); }
vec3 h32(vec2 p){ vec3 q = fract(vec3(p.xyx)*vec3(.1031, .1030, .0973)); q += dot(q, q.yxz + 33.33); return fract((q.xxy + q.yzz)*q.zyx); }
float vn(vec2 p){ vec2 i = floor(p), f = fract(p), u = f*f*(3. - 2.*f);
  return mix(mix(h12(i), h12(i + vec2(1, 0)), u.x), mix(h12(i + vec2(0, 1)), h12(i + vec2(1, 1)), u.x), u.y); }
float fbm(vec2 p){ float s = 0., a = .5; for (int i = 0; i < 5; i++){ s += a*vn(p); p = p*2.03 + vec2(17.1, 9.3); a *= .5; } return s/.97; }
vec2 curl(vec2 p){ const float e = .05; return vec2(vn(p + vec2(0, e)) - vn(p - vec2(0, e)), vn(p - vec2(e, 0)) - vn(p + vec2(e, 0)))/(2.*e); }
float eo3(float t){ return 1. - pow(1. - t, 3.); }
float eio(float t){ return t < .5 ? 4.*t*t*t : 1. - pow(-2.*t + 2., 3.)/2.; }
float bounce(float t){ const float n = 7.5625, d = 2.75;
  if (t < 1./d) return n*t*t; if (t < 2./d){ t -= 1.5/d; return n*t*t + .75; }
  if (t < 2.5/d){ t -= 2.25/d; return n*t*t + .9375; } t -= 2.625/d; return n*t*t + .984375; }
mat3 rotAxis(vec3 a, float g){ float c = cos(g), s = sin(g), C = 1. - c;
  return mat3(c + a.x*a.x*C, a.y*a.x*C + a.z*s, a.z*a.x*C - a.y*s,
              a.x*a.y*C - a.z*s, c + a.y*a.y*C, a.z*a.y*C + a.x*s,
              a.x*a.z*C + a.y*s, a.y*a.z*C - a.x*s, c + a.z*a.z*C); }
vec3 hue(float h){ return clamp(abs(fract(h + vec3(0., 2./3., 1./3.))*6. - 3.) - 1., 0., 1.); }
vec4 tex(float layer, vec2 uv){ return texture(uTex, vec3(uv, layer)); }
vec2 vseed(vec2 cell, float s){ return cell + .15 + .7*h22(cell + s*17.); }
vec2 impactOf(vec2 o, int i){ return o + uSize*(.3 + .4*h22(vec2(float(i), uSeed))); }

struct Tile { int i; vec2 o; float s; vec2 c; float t; float r; };
Tile tileOf(int i){
  Tile k; k.i = i; int col = i % uCols, row = i / uCols;
  k.o = uOrigin + vec2(float(col), float(row))*(uSize + uGap); k.s = uSize; k.c = k.o + uSize*.5;
  k.r = h11(float(i)*1.37 + uSeed);
  float d = 0., u = uCols > 1 ? float(col)/float(uCols - 1) : 0.;
  if (uStag == 1) d = uDir > 0. ? u : 1. - u;
  else if (uStag == 2){ float v = float(col + row)/max(1., float(uCols + uRows - 2)); d = uDir > 0. ? v : 1. - v; }
  else if (uStag == 3) d = k.r;
  else if (uStag == 4) d = length(k.c - uCenter)/max(1., length(uOrigin + uSize*.5 - uCenter));
  float sp = uStag == 0 ? 0. : uSpread;
  k.t = clamp((uT - d*sp)/(1. - sp), 0., 1.);
  return k;
}
float sideLayer(int i){ return float((uSide == 0 ? uBankA : uBankB) + i); }
int sideCount(){ return uSide == 0 ? uCountA : uCountB; }

// release time (local t) of point uv for the dissolves: magic (mode 0), dust (mode 1)
float relA(vec2 uv, float r){
  if (uMode == 0) return clamp((fbm(uv*3.5 + r*40.) - .25)/.5, 0., 1.)*.5;
  float u = uDir > 0. ? uv.x : 1. - uv.x;
  return (u*.6 + fbm(uv*6. + r*40.)*.4)*.55;
}
float relB(vec2 uv, float r){ return .5 + clamp((fbm(uv*3.5 + r*40. + 7.) - .25)/.5, 0., 1.)*.42; }
// burn front: distance from an ignition point, roughened by noise
float burnN(vec2 uv, float r){ vec2 ig = .2 + .6*h22(vec2(r*91., 3.)); return length(uv - ig)*.85 + (fbm(uv*4. + r*30.) - .5)*.7; }
// melt: how far each column of a tile has run (a few narrow drips over a base sag)
float drip(float u, float r){
  float s = .12 + .15*vn(vec2(u*8., r*10.));
  for (int i = 0; i < 7; i++){ vec3 h = h32(vec2(float(i), r*50.)); float w = .025 + .06*h.y; s += (.4 + 1.6*h.z)*exp(-pow((u - h.x)/w, 2.)); }
  return s;
}
`;
const VHDR = HDR + /* glsl */`
vec2 corner(){ return vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1)); }
vec4 proj(vec3 p){   // pixels (y down, z toward the viewer) -> clip, with perspective
  float D = uRes.y*1.6, w = max(D - p.z, 10.)/D;
  vec2 q = uRes*.5 + (p.xy - uRes*.5)/w, n = q/uRes*2. - 1.;
  return vec4(n.x*w, -n.y*w, 0., w);
}
#define CULL { gl_Position = vec4(2., 2., 2., 1.); gl_PointSize = 0.; return; }
`;
const FHDR = HDR + 'out vec4 o;\n';

const TILE_VARY = 'vec2 vUv; vec2 vPx; flat float vLA; flat float vLB; flat float vT; flat float vR; flat vec2 vO; flat int vI;';
const decl = (q, s) => s.split(';').filter(x => x.trim()).map(x => `${x.trim().startsWith('flat') ? 'flat ' + q + x.trim().slice(4) : q + ' ' + x.trim()};`).join('\n');
const TILE_IN = decl('in', TILE_VARY);
const PT_VARY = 'vec3 vCol; float vA; float vStar;';
const PT_IN = decl('in', PT_VARY);
const PC_VARY = 'vec2 vLocal; flat ivec2 vOwn; flat float vLayer; flat float vSeedS; float vAlpha; float vHeat; float vCrack; vec3 vN;';
const PC_IN = decl('in', PC_VARY);

const VS = {
  TILE: `${decl('out', TILE_VARY)}
uniform vec4 uExp; uniform float uToBottom;
void main(){
  int i = gl_InstanceID; bool a = i < uCountA, b = i < uCountB;
  if (!a && !b) CULL
  Tile k = tileOf(i); vec2 c = corner();
  float bottom = uToBottom > .5 ? (uRes.y + 40. - k.o.y)/k.s : 1. + uExp.w;
  vUv = vec2(mix(-uExp.x, 1. + uExp.z, c.x), mix(-uExp.y, bottom, c.y));
  vPx = k.o + vUv*k.s; vLA = a ? float(uBankA + i) : -1.; vLB = b ? float(uBankB + i) : -1.;
  vT = k.t; vR = k.r; vO = k.o; vI = i;
  gl_Position = proj(vec3(vPx, 0.));
}`,
  FULL: `${decl('out', TILE_VARY)}
void main(){
  vec2 c = corner(); vPx = c*uRes; vUv = c; vLA = -1.; vLB = -1.; vT = uT; vR = 0.; vO = vec2(0); vI = 0;
  gl_Position = vec4(c.x*2. - 1., 1. - c.y*2., 0., 1.);
}`,

  // shards of an explosion: out from an impact point toward the viewer (A); in from deep behind the screen (B)
  EXPLODE: `${decl('out', PC_VARY)}
uniform float uGlobal;
void main(){
  int per = uG*uG, ti = gl_InstanceID/per, pi = gl_InstanceID - ti*per;
  if (ti >= sideCount()) CULL
  Tile k = tileOf(ti); float G = float(uG), cs = k.s/G;
  vec2 cell = vec2(float(pi % uG), float(pi/uG));
  vSeedS = uSeed + float(uSide)*3.1 + float(ti)*.173;
  vec2 sp = vseed(cell, vSeedS), lp = cell - 1. + corner()*3.;
  vLocal = lp; vOwn = ivec2(cell); vLayer = sideLayer(ti);
  vec3 rel = vec3((lp - sp)*cs, 0.);
  vec2 piv = k.o + sp*cs;
  vec3 r3 = h32(cell + vec2(float(ti)*7.13, uSeed + float(uSide)*11.));
  vec2 imp = uGlobal > .5 ? uCenter : impactOf(k.o, ti);
  vec2 d2 = piv - imp; float dist = length(d2); d2 = dist > 1e-3 ? d2/dist : vec2(0., -1.);
  float near = uGlobal > .5 ? exp(-dist/(uRes.y*.7)) : 1. - min(dist/k.s, 1.)*.7;
  vec3 ax = normalize(r3*2. - 1. + 1e-3);
  float t = uGlobal > .5 ? uT : k.t;
  vec3 pos; mat3 R;
  if (uSide == 0){
    float delay = uGlobal > .5 ? dist/uRes.x*.2 : 0.;
    float p = clamp((t - .05 - delay)/(uGlobal > .5 ? .9 : .75), 0., 1.), e = 1. - pow(1. - p, 2.2);
    float speed = uRes.y*(.25 + .9*near)*(.6 + .8*r3.x)*(uGlobal > .5 ? .9 : 1.);
    pos = vec3(piv + d2*speed*e, (250. + 1100.*r3.y*near)*e);
    pos.y += uRes.y*.5*p*p;
    R = rotAxis(ax, (3. + 9.*r3.z*near)*e);
    pos.xy += d2*smoothstep(0., .05, t - delay)*(1. - p)*cs*.15;   // bulge before it blows
    vAlpha = 1. - smoothstep(.55, 1., p);
    vHeat = smoothstep(0., .04, t - delay)*(1. - smoothstep(0., .45, p))*(.4 + .6*near);
    vCrack = smoothstep(0., .03, t - delay);
  } else {
    float delay = uGlobal > .5 ? .22 + (1. - min(dist/(uRes.x*.6), 1.))*.25 : .35 + r3.x*.15;
    float p = clamp((t - delay)/(.98 - delay), 0., 1.), q = 1. - eo3(p);
    float speed = uRes.y*(.3 + .9*near)*(.6 + .8*r3.x);
    pos = vec3(piv + d2*speed*q, -(700. + 2000.*r3.y)*q);
    R = rotAxis(ax, -(4. + 8.*r3.z)*q);
    vAlpha = smoothstep(0., .2, p);
    vHeat = sin(PI*smoothstep(.55, 1., p))*.7;
    vCrack = 1. - smoothstep(.8, 1., p);
  }
  vec3 w = R*rel; vN = R*vec3(0, 0, 1);
  gl_Position = proj(pos + w);
}`,

  // rock pieces: cracks, shake, bottom rows fall first (A); new rocks drop from above and stack (B)
  CRUMBLE: `${decl('out', PC_VARY)}
void main(){
  int per = uG*uG, ti = gl_InstanceID/per, pi = gl_InstanceID - ti*per;
  if (ti >= sideCount()) CULL
  Tile k = tileOf(ti); float G = float(uG), cs = k.s/G;
  vec2 cell = vec2(float(pi % uG), float(pi/uG));
  vSeedS = uSeed + float(uSide)*3.1 + float(ti)*.173;
  vec2 sp = vseed(cell, vSeedS), lp = cell - 1. + corner()*3.;
  vLocal = lp; vOwn = ivec2(cell); vLayer = sideLayer(ti);
  vec3 rel = vec3((lp - sp)*cs, 0.);
  vec2 piv = k.o + sp*cs;
  vec3 r3 = h32(cell + vec2(float(ti)*7.13, uSeed + float(uSide)*11.));
  vec3 ax = normalize(r3*2. - 1. + 1e-3);
  vec3 pos; mat3 R; float t = k.t;
  if (uSide == 0){
    float rl = .14 + .4*(1. - sp.y/G) + .14*r3.x;
    float fp = max(t - rl, 0.)*1.9;
    float shake = smoothstep(0., .1, t)*(1. - step(rl, t));
    vec2 jit = shake*vec2(sin(uTime*71. + r3.x*20.), cos(uTime*63. + r3.y*20.))*1.3;
    pos = vec3(piv + jit + vec2((r3.x - .5)*k.s*.5*fp, uRes.y*1.3*fp*fp - k.s*.2*r3.y*fp), 0.);
    R = rotAxis(ax, fp*(1.5 + 4.*r3.z));
    vAlpha = 1. - smoothstep(.75, 1.2, fp);
    vCrack = smoothstep(0., .12, t); vHeat = 0.;
  } else {
    float land = .45 + .42*(1. - sp.y/G) + .08*r3.x;
    float q = clamp((t - (land - .2))/.2, 0., 1.);
    pos = vec3(piv - vec2(0., (k.o.y + sp.y*cs + 120.)*(1. - bounce(q))), 0.);
    R = rotAxis(ax, (1. - q)*1.2);
    vAlpha = q > 0. ? 1. : 0.;
    vCrack = 1. - smoothstep(0., .1, t - land); vHeat = 0.;
  }
  vec3 w = R*rel; vN = R*vec3(0, 0, 1);
  gl_Position = proj(pos + w);
}`,

  SPARKS: `${decl('out', PT_VARY)}
uniform float uGlobal;
void main(){
  int per = uG*uG, ti = gl_VertexID/per, pi = gl_VertexID - ti*per;
  if (ti >= uCountA) CULL
  Tile k = tileOf(ti); float t = uGlobal > .5 ? uT : k.t;
  vec3 r = h32(vec2(float(pi), float(ti) + uSeed*3.));
  float p = clamp((t - .04)/(.3 + .45*r.x), 0., 1.);
  if (p <= 0. || p >= 1.) CULL
  vec2 imp = uGlobal > .5 ? uCenter + (r.xy - .5)*uSize : impactOf(k.o, ti);
  float a = r.y*2.*PI; vec2 dir = vec2(cos(a), sin(a));
  vec2 pos = imp + dir*uRes.y*(.12 + .5*r.z)*(uGlobal > .5 ? 2.2 : 1.)*eo3(p);
  pos.y += uRes.y*.35*p*p;
  vCol = mix(vec3(1., .95, .7), vec3(1., .3, .04), p)*1.6; vA = 1. - p; vStar = 0.;
  gl_PointSize = (2. + 4.*r.x)*(1. - p*.6)*uDpr;
  gl_Position = proj(vec3(pos, 0.));
}`,

  MOTES: `${decl('out', PT_VARY)}
void main(){
  int per = uG*uG, ti = gl_VertexID/per, pi = gl_VertexID - ti*per;
  if (ti >= uCountA) CULL
  Tile k = tileOf(ti); vec3 r = h32(vec2(float(pi), float(ti)*1.7 + uSeed));
  vec2 uv = r.xy; float rl = .14 + .4*(1. - uv.y) + .14*r.z;
  float a = (k.t - rl + .04)/.6;
  if (a <= 0. || a >= 1.) CULL
  vec2 home = k.o + uv*k.s;
  vec2 pos = home + vec2((r.z - .5)*k.s*.6*a, k.s*.8*a*a) + curl(home*.01 + a)*k.s*.25*a;
  vec3 c = textureLod(uTex, vec3(uv, float(uBankA + ti)), 4.).rgb;
  vCol = mix(c, vec3(.55, .5, .45), .5); vA = .5*(1. - a)*smoothstep(0., .1, a); vStar = 0.;
  gl_PointSize = (4. + 9.*r.x)*(.6 + a)*uDpr;
  gl_Position = proj(vec3(pos, 0.));
}`,

  // magic (mode 0) / dust (mode 1) particles: A leaves where its mask dissolves; B (magic) spirals into place
  DISS: `${decl('out', PT_VARY)}
void main(){
  int per = uG*uG, ti = gl_VertexID/per, pi = gl_VertexID - ti*per;
  if (ti >= sideCount()) CULL
  Tile k = tileOf(ti); float G = float(uG), sz = k.s/G;
  vec2 cell = vec2(float(pi % uG), float(pi/uG));
  vec3 r = h32(cell + float(ti)*3.7 + uSeed);
  vec2 uv = (cell + .5)/G, home = k.o + uv*k.s;
  vec3 c = textureLod(uTex, vec3(uv, sideLayer(ti)), log2(max(1., uTexRes/G))).rgb;
  vec2 pos; vStar = 0.;
  if (uSide == 0){
    float life = uMode == 0 ? .45 : .5, a = (k.t - relA(uv, k.r))/life;
    if (a <= 0. || a >= 1.) CULL
    if (uMode == 0){
      vec2 fl = curl(home*.012 + vec2(0., a*1.5) + r.xy*3.);
      pos = home + vec2(sin(a*6. + r.x*6.28)*k.s*.15*a, -k.s*1.1*eo3(a)) + fl*k.s*.3*a;
      float tw = .55 + .45*sin(uTime*18. + r.y*40.);
      vCol = mix(c, hue(.55 + r.z*.35 + a*.3)*.8 + .15, a*.6); vA = (1. - a)*tw*.85;
      vStar = r.z > .985 ? 2. : .55;
      gl_PointSize = (sz*1.4*(1. - a*.5) + 1.)*(vStar > 1.5 ? 6. : 1.)*uDpr;
    } else {
      vec2 fl = curl(home*.008 + a*.8 + r.xy*2.);
      pos = home + vec2(-uDir*k.s*1.3*eo3(a), -k.s*.45*a) + fl*k.s*.45*a;
      vCol = c*(.9 - a*.3); vA = (1. - a*a);
      gl_PointSize = sz*(1.4 - a*.7)*uDpr;
    }
  } else {
    float arr = relB(uv, k.r), q = (k.t - (arr - .3))/.3;
    if (q <= 0. || q >= 1.) CULL
    float e = eo3(q); vec2 rl = home - k.c;
    float ra = length(rl), aa = atan(rl.y, rl.x), R0 = k.s*(.55 + .75*r.x), a0 = aa + 2.5 + r.y*2.;
    float ang = mix(a0, aa, e), rad = mix(R0, ra, e);
    pos = k.c + rad*vec2(cos(ang), sin(ang));
    vCol = mix(hue(.55 + r.z*.35)*.8 + .2, c, e); vA = sin(PI*q)*.9; vStar = r.z > .985 ? 2. : .6;
    gl_PointSize = (sz*(1.2 + (1. - e)*1.5) + 1.)*uDpr;
  }
  gl_Position = proj(vec3(pos, 0.));
}`,

  // burn: embers (mode 0) and smoke (mode 1) leave where the fire front passes
  EMBER: `${decl('out', PT_VARY)}
void main(){
  int per = uG*uG, ti = gl_VertexID/per, pi = gl_VertexID - ti*per;
  if (ti >= uCountA) CULL
  Tile k = tileOf(ti); vec3 r = h32(vec2(float(pi), float(ti)*2.3 + uSeed));
  vec2 uv = r.xy, home = k.o + uv*k.s;
  float rl = (burnN(uv, k.r) + .2)/1.45, life = uMode == 0 ? .25 + .25*r.z : .55;
  float a = (k.t - rl)/life;
  if (a <= 0. || a >= 1.) CULL
  vec2 pos; vStar = 0.;
  if (uMode == 0){
    pos = home + vec2(0., -k.s*.9*a) + curl(home*.02 + vec2(0., uTime*.6))*k.s*.18*a;
    float fl = .6 + .4*sin(uTime*30. + r.z*50.);
    vCol = mix(vec3(1., .85, .45), vec3(1., .22, .02), a)*fl*1.8; vA = 1. - a;
    gl_PointSize = (1.5 + 3.*r.z)*(1. - a*.5)*uDpr;
  } else {
    pos = home + vec2((r.z - .5)*k.s*.3*a, -k.s*1.3*a) + curl(home*.01 + a*.7)*k.s*.35*a;
    vCol = vec3(.16, .14, .13); vA = .3*sin(PI*a);
    gl_PointSize = (10. + 26.*a)*uDpr;
  }
  gl_Position = proj(vec3(pos, 0.));
}`,

  // black hole: every pixel spirals into the page centre (A) and is flung back out to its place (B)
  HOLE: `${decl('out', PT_VARY)}
void main(){
  int per = uG*uG, ti = gl_VertexID/per, pi = gl_VertexID - ti*per;
  if (ti >= sideCount()) CULL
  Tile k = tileOf(ti); float G = float(uG), sz = k.s/G;
  vec2 cell = vec2(float(pi % uG), float(pi/uG));
  vec3 r = h32(cell + float(ti)*5.1 + uSeed);
  vec2 uv = (cell + .5)/G, home = k.o + uv*k.s;
  vec3 c = textureLod(uTex, vec3(uv, sideLayer(ti)), log2(max(1., uTexRes/G))).rgb;
  vec2 rl = home - uCenter; float r0 = length(rl), a0 = atan(rl.y, rl.x), q, rad, ang;
  if (uSide == 0){
    q = clamp((k.t - r.x*.12)/.6, 0., 1.);
    if (q >= 1.) CULL
    rad = r0*(1. - pow(q, 1.7)); ang = a0 + 7.*pow(q, 2.4)*(.8 + .4*r.y);
    vA = 1. - smoothstep(.85, 1., q);
  } else {
    q = clamp((k.t - .42 - r.x*.08)/.48, 0., 1.);
    if (q <= 0.) CULL
    float e = 1. - q;
    rad = r0*(1. - pow(e, 1.7)); ang = a0 - 7.*pow(e, 2.4)*(.8 + .4*r.y);
    vA = smoothstep(0., .08, q);
  }
  vec2 pos = uCenter + rad*vec2(cos(ang), sin(ang));
  float heat = 1. - smoothstep(0., uRes.y*.3, rad);
  vCol = mix(c, mix(vec3(1., .5, .15), vec3(.85, .92, 1.), heat), heat*.8)*(1. + heat*.5);
  vStar = heat*.5; vA *= 1. - heat*.5;
  gl_PointSize = (sz*1.35*(1. - .5*heat) + .6)*uDpr;
  gl_Position = proj(vec3(pos, 0.));
}`,
};

const FS = {
  REST: `${TILE_IN}
void main(){ if (vLB < 0.) discard; o = tex(vLB, vUv); }`,

  FADE: `${TILE_IN}
uniform vec2 uWin; uniform float uInv;
void main(){
  float L = uSide == 0 ? vLA : vLB; if (L < 0.) discard;
  float a = smoothstep(uWin.x, uWin.y, vT); if (uInv > .5) a = 1. - a;
  if (a <= 0.) discard;
  o = tex(L, vUv)*a;
}`,

  // one Voronoi piece: keep only this cell, light it as a bevelled rock / glass shard
  PIECE: `${PC_IN}
uniform vec3 uHeatCol; uniform float uRock;
void main(){
  vec2 p = vLocal; float G = float(uG);
  if (p.x < 0. || p.y < 0. || p.x > G || p.y > G) discard;
  vec2 ip = floor(p), best = vec2(-9.); float f1 = 9., f2 = 9.;
  for (int j = -1; j <= 1; j++) for (int i = -1; i <= 1; i++){
    vec2 c = ip + vec2(i, j);
    if (c.x < 0. || c.y < 0. || c.x >= G || c.y >= G) continue;
    float d = length(p - vseed(c, vSeedS));
    if (d < f1){ f2 = f1; f1 = d; best = c; } else if (d < f2) f2 = d;
  }
  if (ivec2(best) != vOwn) discard;
  float edge = 1. - smoothstep(0., .1, f2 - f1);
  vec3 c = tex(vLayer, p/G).rgb;
  vec2 away = normalize(p - vseed(vec2(vOwn), vSeedS) + 1e-4);
  vec3 n = normalize(vN + vec3(away*edge*uRock*vCrack, 0.)*sign(vN.z + 1e-4));
  vec3 L = normalize(vec3(-.5, -.7, .9));
  float diff = .5 + .5*abs(dot(n, L)), spec = pow(max(dot(reflect(-L, n), vec3(0, 0, 1)), 0.), 24.);
  c = c*diff*(1. - edge*vCrack*.55) + spec*.25*vCrack;
  c += uHeatCol*(vHeat*.35 + edge*vCrack*vHeat*2.);
  o = vec4(c*vAlpha, vAlpha);
}`,

  // point sprites. uAdd 1: additive glow; 0: soft alpha; 2: alpha that turns additive with vStar (heat)
  POINT: `${PT_IN}
uniform int uAdd;
void main(){
  vec2 pc = gl_PointCoord - .5; float d = length(pc)*2.;
  if (uAdd == 1){
    float f = exp(-d*d*3.5);
    if (vStar > .5) f = max(f*.5, (exp(-abs(pc.x)*60.) + exp(-abs(pc.y)*60.))*max(0., 1. - d)*1.5);
    o = vec4(vCol*f*vA, 0.);
  } else if (uAdd == 2){
    if (vStar > 1.5){
      float f = (exp(-abs(pc.x)*50.) + exp(-abs(pc.y)*50.))*max(0., 1. - d) + exp(-d*d*12.);
      o = vec4(vec3(1., .95, .85)*f*vA, 0.); return;
    }
    float f = 1. - smoothstep(.6, 1., d);
    o = vec4(vCol*f*vA, f*vA*(1. - vStar));
  } else {
    float f = 1. - smoothstep(.3, 1., d);
    o = vec4(vCol*f*vA, f*vA);
  }
}`,

  // magic (mode 0) / dust (mode 1): A dissolves along the release map, B (magic) appears with a glowing edge
  MASK: `${TILE_IN}
void main(){
  vec4 res = vec4(0);
  if (vLB >= 0.){
    if (uMode == 0){
      float d = vT - relB(vUv, vR);
      if (d > 0.){
        float glow = 1. - smoothstep(0., .06, d);
        vec3 g = hue(fract(vUv.x*.3 + vUv.y*.2 + uTime*.3))*.6 + .5;
        res = vec4(tex(vLB, vUv).rgb + g*glow*.8, 1.);
      }
    } else res = tex(vLB, vUv)*smoothstep(.35, .8, vT);
  }
  if (vLA >= 0.){
    float d = relA(vUv, vR) - vT;
    if (d > 0.){
      float edge = 1. - smoothstep(0., .04, d);
      vec3 c = tex(vLA, vUv).rgb;
      c = uMode == 0 ? c + (hue(fract(vUv.y*.5 + uTime*.4))*.7 + .3)*edge*.9 : c*(1. - edge*.45);
      res = vec4(c, 1.);
    }
  }
  o = res;
}`,

  BURN: `${TILE_IN}
void main(){
  vec4 res = vLB >= 0. ? tex(vLB, vUv) : vec4(0);
  float th = vT*1.45 - .2;
  if (vLA >= 0.){
    float d = burnN(vUv, vR) - th;
    if (d > 0.){
      float hot = 1. - smoothstep(0., .12, d);
      vec2 uv = vUv + (vec2(vn(vUv*12. + uTime*2.), vn(vUv*12. - uTime*2. + 5.)) - .5)*.025*hot;
      vec3 c = tex(vLA, uv).rgb;
      c = mix(c, c*vec3(.6, .4, .22), 1. - smoothstep(.04, .17, d));            // scorched
      c = mix(c, vec3(.05, .03, .02), 1. - smoothstep(.014, .05, d));            // charred rim
      float fire = 1. - smoothstep(0., .022, d), fl = .7 + .3*vn(vUv*30. + uTime*8.);
      c += vec3(1., .5, .1)*fire*2.4*fl + vec3(1., .9, .55)*pow(fire, 3.)*1.6;
      res = vec4(c, 1.);
    } else if (d > -.04) res.rgb += vec3(1., .4, .05)*(1. + d/.04)*.5*res.a;      // embers on what's behind
  }
  o = res;
}`,

  MELT: `${TILE_IN}
void main(){
  if (vLA < 0. || vUv.x < 0. || vUv.x > 1.) discard;
  float tm = clamp(vT/.85, 0., 1.), m = pow(tm, 1.7);
  float span = (uRes.y - vO.y)/uSize*.55;
  float D = drip(vUv.x, vR)*m*span, top = D*.45, bot = 1. + D, v = vUv.y;
  if (v < top || v > bot + .02) discard;
  float vn01 = (v - top)/(bot - top);
  float uw = vUv.x + sin(v*9. - uTime*2.5 + vUv.x*5.)*.012*m;
  vec3 c = tex(vLA, vec2(clamp(uw, 0., 1.), clamp(vn01, 0., 1.))).rgb;
  const float e = .004;
  float slope = (drip(vUv.x + e, vR) - drip(vUv.x - e, vR))/(2.*e)*m*span;
  float head = exp(-(bot - v)*16./(1. + D*.3));
  c = mix(c, c*c*1.5, m*.45);                                 // wet: deeper colours
  c *= 1. - clamp(abs(slope)*.015, 0., .45);                  // drip sides in shade
  c += vec3(1.)*(head*m*.55 + pow(max(0., sin(vUv.x*34. + D*4.)), 30.)*m*.35);
  float a = (1. - smoothstep(bot - .015, bot + .01, v))*(1. - smoothstep(.8, 1., vT))*(1. - smoothstep(uRes.y - 60., uRes.y, vPx.y));
  o = vec4(c*a, a);
}`,

  POUR: `${TILE_IN}
void main(){
  if (vLB < 0.) discard;
  float e = eio(clamp((vT - .28)/.72, 0., 1.));
  float lead = drip(vUv.x, vR + 3.)*.15;
  float f = e*1.5 - .32 + lead*(1. - e*.6), dep = f - vUv.y;
  if (dep < -.01) discard;
  float wet = 1. - smoothstep(0., .28, dep);
  vec3 c = tex(vLB, vec2(vUv.x, vUv.y - wet*.06)).rgb;
  float head = exp(-max(dep, 0.)*28.);
  c = mix(c, c*c*1.4, wet*.5) + head*.45;
  float a = smoothstep(-.01, .006, dep);
  o = vec4(c*a, a);
}`,

  SHOCK: `${TILE_IN}
void main(){
  if (vLA < 0.) discard;
  float p = clamp((vT - .04)/.45, 0., 1.); if (p <= 0. || p >= 1.) discard;
  float r = length(vPx - impactOf(vO, vI))/uSize, R = eo3(p)*.6;
  float ring = exp(-pow((r - R)/(.03 + .06*p), 2.))*(1. - p), flash = exp(-r*r*18.)*exp(-p*9.)*1.6;
  o = vec4(vec3(1., .75, .45)*(ring*.3 + flash), 0.);
}`,

  NOVA: `${TILE_IN}
void main(){
  float r = length(vPx - uCenter)/uRes.y, p = clamp(uT/.6, 0., 1.);
  float R = eo3(p)*1.4, ring = exp(-pow((r - R)/(.02 + .08*p), 2.))*(1. - p);
  float flash = exp(-r*r*10.)*exp(-uT*10.)*3., halo = exp(-r*4.)*exp(-uT*5.)*.6;
  o = vec4(vec3(1., .8, .55)*(ring + flash + halo) + vec3(.4, .6, 1.)*ring*.5, 0.);
}`,

  CORE: `${TILE_IN}
void main(){
  vec2 d = vPx - uCenter; float r = length(d)/uRes.y, a = atan(d.y, d.x);
  float s = sqrt(sin(PI*clamp(uT, 0., 1.))), R = .05*s;
  float hole = 1. - smoothstep(R*.85, R, r);
  float sw = a*3. + uTime*5. - r*40.;
  float disk = exp(-pow((r - R*1.7)/(R*.7 + 1e-3), 2.))*(.55 + .45*vn(vec2(sw, r*25.)))*s;
  float flash = exp(-pow((uT - .5)/.035, 2.))*exp(-r*7.)*2.5;
  o = vec4(vec3(1., .6, .25)*disk*2.2 + vec3(.9, .95, 1.)*(flash + exp(-r*9.)*s*.25), hole*s);
}`,

  // ink: B blooms in from a wet spot, blurry and blotchy at first (high mip level), drying sharp
  INK: `${TILE_IN}
void main(){
  vec2 sp = .25 + .5*h22(vec2(vR*77., 1.));
  float w = fbm(vUv*2.5 + fbm(vUv*3. + vR*20.)*1.6 + vR*9.);
  float m = length(vUv - sp)*1.25 + (w - .5)*.9, d = vT*1.9 - .35 - m;
  vec4 A = vec4(0), B = vec4(0);
  if (vLA >= 0.){
    float wetA = smoothstep(-.15, 0., d);
    A = textureLod(uTex, vec3(vUv, vLA), 3.*wetA);
    A.rgb = mix(A.rgb, A.rgb*.8 + .2, wetA*.4);
  }
  if (vLB >= 0.){
    float fresh = 1. - smoothstep(0., .35, d);
    B = textureLod(uTex, vec3(vUv + (w - .5)*.04*fresh, vLB), 6.*fresh);
    B.rgb *= 1. - exp(-max(d, 0.)*40.)*.5*step(0., d);          // pigment collects at the edge
  }
  float a = smoothstep(0., .015, d);
  vec4 c = mix(A, B, a);
  c.rgb *= .95 + .05*h12(floor(vPx*uDpr));
  o = vec4(c.rgb*c.a, c.a);
}`,

  // one ripple across the whole page from its centre; refraction with chromatic split
  RIPPLE: `${TILE_IN}
vec3 chroma(float L, vec2 uv, vec2 off){
  return vec3(tex(L, uv + off*1.25).r, tex(L, uv + off).g, tex(L, uv + off*.75).b);
}
void main(){
  vec2 d = vPx - uCenter; float r = length(d)/uRes.y; vec2 dir = d/max(length(d), 1.);
  float front = uT*(length(uRes)/uRes.y*.62 + .1), x = r - front, amp = .05*(1. - uT*.5);
  float wave = sin(x*55.)*exp(-x*x*90.)*amp + (x < 0. ? sin(x*38.)*exp(x*5.)*amp*.5 : 0.);
  vec2 off = dir*wave*.6;
  vec3 A = vLA >= 0. ? chroma(vLA, vUv, off) : vec3(0);
  vec3 B = vLB >= 0. ? chroma(vLB, vUv, off) : vec3(0);
  float aA = vLA >= 0. ? 1. : 0., aB = vLB >= 0. ? 1. : 0.;
  float k = smoothstep(.012, -.012, x);
  float spec = max(0., cos(x*55.))*exp(-x*x*90.)*.35*(1. - uT*.5);
  float a = mix(aA, aB, k);
  o = vec4((mix(A*aA, B*aB, k) + spec*a), a);
}`,
};

// ---------- effects ----------
// pass: { vs, fs, kind: tile|pieces|points|full, side (0 = old page A, 1 = new page B), G (pieces/particles per side, or 'dens'), u: uniforms }
const ORANGE = [1, .45, .1], CYAN = [.45, .8, 1];
const FX = {
  explode: { name: 'explode', stag: 'random', dur: 1900, passes: [
    { vs: 'EXPLODE', fs: 'PIECE', kind: 'pieces', side: 1, G: 9, u: { uHeatCol: CYAN, uRock: .6 } },
    { vs: 'EXPLODE', fs: 'PIECE', kind: 'pieces', side: 0, G: 9, u: { uHeatCol: ORANGE, uRock: .6 } },
    { vs: 'TILE', fs: 'SHOCK', kind: 'tile', u: { uExp: [.7, .7, .7, .7] } },
    { vs: 'SPARKS', fs: 'POINT', kind: 'points', side: 0, G: 6, u: { uAdd: 1 } },
  ] },
  supernova: { name: 'supernova', stag: 'none', dur: 2400, passes: [
    { vs: 'EXPLODE', fs: 'PIECE', kind: 'pieces', side: 1, G: 7, u: { uGlobal: 1, uHeatCol: CYAN, uRock: .6 } },
    { vs: 'EXPLODE', fs: 'PIECE', kind: 'pieces', side: 0, G: 7, u: { uGlobal: 1, uHeatCol: ORANGE, uRock: .6 } },
    { vs: 'FULL', fs: 'NOVA', kind: 'full' },
    { vs: 'SPARKS', fs: 'POINT', kind: 'points', side: 0, G: 5, u: { uGlobal: 1, uAdd: 1 } },
  ] },
  crumble: { name: 'crumble', stag: 'random', dur: 2800, passes: [
    { vs: 'CRUMBLE', fs: 'PIECE', kind: 'pieces', side: 1, G: 6, u: { uHeatCol: [0, 0, 0], uRock: 1.6 } },
    { vs: 'CRUMBLE', fs: 'PIECE', kind: 'pieces', side: 0, G: 6, u: { uHeatCol: [0, 0, 0], uRock: 1.6 } },
    { vs: 'MOTES', fs: 'POINT', kind: 'points', side: 0, G: 12, u: { uAdd: 0 } },
  ] },
  magic: { name: 'magic', stag: 'random', dur: 3000, passes: [
    { vs: 'TILE', fs: 'MASK', kind: 'tile', u: { uMode: 0 } },
    { vs: 'DISS', fs: 'POINT', kind: 'points', side: 0, G: 'dens', u: { uMode: 0, uAdd: 2 } },
    { vs: 'DISS', fs: 'POINT', kind: 'points', side: 1, G: 'dens', u: { uMode: 0, uAdd: 2 } },
  ] },
  dust: { name: 'turn to dust', stag: 'sweep', dur: 2800, passes: [
    { vs: 'TILE', fs: 'MASK', kind: 'tile', u: { uMode: 1 } },
    { vs: 'DISS', fs: 'POINT', kind: 'points', side: 0, G: 'dens', u: { uMode: 1, uAdd: 0 } },
  ] },
  burn: { name: 'burn', stag: 'random', dur: 2800, passes: [
    { vs: 'TILE', fs: 'BURN', kind: 'tile' },
    { vs: 'EMBER', fs: 'POINT', kind: 'points', side: 0, G: 10, u: { uMode: 1, uAdd: 0 } },
    { vs: 'EMBER', fs: 'POINT', kind: 'points', side: 0, G: 22, u: { uMode: 0, uAdd: 1 } },
  ] },
  melt: { name: 'melt', stag: 'random', dur: 3000, passes: [
    { vs: 'TILE', fs: 'POUR', kind: 'tile' },
    { vs: 'TILE', fs: 'MELT', kind: 'tile', u: { uToBottom: 1, uExp: [.02, 0, .02, 0] } },
  ] },
  blackhole: { name: 'black hole', stag: 'center', dur: 3400, passes: [
    { vs: 'TILE', fs: 'FADE', kind: 'tile', u: { uSide: 0, uWin: [0, .05], uInv: 1 } },
    { vs: 'HOLE', fs: 'POINT', kind: 'points', side: 0, G: 'dens', u: { uAdd: 2 } },
    { vs: 'HOLE', fs: 'POINT', kind: 'points', side: 1, G: 'dens', u: { uAdd: 2 } },
    { vs: 'TILE', fs: 'FADE', kind: 'tile', u: { uSide: 1, uWin: [.9, 1] } },
    { vs: 'FULL', fs: 'CORE', kind: 'full' },
  ] },
  ink: { name: 'ink bloom', stag: 'random', dur: 2400, passes: [{ vs: 'TILE', fs: 'INK', kind: 'tile' }] },
  ripple: { name: 'ripple', stag: 'none', dur: 1900, passes: [{ vs: 'TILE', fs: 'RIPPLE', kind: 'tile', u: { uExp: [0, 0, 0, 0] } }] },
};
const FX_KEYS = Object.keys(FX);
const PASS_DEF = { uSide: 0, uMode: 0, uAdd: 0, uGlobal: 0, uExp: [0, 0, 0, 0], uToBottom: 0, uHeatCol: [0, 0, 0], uRock: 0, uWin: [0, 1], uInv: 0 };
const REST = { vs: 'TILE', fs: 'REST', kind: 'tile' };

// ---------- GL ----------
const cv = document.getElementById('cv');
const gl = cv.getContext('webgl2', { antialias: true, alpha: false, premultipliedAlpha: true });
if (!gl) { document.body.innerHTML = '<p style="padding:2em">WebGL2 is not available.</p>'; throw new Error('no webgl2'); }
gl.bindVertexArray(gl.createVertexArray());
gl.enable(gl.BLEND);
gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);   // premultiplied; alpha 0 = additive

const progs = new Map();
function compile(type, src, name) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src); gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(s);
    console.error(name, log, src.split('\n').map((l, i) => `${i + 1}: ${l}`).join('\n'));
    throw new Error(`${name}: ${log}`);
  }
  return s;
}
function prog(vs, fs) {
  const key = vs + '|' + fs;
  let p = progs.get(key);
  if (p) return p;
  const pr = gl.createProgram();
  gl.attachShader(pr, compile(gl.VERTEX_SHADER, VHDR + VS[vs], vs));
  gl.attachShader(pr, compile(gl.FRAGMENT_SHADER, FHDR + FS[fs], fs));
  gl.linkProgram(pr);
  if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error(`${key}: ${gl.getProgramInfoLog(pr)}`);
  const uni = {};
  for (let i = 0, n = gl.getProgramParameter(pr, gl.ACTIVE_UNIFORMS); i < n; i++) {
    const info = gl.getActiveUniform(pr, i);
    uni[info.name] = { loc: gl.getUniformLocation(pr, info.name), type: info.type };
  }
  p = { pr, uni };
  progs.set(key, p);
  return p;
}
function set(p, name, v) {
  const u = p.uni[name];
  if (!u) return;
  switch (u.type) {
    case gl.FLOAT: gl.uniform1f(u.loc, v); break;
    case gl.FLOAT_VEC2: gl.uniform2fv(u.loc, v); break;
    case gl.FLOAT_VEC3: gl.uniform3fv(u.loc, v); break;
    case gl.FLOAT_VEC4: gl.uniform4fv(u.loc, v); break;
    default: gl.uniform1i(u.loc, v);
  }
}

// texture array: bank b holds layers [b*cap, (b+1)*cap)
let texArr = null, cap = 0, texRes = 256;
const cropCv = document.createElement('canvas'), cropCtx = cropCv.getContext('2d');
function allocTex(n) {
  if (texArr) gl.deleteTexture(texArr);
  cap = n;
  texRes = P.size * devicePixelRatio > 170 ? 256 : 128;
  texArr = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D_ARRAY, texArr);
  gl.texStorage3D(gl.TEXTURE_2D_ARRAY, Math.log2(texRes) + 1, gl.RGBA8, texRes, texRes, 2 * cap);
  gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  cropCv.width = cropCv.height = texRes;
  bankCount[0] = bankCount[1] = 0;
}

// ---------- images ----------
const cache = new Map();
function load(idx) {
  let I = cache.get(idx);
  if (!I) {
    I = new Image();
    I._p = new Promise(res => { I.onload = I.onerror = () => res(I); });
    I.src = `${D}thumbs/${idx}.jpg`;
    cache.set(idx, I);
    if (cache.size > 1500) for (const k of cache.keys()) { cache.delete(k); if (cache.size <= 1200) break; }
  }
  return I;
}
const pageImgs = start => { const out = []; for (let k = 0; k < L.n && start + k < COUNT; k++) out.push(load(ORDER[start + k])); return out; };
const bankCount = [0, 0];
async function fillBank(bank, start) {
  const imgs = pageImgs(start);
  await Promise.race([Promise.all(imgs.map(I => I._p)), new Promise(r => setTimeout(r, 2500))]);
  gl.bindTexture(gl.TEXTURE_2D_ARRAY, texArr);
  imgs.forEach((I, k) => {
    cropCtx.fillStyle = '#222'; cropCtx.fillRect(0, 0, texRes, texRes);
    if (I.complete && I.naturalWidth) {
      const w = I.naturalWidth, h = I.naturalHeight, m = Math.min(w, h);
      cropCtx.drawImage(I, (w - m) / 2, (h - m) / 2, m, m, 0, 0, texRes, texRes);
    }
    gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, bank * cap + k, texRes, texRes, 1, gl.RGBA, gl.UNSIGNED_BYTE, cropCv);
  });
  gl.generateMipmap(gl.TEXTURE_2D_ARRAY);
  bankCount[bank] = imgs.length;
}

// ---------- layout ----------
let W, H, L;
function layout() {
  const dpr = devicePixelRatio || 1;
  W = innerWidth; H = innerHeight;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); cv.style.width = W + 'px'; cv.style.height = H + 'px';
  const aw = W - (P.panel ? 250 : 0), m = 24, s = P.size, gp = P.gap;
  const cols = Math.max(1, Math.floor((aw - 2 * m + gp) / (s + gp))), rows = Math.max(1, Math.floor((H - 2 * m - 20 + gp) / (s + gp)));
  const x0 = (aw - cols * (s + gp) + gp) / 2, y0 = (H - 20 - rows * (s + gp) + gp) / 2;
  L = { cols, rows, n: cols * rows, x0, y0, CX: x0 + (cols * (s + gp) - gp) / 2, CY: y0 + (rows * (s + gp) - gp) / 2 };
}

// ---------- state ----------
const STAG = ['effect', 'none', 'sweep', 'diagonal', 'random', 'center'];
const STAG_ID = { none: 0, sweep: 1, diagonal: 2, random: 3, center: 4 };
let start = 0, curBank = 0, trans = null, last = null, slow = false, effectIdx = Math.max(0, FX_KEYS.indexOf(P.fx)), busy = false;

function begin(bankA, bankB, dir, key) {
  const fx = FX[key], mode = P.stag === 'effect' ? fx.stag : P.stag;
  trans = { bankA, bankB, dir, fx, elapsed: 0, dur: fx.dur * P.dur, stag: STAG_ID[mode], seed: Math.random() * 100 };
  last = { bankA, bankB, dir };
}
async function nav(d) {
  if (busy) return;
  const ns = start + d * L.n;
  if (ns < 0 || ns >= COUNT) return;
  busy = true;
  if (trans) trans = null;
  const nb = 1 - curBank;
  await fillBank(nb, ns);
  start = ns;
  if (P.rand) selectFx(effectIdx + 1 + Math.floor(Math.random() * (FX_KEYS.length - 1)));
  begin(curBank, nb, d, FX_KEYS[effectIdx]);
  curBank = nb;
  busy = false;
  pageImgs(start + L.n); if (start >= L.n) pageImgs(start - L.n);   // prefetch
  hud();
}
function replay() { if (last && !busy) begin(last.bankA, last.bankB, last.dir, FX_KEYS[effectIdx]); }

// ---------- render ----------
function draw(pass, tr, T, now) {
  const p = prog(pass.vs, pass.fs);
  gl.useProgram(p.pr);
  const G = pass.G === 'dens' ? Math.max(8, Math.round(P.size / P.dens)) : (pass.G || 1);
  const u = Object.assign({}, PASS_DEF, pass.side != null ? { uSide: pass.side } : null, pass.u);
  const common = {
    uRes: [W, H], uOrigin: [L.x0, L.y0], uCenter: [L.CX, L.CY], uDpr: devicePixelRatio || 1, uT: T, uTime: now / 1000,
    uDir: tr.dir, uSpread: P.spread, uSize: P.size, uGap: P.gap, uSeed: tr.seed, uTexRes: texRes,
    uStag: tr.stag, uCols: L.cols, uRows: L.rows, uG: G, uBankA: tr.bankA * cap, uBankB: tr.bankB * cap,
    uCountA: tr.countA, uCountB: tr.countB, uTex: 0,
  };
  for (const k in common) set(p, k, common[k]);
  for (const k in u) set(p, k, u[k]);
  const cnt = u.uSide ? tr.countB : tr.countA;
  if (pass.kind === 'tile') gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, Math.max(tr.countA, tr.countB));
  else if (pass.kind === 'full') gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  else if (pass.kind === 'pieces' && cnt) gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, cnt * G * G);
  else if (pass.kind === 'points' && cnt) gl.drawArrays(gl.POINTS, 0, cnt * G * G);
}

let prev = performance.now(), fpsN = 0, fpsT = prev, fps = 0;
function frame(now) {
  const dt = Math.min(100, now - prev); prev = now;
  fpsN++; if (now - fpsT > 500) { fps = Math.round(fpsN * 1000 / (now - fpsT)); fpsN = 0; fpsT = now; hud(); }
  gl.viewport(0, 0, cv.width, cv.height);
  gl.clearColor(.043, .043, .055, 1); gl.clear(gl.COLOR_BUFFER_BIT);
  if (texArr) {
    if (trans) {
      trans.elapsed += dt / (slow ? 4 : 1);
      const T = Math.min(1, trans.elapsed / trans.dur);
      const tr = { ...trans, countA: bankCount[trans.bankA], countB: bankCount[trans.bankB] };
      for (const pass of trans.fx.passes) draw(pass, tr, T, now);
      if (T >= 1) trans = null;
    } else {
      draw(REST, { bankA: 0, bankB: curBank, countA: 0, countB: bankCount[curBank], dir: 1, stag: 0, seed: 0 }, 1, now);
    }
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
  effectIdx = ((i % FX_KEYS.length) + FX_KEYS.length) % FX_KEYS.length;
  P.fx = FX_KEYS[effectIdx]; save();
  [...fxBox.children].forEach((b, j) => b.classList.toggle('on', j === effectIdx));
  hud();
}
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
let regridTimer = 0;
const regrid = () => { clearTimeout(regridTimer); regridTimer = setTimeout(async () => {
  trans = null; last = null; layout(); allocTex(L.n); start = Math.floor(start / L.n) * L.n; curBank = 0; await fillBank(0, start); hud();
}, 120); };
bind('dur', 'dur', v => `×${(+v).toFixed(2)}`);
bind('stag', 'stag');
bind('spread', 'spread', v => (+v).toFixed(2));
bind('rand', 'rand');
bind('size', 'size', v => `${v} px`, regrid);
bind('gap', 'gap', v => `${v} px`, regrid);
bind('dens', 'dens', v => `${v} px`);
$('panel').classList.toggle('hidden', !P.panel);

function hud() {
  if (!L) return;
  const pages = Math.ceil(COUNT / L.n), fx = FX[FX_KEYS[effectIdx]];
  $('hud').innerHTML = `page <span class="num">${(start / L.n | 0) + 1}</span> / <span class="num">${pages}</span> · effect <b>${fx.name}</b>`
    + `${P.rand ? ' (random)' : ''}${slow ? ' · <b>slow motion</b>' : ''} · <span class="num">${fps}</span> fps · ←/→ pages, ↑/↓ effects, space replay`;
}

addEventListener('keydown', e => {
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

// compile everything up front so a shader error shows at load, not mid-transition
prog(REST.vs, REST.fs);
for (const k of FX_KEYS) for (const p of FX[k].passes) prog(p.vs, p.fs);

layout();
allocTex(L.n);
await fillBank(0, 0);
selectFx(effectIdx);
pageImgs(L.n);
requestAnimationFrame(frame);
