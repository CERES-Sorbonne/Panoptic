// Concept arrangement of the dendro view: the backend scores every image along the line from
// examples B to examples A (POST /dendro/score). A group's score is the mean of its images.
// Maps then put the groups most like A in the left columns and the ones most like B on the right,
// so one rectangle drag selects one side.
import { DendroTree, size, start } from './dendroTree'

export type Runs = [number, number][] // [start, end) runs of order positions

export interface ConceptScores {
  prefix: Float64Array // prefix[p + 1] = sum of the scores of order positions 0..p
  node(v: number): number // mean score of node v
}

export function conceptScores(t: DendroTree, scores: Float32Array): ConceptScores {
  const prefix = new Float64Array(scores.length + 1)
  for (let p = 0; p < scores.length; p++) prefix[p + 1] = prefix[p] + scores[p]
  return {
    prefix,
    node(v: number) {
      const a = start(t, v), k = size(t, v)
      return (prefix[a + k] - prefix[a]) / k
    },
  }
}

// The runs of fully picked order positions, from pickedPrefix.
export function pickedRuns(picked: Int32Array): Runs {
  const runs: Runs = []
  const n = picked.length - 1
  for (let p = 0; p < n; p++) {
    if (picked[p + 1] === picked[p]) continue
    const last = runs[runs.length - 1]
    if (last && last[1] === p) last[1] = p + 1
    else runs.push([p, p + 1])
  }
  return runs
}

export const runsCount = (r: Runs): number => r.reduce((k, [a, b]) => k + b - a, 0)

// Cell of each group: ranked by score (highest first) and filled column by column; inside a
// column the groups keep their order in `groups` (tree order). Returns the grid (index y * cols + x).
export function arrangeByScore(groups: number[], score: (v: number) => number, cols: number, rows: number): Int32Array {
  const grid = new Int32Array(cols * rows).fill(-1)
  const s = new Map(groups.map(g => [g, score(g)]))
  const pos = new Map(groups.map((g, i) => [g, i]))
  const ranked = groups.slice().sort((a, b) => s.get(b)! - s.get(a)! || pos.get(a)! - pos.get(b)!)
  for (let x = 0; x < cols && x * rows < ranked.length; x++) {
    const col = ranked.slice(x * rows, (x + 1) * rows)
    col.sort((a, b) => pos.get(a)! - pos.get(b)!)
    col.forEach((g, y) => { grid[y * cols + x] = g })
  }
  return grid
}

// The next `k` groups to add to the selection: the unpicked ones with the highest score.
export function growPick(groups: number[], score: (v: number) => number, isPicked: (v: number) => boolean, k: number): number[] {
  return groups.filter(g => !isPicked(g)).sort((a, b) => score(b) - score(a)).slice(0, Math.max(0, k))
}
