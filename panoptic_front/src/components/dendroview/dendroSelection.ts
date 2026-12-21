// Request building and selection helpers for the dendrogram view.
// The selection is Panoptic's slot mask; a leaf counts as picked when all its slots are selected.
import { DendroTree, size, start } from './dendroTree'

export interface DendroRequest {
  ids: Int32Array       // content ids, unique, sorted
  offsets: Int32Array   // ids.length + 1; slots of ids[k] are slots[offsets[k] .. offsets[k+1]]
  slots: Int32Array
  noContent: number     // slots without a content id
}

// slots < 2^26 and content ids < 2^27 pack into one exact float64 sort key
const SLOT_BITS = 67108864

// Groups the collection slots by content id (`contentOf`: <= 0 when the slot has none).
export function buildRequest(rootSlots: ArrayLike<number>, contentOf: (slot: number) => number): DendroRequest {
  const keys = new Float64Array(rootSlots.length)
  let n = 0
  for (let i = 0; i < rootSlots.length; i++) {
    const slot = rootSlots[i], c = contentOf(slot)
    if (c > 0) keys[n++] = c * SLOT_BITS + slot
  }
  const sorted = keys.subarray(0, n).sort()
  const slots = new Int32Array(n)
  const ids: number[] = [], offs: number[] = [0]
  let last = -1
  for (let i = 0; i < n; i++) {
    const c = Math.floor(sorted[i] / SLOT_BITS)
    slots[i] = sorted[i] - c * SLOT_BITS
    if (c !== last) {
      if (last !== -1) offs.push(i)
      ids.push(c)
      last = c
    }
  }
  if (n) offs.push(n)
  return { ids: Int32Array.from(ids), offsets: Int32Array.from(offs), slots, noContent: rootSlots.length - n }
}

// Cache key: vector type, count and FNV-1a 32 of the sorted content ids.
export function requestKey(vectorTypeId: number, ids: Int32Array): string {
  const sorted = Int32Array.from(ids).sort()
  let h = 0x811c9dc5
  for (let i = 0; i < sorted.length; i++) {
    let v = sorted[i]
    for (let b = 0; b < 4; b++, v >>>= 8) {
      h ^= v & 0xff
      h = Math.imul(h, 0x01000193)
    }
  }
  return `${vectorTypeId}:${sorted.length}:${(h >>> 0).toString(16)}`
}

export function leafSlots(t: DendroTree, r: DendroRequest, leaf: number): Int32Array {
  const k = t.leafSrc[leaf]
  return r.slots.subarray(r.offsets[k], r.offsets[k + 1])
}

// prefix[p+1] = prefix[p] + (leaf order[p] fully selected ? 1 : 0). No mask means nothing is selected.
export function pickedPrefix(t: DendroTree, r: DendroRequest, mask: Uint8Array | undefined): Int32Array {
  const prefix = new Int32Array(t.n + 1)
  for (let p = 0; p < t.n; p++) {
    let on = 0
    if (mask) {
      const s = leafSlots(t, r, t.order[p])
      on = s.length > 0 ? 1 : 0
      for (let i = 0; i < s.length && on; i++) if (!mask[s[i]]) on = 0
    }
    prefix[p + 1] = prefix[p] + on
  }
  return prefix
}

// Number of picked leaves under node v.
export function pickedCount(t: DendroTree, prefix: Int32Array, v: number): number {
  const a = start(t, v)
  return prefix[a + size(t, v)] - prefix[a]
}

// Every slot of every leaf under the given nodes.
export function slotsOfNodes(t: DendroTree, r: DendroRequest, nodes: number[]): number[] {
  const out: number[] = []
  for (const v of nodes) {
    const a = start(t, v), b = a + size(t, v)
    for (let p = a; p < b; p++) for (const s of leafSlots(t, r, t.order[p])) out.push(s)
  }
  return out
}
