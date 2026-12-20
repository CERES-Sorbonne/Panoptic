// The cluster tree sent by POST /projects/{id}/dendro/tree, and the helpers that read it.
// Ids: 0..n-1 are images, n..n+m-1 are internal nodes (array index id - n).
// Every node is the range [start, start + size) of `order`.

export const DENDRO_MAGIC = 0x31444e44
export const STATUS_OK = 0, STATUS_NO_VECTORS = 1, STATUS_NO_SCIPY = 2
const HEADER = 8
const VERSION = 1

export interface DendroTree {
  n: number; root: number; m: number
  L: Int32Array; R: Int32Array; SZ: Int32Array; REP: Int32Array; ST: Int32Array
  SSE: Float32Array; order: Int32Array; posOf: Int32Array; leafSrc: Int32Array
}

export interface DendroResponse { status: number; nMissing: number; nRequested: number; tree: DendroTree | null }

function positions(order: Int32Array): Int32Array {
  const posOf = new Int32Array(order.length)
  order.forEach((id, i) => { posOf[id] = i })
  return posOf
}

// Reads the binary response. Throws when the magic number is wrong.
export function parseResponse(buf: ArrayBuffer): DendroResponse {
  if (buf.byteLength < HEADER * 4) throw new Error('dendro: response too short')
  const [magic, status, n, root, m, nMissing, nRequested] = new Int32Array(buf, 0, HEADER)
  if (magic !== DENDRO_MAGIC) throw new Error('dendro: bad magic')
  if (status !== STATUS_OK) return { status, nMissing, nRequested, tree: null }
  if (buf.byteLength !== HEADER * 4 + 4 * (6 * m + 2 * n)) throw new Error('dendro: bad length')
  const arr = (k: number) => new Int32Array(buf, HEADER * 4 + k * m * 4, m)
  const order = new Int32Array(buf, HEADER * 4 + 6 * m * 4, n)
  const tree: DendroTree = {
    n, root, m,
    L: arr(0), R: arr(1), SZ: arr(2), REP: arr(3), ST: arr(4),
    SSE: new Float32Array(buf, HEADER * 4 + 5 * m * 4, m),
    order,
    posOf: positions(order),
    leafSrc: new Int32Array(buf, HEADER * 4 + (6 * m + n) * 4, n),
  }
  return { status, nMissing, nRequested, tree }
}

// Writes a response in the same format as the backend (used by tests and harnesses).
export function encodeResponse(r: DendroResponse): ArrayBuffer {
  const t = r.status === STATUS_OK ? r.tree : null
  const n = t ? t.n : 0, m = t ? t.m : 0
  const buf = new ArrayBuffer(HEADER * 4 + (t ? 4 * (6 * m + 2 * n) : 0))
  new Int32Array(buf, 0, HEADER).set([DENDRO_MAGIC, r.status, n, t ? t.root : 0, m, r.nMissing, r.nRequested, VERSION])
  if (!t) return buf
  const parts = [t.L, t.R, t.SZ, t.REP, t.ST]
  parts.forEach((a, k) => new Int32Array(buf, HEADER * 4 + k * m * 4, m).set(a))
  new Float32Array(buf, HEADER * 4 + 5 * m * 4, m).set(t.SSE)
  new Int32Array(buf, HEADER * 4 + 6 * m * 4, n).set(t.order)
  new Int32Array(buf, HEADER * 4 + (6 * m + n) * 4, n).set(t.leafSrc)
  return buf
}

// Small seeded random generator (mulberry32).
function rng(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let x = Math.imul(a ^ (a >>> 15), 1 | a)
    x = (x + Math.imul(x ^ (x >>> 7), 61 | x)) ^ x
    return ((x ^ (x >>> 14)) >>> 0) / 4294967296
  }
}

// A random valid tree: random pair merges, depth-first order (left before right),
// rep = rep of the bigger child, SSE = size * random.
export function synthTree(n: number, seed = 1): DendroTree {
  const rand = rng(seed)
  const m = Math.max(0, n - 1)
  const L = new Int32Array(m), R = new Int32Array(m), SZ = new Int32Array(m), REP = new Int32Array(m)
  const ST = new Int32Array(m), SSE = new Float32Array(m)
  const active: number[] = Array.from({ length: n }, (_, i) => i)
  const sz = (v: number) => (v < n ? 1 : SZ[v - n])
  const rp = (v: number) => (v < n ? v : REP[v - n])
  for (let i = 0; i < m; i++) {
    const a = active.splice(Math.floor(rand() * active.length), 1)[0]
    const b = active.splice(Math.floor(rand() * active.length), 1)[0]
    L[i] = a; R[i] = b
    SZ[i] = sz(a) + sz(b)
    REP[i] = sz(b) > sz(a) ? rp(b) : rp(a)
    SSE[i] = SZ[i] * rand()
    active.push(n + i)
  }
  const root = n === 1 ? 0 : n + m - 1
  const order = new Int32Array(n)
  let pos = 0
  const stack = n > 0 ? [root] : []
  while (stack.length) {
    const v = stack.pop()!
    if (v < n) { order[pos++] = v; continue }
    ST[v - n] = pos
    stack.push(R[v - n], L[v - n])
  }
  return { n, root, m, L, R, SZ, REP, ST, SSE, order, posOf: positions(order), leafSrc: Int32Array.from(order.keys()) }
}

export const size = (t: DendroTree, v: number): number => (v < t.n ? 1 : t.SZ[v - t.n])
export const rep = (t: DendroTree, v: number): number => (v < t.n ? v : t.REP[v - t.n])
export const start = (t: DendroTree, v: number): number => (v < t.n ? t.posOf[v] : t.ST[v - t.n])
export const holds = (t: DendroTree, v: number, p: number): boolean => p >= start(t, v) && p < start(t, v) + size(t, v)

// A level: its roots, in tree order.
export const levelSize = (t: DendroTree, roots: number[]): number => roots.reduce((k, v) => k + size(t, v), 0)
// The image of the biggest root.
export const levelRep = (t: DendroTree, roots: number[]): number =>
  rep(t, roots.reduce((a, b) => (size(t, b) > size(t, a) ? b : a)))
