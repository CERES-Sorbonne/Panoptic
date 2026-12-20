// Request building and selection helpers for the dendrogram view.
// The selection is Panoptic's slot mask; a leaf counts as picked when all its slots are selected.
import { DendroTree, size, start } from './dendroTree'

export interface DendroRequest {
  sha1s: string[]       // unique, sorted
  offsets: Int32Array   // sha1s.length + 1; slots of sha1s[k] are slots[offsets[k] .. offsets[k+1]]
  slots: Int32Array
  noSha1: number        // slots without a sha1
}

// Groups the collection slots by sha1.
export function buildRequest(rootSlots: ArrayLike<number>, sha1Of: (slot: number) => string | null | undefined): DendroRequest {
  const bySha1 = new Map<string, number[]>()
  let noSha1 = 0
  for (let i = 0; i < rootSlots.length; i++) {
    const slot = rootSlots[i], s = sha1Of(slot)
    if (!s) { noSha1++; continue }
    let list = bySha1.get(s)
    if (!list) bySha1.set(s, list = [])
    list.push(slot)
  }
  const sha1s = [...bySha1.keys()].sort()
  const offsets = new Int32Array(sha1s.length + 1)
  sha1s.forEach((s, k) => { offsets[k + 1] = offsets[k] + bySha1.get(s)!.length })
  const slots = new Int32Array(offsets[sha1s.length])
  sha1s.forEach((s, k) => slots.set(bySha1.get(s)!, offsets[k]))
  return { sha1s, offsets, slots, noSha1 }
}

// Cache key: vector type, count and FNV-1a 32 of the sorted sha1s joined by '\n'.
export function requestKey(vectorTypeId: number, sha1s: string[]): string {
  const sorted = [...sha1s].sort()
  let h = 0x811c9dc5
  const text = sorted.join('\n')
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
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
