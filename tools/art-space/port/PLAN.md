# Port of the dendro cluster map to Panoptic: the plan

Prototype (read-only): tools/art-space/web/dendro.js, dendro.html, gilbert.js; tools/art-space/tree.py.
Each task below is done by one agent. Read "Rules", "Contract", and your task.

## Decisions
- The tree is computed by a core backend route, `POST /projects/{id}/dendro/tree`. Input: a vector type id and the distinct sha1s of the current filtered collection. Output: a binary response.
  - scipy is imported lazily, only for Ward linkage. k-means and PCA use plain numpy.
  - If scipy is missing, the route returns a status inside the header, not an HTTP error. The axios interceptor would otherwise pop a notification.
- The algorithm is a recursive version of tree.py:
  - At most 2000 images: Ward linkage directly.
  - More: k-means on a PCA-64 projection into K = clamp(ceil(len/64), 2, 1024) clusters, Ward over the cluster means, then recurse into each cluster.
  - rep, SSE and the depth-first order are as in tree.py.
- Cache on disk: one `.npz` per key in `project.folder/'dendro'`, at most 8 files. The key is sha256(ALGO_VERSION, vector type id, sorted sha1s that have a vector). The front also keeps a 3-entry in-memory cache.
- Selection is Panoptic's selection, in the collection's namespace:
  - It is a slot mask in the row store: `col.select(slots, ns)`, `deselect`, `clearSelection(ns)`, `selectionMask(ns)`, `selectionTick(ns)`, `selectedCount(ns)`, with `ns = collection.selectionNamespace`.
  - A leaf counts as picked when all its slots are selected.
  - The selection is cleared on every level change.
- Front logic lives in pure TS modules under `panoptic_front/src/components/dendroview/`, using relative imports only. The Vue components render `nav.cells()` and forward input to `DendroNav`. `DendroGrid.vue` uses no stores (all data comes in props), so a scratch Vite harness can mount it.
- Settings:
  - Cell size is the pane's `view.imageSize`.
  - The rest go in an optional `view.dendroOptions`, edited in a toolbar gear dropdown.
  - Dropped from the prototype: the style legend, the name/style HUD and the bg colour.
  - Minimap colour: hue = 300 * start / n.
  - Key repeat is fixed at 160 ms. Keys act only while the view has focus; the view focuses itself on pointerenter unless an input is focused.
- Panoptic's grouping and sort are ignored by this view.
- Panoptic facts:
  - `ViewType` union in `src/data/models/tab.ts`. `ViewPanel.vue` renders by `view.type`. `ViewSelectionDropdown.vue` lists the views. `GraphView.vue` is the pattern for optional option blocks filled by a watch.
  - Rows: `collection.result.root.slots` are indexes into `collection.col`. `col.sha1s()[slot]` gives the image hash. `collection.version.value` ticks on change.
  - Thumbnails: `useDataStore().baseImgUrl + 'by_size/' + sha1 + '?size=N'`, with N a power of 2, at least 128.
  - Vectors: `project.get_vectors(type_id=…, sha1=[…])` and `project._media.get_vector_sha1s(type_id)`. The front gets vector types from `useMediaStore().vectorTypes`.
  - `withToolTip.vue` translates only keys starting with `main.`, `modals.`, `dropdown.`, `btn.` or `map.`. So new keys go under `main.dendro.*` and `main.menu.*`.

## Contract: binary response (little-endian)
- Header: `int32[8] = [MAGIC=0x31444E44, status, n, root, m, nMissing, nRequested, version=1]`.
- status: 0 = ok, 1 = no vectors, 2 = scipy missing.
- If ok, then:
  - `left[m]`, `right[m]`, `size[m]`, `rep[m]`, `start[m]` (int32)
  - `sse[m]` (float32)
  - `order[n]` (int32)
  - `leafSrc[n]` (int32): the leaf's index in the request's sha1 list
- Total length: `32 + 4*(6m+2n)` bytes.
- Ids follow scipy: 0..n-1 are images, n..n+m-1 are internal nodes (array index `id-n`). With n=1: m=0 and root=0.

## Rules (every task)
- **Never** `git commit`, stage or stash. Don't touch the staged user changes in `opti/` or the other files. Don't edit the prototype.
- **Tooltips:** button hover descriptions use `WithToolTip` (`panoptic_front/src/components/tooltips/withToolTip.vue`, usually imported as `wTT`). **Never** use `title=`.
- **Numbers:** every visible number gets `class="num"`. A number inside an i18n sentence goes through `components/utils/NumText.vue` (`<NumText keypath="…" :values="{count: n.toLocaleString()}"/>`).
- **i18n:** keys under `main.dendro.*` or `main.menu.*`, in both `src/locales/en.json` and `fr.json`.
- **No production build:** do NOT run `vite build` or `npm run build` (it overwrites the tracked `panoptic_back/panoptic/html`).
- **Type-check:** `cd /Users/david/Panoptic/panoptic_front && npx vue-tsc --noEmit`. Only the existing error at `test/group/sim/ops.ts(322,34)` is allowed.
- **Pure modules:** `src/components/dendroview/*.ts` (except `thumbCache.ts`) use relative imports only: no `@/`, no `vue`, no DOM.
- **Front spec run** (`$SCRATCH` = your scratchpad):
  `cd /Users/david/Panoptic/panoptic_front && /Users/david/.npm/_npx/beb367dfa21eb3f5/node_modules/.bin/esbuild test/dendro/specs/<name>.ts --bundle --platform=node --format=esm --outfile="$SCRATCH/<name>.mjs" && node --test "$SCRATCH/<name>.mjs"`
  Specs use `node:test` and `node:assert/strict`, and import sources relatively (`../../../src/components/dendroview/…`).
- **Backend tests:** pytest is not in the venv.
  - Install once: `uv pip install --python /Users/david/Panoptic/panoptic_back/.venv/bin/python --target "$SCRATCH/pydeps" pytest`
  - Run: `cd /Users/david/Panoptic/panoptic_back && PYTHONPATH="$SCRATCH/pydeps" .venv/bin/python -m pytest test/<file>.py -q`
- **Processes:** start servers in the background, record their PIDs, and kill only those PIDs. Never `pkill -f`. The user's backend may run on 8000 and their Vite on 5173: use 8766 (backend) and 5199 (Vite).
- **Playwright:**
  - `require('/Users/david/.npm/_npx/705bc6b22212b352/node_modules/playwright-core')`
  - `chromium.launch({ executablePath: '/Users/david/Library/Caches/ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-mac-arm64/chrome-headless-shell' })`
- When done, report: the files changed, the checks run with their results, and anything left open.

## Task 1: backend tree builder
**Files (new):** `panoptic_back/panoptic/core/dendro/__init__.py` (empty), `panoptic_back/panoptic/core/dendro/tree.py`, `panoptic_back/test/test_dendro_tree.py`.

**Interface:**
```python
ALGO_VERSION = 1
DIRECT = 2000
MAGIC = 0x31444E44; STATUS_OK, STATUS_NO_VECTORS, STATUS_NO_SCIPY = 0, 1, 2
class ScipyMissing(RuntimeError): ...
class Tree(NamedTuple):
    n: int; root: int
    left: np.ndarray; right: np.ndarray; size: np.ndarray; rep: np.ndarray; start: np.ndarray  # int64[m]
    sse: np.ndarray   # float32[m]
    order: np.ndarray # int64[n]
def pca_reduce(x, dims=64, sample=20_000, seed=0) -> np.ndarray
def kmeans_labels(x, k, iters=25, sample=100_000, seed=0) -> np.ndarray
def build_tree(emb, seed=0) -> Tree      # raises ScipyMissing
def encode_response(status, n_requested, n_missing, tree=None, leaf_src=None) -> bytes
```

**Port from tree.py:**
- the `add()` merge bookkeeping with scipy ids
- the depth-first walk for order/start/size (left before right)
- rep = `argmax(eo[a:a+k] @ s)`, with `sse = max(0, k - s·s/k)`
- reps handed down (parents before children)
- the tree.bin write order, which becomes `encode_response`

**New code:**
1. Normalize rows to unit length (`max(norm, 1e-12)`).
2. `kmeans_labels`:
   - fit on a random sample of at most `sample` rows, starting from random distinct rows
   - assign in chunks of 65536 by `argmin(-2·x@c.T + |c|²)`
   - update centroids with argsort plus `np.add.reduceat`
   - an empty cluster keeps its old centroid
3. Recursive `build(idx)`:
   - 1 member → the leaf
   - at most DIRECT members → `scipy linkage(emb[idx], 'ward')`
   - otherwise:
     - k-means on the PCA projection (computed once for the whole set when d > 64) with K = min(1024, max(2, ceil(len/64)))
     - compact the labels
     - if only one cluster comes out → `np.array_split(idx, 2)`
     - recurse into each cluster
     - Ward over the full-dimension cluster means, merging the cluster roots with `add`
4. Import scipy inside `build_tree`; an ImportError becomes `ScipyMissing`.
5. `assert m == n - 1`.

**Tests:** a helper `check(t, n)` that asserts:
- `m == n-1`
- each node's leaf set equals `set(order[start:start+size])`
- `size == size(left) + size(right)`
- `rep` lies inside its own range
- a child that holds its parent's rep has the same rep
- `sse >= 0`
- `order` is a permutation of `range(n)`

Cases:
- n = 1, 2 and 3
- 4 separated blobs of 50 points in 16 dimensions: each blob equals the leaf set of some node
- n = 6000, d = 32 (the k-means branch): passes in under 30 s
- 2500 identical vectors: terminates and `check` passes
- `encode_response` length and header are right; status-only responses are 32 bytes
- same seed → identical arrays

## Task 2: backend cache and route (after task 1)
**Files:**
- `panoptic_back/panoptic/core/dendro/cache.py` (new)
- `panoptic_back/panoptic/core/project/project.py`: add `def get_vector_sha1s(self, type_id: int) -> set[str]: return self._media.get_vector_sha1s(type_id)` next to `get_vectors`
- `panoptic_back/panoptic/routes/project_routes.py`: the route, in the "Media" section near `/vector_types`
- `panoptic_back/test/test_dendro_route.py` (new)

**Interface:**
```python
MAX_FILES = 8
def cache_key(vector_type_id, sha1s_sorted) -> str   # sha256(f"{ALGO_VERSION}\n{id}\n" + "\n".join(...))[:32]
def load(folder, key) -> Tree | None
def save(folder, key, tree) -> None                  # tmp file + os.replace; prune the oldest by mtime past MAX_FILES
def tree_response(project, vector_type_id, sha1s, force=False) -> bytes
class _DendroTreeRequest(BaseModel): vector_type_id: int; sha1s: list[str]; force: bool = False
@project_router.post('/dendro/tree') -> Response(media_type='application/octet-stream')
```

**Logic of `tree_response`:**
1. Unknown vector type → 404.
2. Drop duplicate sha1s from the request.
3. `present = sorted(set(req) & project.get_vector_sha1s(id))`.
4. `present` empty → the `STATUS_NO_VECTORS` header.
5. Compute the key; `load` unless `force`.
6. On a miss:
   - `vecs = project.get_vectors(type_id=id, sha1=present)`
   - stack the rows in `present` order as float32
   - `build_tree`, then `save` to `project.folder/'dendro'`
7. `leaf_src[i]` = the first index of `present[i]` in `req.sha1s`.
8. `n_missing` = distinct requested sha1s minus `len(present)`.
9. Catch `ScipyMissing` → `STATUS_NO_SCIPY`.

**Tests:**
- Fixtures follow `test/test_rows_api.py`: `Project(tmp_path/'proj')`, `start()`, a TestClient with `dependency_overrides[project_routes._dep]`. Vectors are added as in `test/test_plugin_api.py:148`.
- Checks:
  - the ok response's header and length are right; `[req.sha1s[leafSrc[i]]]` is a permutation of the sha1s that have vectors
  - `nMissing` counts the unknown sha1s
  - a second identical call doesn't call `build_tree` (monkeypatch it in `panoptic.core.dendro.cache`) and returns the same bytes
  - `force` rebuilds
  - an unknown type gives 404
  - no vectors gives status 1
  - a monkeypatched `ScipyMissing` gives status 2
  - the 9th cache entry prunes the oldest file

## Task 3: front tree parsing and gilbert
**Files (new):** `panoptic_front/src/components/dendroview/gilbert.ts`, `dendroTree.ts`, `panoptic_front/test/dendro/specs/tree.ts`.

**Interface:**
```ts
export function gilbert(width: number, height: number): [number, number][]   // port web/gilbert.js verbatim
export const DENDRO_MAGIC = 0x31444e44
export const STATUS_OK = 0, STATUS_NO_VECTORS = 1, STATUS_NO_SCIPY = 2
export interface DendroTree { n: number; root: number; m: number
  L: Int32Array; R: Int32Array; SZ: Int32Array; REP: Int32Array; ST: Int32Array
  SSE: Float32Array; order: Int32Array; posOf: Int32Array; leafSrc: Int32Array }
export interface DendroResponse { status: number; nMissing: number; nRequested: number; tree: DendroTree | null }
export function parseResponse(buf: ArrayBuffer): DendroResponse     // throws on a bad magic
export function encodeResponse(r: DendroResponse): ArrayBuffer
export function synthTree(n: number, seed?: number): DendroTree      // random valid tree: random pair merges, DFS order, rep = rep of the bigger child, SSE = size*rand
export function size(t, v), rep(t, v), start(t, v), holds(t, v, p), levelSize(t, roots), levelRep(t, roots)
```

**Port:** the tree block of `dendro.js` (`arr`, `posOf`, `size`, `rep`, `start`, `holds`, `lvSize`, `lvRep`).

**Spec:**
- `gilbert` for (1,1), (1,5), (5,1), (4,4), (7,5), (13,9) and (10,3): every cell visited once; consecutive cells have `max(|dx|,|dy|) == 1`; at most one diagonal step.
- `synthTree(500)` passes `checkTree` (the same invariants as task 1).
- An encode/parse round-trip gives equal arrays.
- Status 1 and status 2 buffers parse with `tree === null`.
- `levelRep` picks the rep of the biggest root.

## Task 4: front screen geometry
**Files (new):** `src/components/dendroview/dendroScreen.ts`, `test/dendro/specs/screen.ts`.

**Interface:**
```ts
export interface Screen { MW: number; MH: number; W: number; H: number; cs: number; offX: number; offY: number; hx: number; hy: number; gap: number }
export function computeScreen(width: number, height: number, cellSize: number, gap: number, wholeCells: boolean): Screen
export function cellAt(s: Screen, x: number, y: number): [number, number] | null   // offset from the centre cell
export function cellRect(s: Screen, i: number): { left: number; top: number; size: number }  // size = cs - gap
```

**Port:** the geometry of `setupView` (`innerWidth`/`innerHeight` become the box), `cellAt`, and the cell position maths. `wholeCells` stands for `fixed() && !flat`.

**Spec:**
- 1920×1080 at cs 150 with whole cells → MW 11, MH 7, `cs = min(1920/11, 1080/7)`.
- A 100×100 box → MW = MH = 3.
- Without whole cells: W and H are odd and cover the box.
- `cellAt` at the box centre → `[0,0]`; outside the grid → `null`.

## Task 5: models, builders and i18n
**Files:**
- `src/data/models/tab.ts`: add `'dendro'` to `ViewType`, the `DendroOptions` interface, and `dendroOptions?: DendroOptions` on `ViewState`, with the "optional, no version bump" comment like `graphOptions`.
- `src/data/lib/builders.ts`: `createDendroOptions()`.
- `src/core/tabBuilders.ts`: `createViewState` sets `dendroOptions: createDendroOptions()`.
- `src/locales/en.json` and `fr.json`.

```ts
export interface DendroOptions {
  vectorTypeId: number | null     // null = the first vector type
  fill: 'screen' | 'groups'       // default 'screen'
  groups: number                  // 4..600, default 80
  split: 'largest' | 'spread'     // default 'largest'
  gap: number                     // 0..30, default 8
  cover: boolean                  // default true
  showCount: boolean              // default true
  minimap: number                 // 0..400, default 180
}
```

**i18n keys (both languages, numbers as `{placeholders}`):**
- `main.menu.dendro_view` ("Cluster map") and `main.menu.dendro_tooltip`.
- Under `main.dendro`:
  - `vector_type`
  - `settings`
  - `fill_screen`, `fill_groups`, `fill_tooltip`
  - `groups_per_map`
  - `split_largest`, `split_spread`, `split_tooltip`
  - `cover`, `show_count`, `gap`, `minimap`
  - `recompute`, `flatten`, `top`
  - `images` ("{count} images"), `selected` ("{count} selected"), `clear_selection`
  - `missing` ("{count} images have no vector and are not shown")
  - `no_vector_type`, `no_vector_type_hint`, `no_vectors`, `scipy_missing`
  - `computing` ("Grouping {count} images…"), `empty`
  - `hud_level` ("Level {level}"), `hud_group` ("group of {count}"), `hud_map` ("map of {count} groups ({cols}×{rows})"), `hud_flat` ("all {count} images"), `hud_cell` ("cell {x},{y}")
  - `help_mouse` (from the prototype's mouse help string, without Tab)
  - `help_keys` (from the `dendro.html` help, without Tab)
  - `help_flat`
  - `crumb` ("Back to this level")

**Checks:** `vue-tsc` passes; both JSON files parse; en and fr have the same `main.dendro` keys.

## Task 6: front map cut and layout (after task 3)
**Files (new):** `src/components/dendroview/dendroMap.ts`, `test/dendro/specs/map.ts`.

**Interface:**
```ts
export type SplitKey = 'largest' | 'spread'
export interface MapOpts { fixed: boolean; MW: number; MH: number; groups: number; split: SplitKey; aspect: number }
export interface DendroMap { roots: number[]; groups: number[]; cols: number; rows: number;
  grid: Int32Array /* cols*rows, -1 empty */; cellOf: Map<number, [number, number]>; wrap: boolean }
export function cut(t, roots, count, split): number[]
export function dims(count, o: MapOpts): [number, number]
export function buildMap(t, roots, o: MapOpts): DendroMap
export function mapGroupAt(mp, x, y): number        // wraps when mp.wrap; -1 for none
export function cellHolding(t, mp, p): [number, number]
export class MapCache { constructor(t: DendroTree, opts: () => MapOpts); get(roots: number[]): DendroMap; clear(): void }
export function nodeColor(t, v): [number, number, number]   // hue = 300*start/n, s 55%, l 55%
```

**Port:** `cut`, `dims`, `mapOf` (which becomes `buildMap` plus `MapCache`), `groupAt`, `cellHolding` and `mod`. "No group" is `-1`, because leaf 0 is valid.

**Spec:**
- `cut` returns `count` groups unless only leaves remain, never splits a leaf, sorts by start, and with `'spread'` splits the highest SSE first.
- Fixed mode with enough nodes: `wrap`, cols = MW and rows = MH.
- A small level: `wrap = false`, `cols ≤ MW`, `rows ≤ MH`.
- `grid` and `cellOf` agree.
- `mapGroupAt` wraps.
- `cellHolding` is right.
- `MapCache` returns the same object for the same roots, and `clear()` drops it.

## Task 7: front request and selection helpers (after task 3)
**Files (new):** `src/components/dendroview/dendroSelection.ts`, `test/dendro/specs/selection.ts`.

**Interface:**
```ts
export interface DendroRequest { sha1s: string[] /* unique, sorted */; offsets: Int32Array /* sha1s.length+1 */; slots: Int32Array; noSha1: number }
export function buildRequest(rootSlots: ArrayLike<number>, sha1Of: (slot: number) => string | null | undefined): DendroRequest
export function requestKey(vectorTypeId: number, sha1s: string[]): string   // `${id}:${len}:${fnv1a32 over sha1s joined by '\n'}`
export function leafSlots(t, r, leaf): Int32Array
export function pickedPrefix(t, r, mask: Uint8Array | undefined): Int32Array   // n+1; chosen[p]=1 iff every slot of leaf order[p] is selected
export function pickedCount(t, prefix, v): number
export function slotsOfNodes(t, r, nodes): number[]
```

**Port:** the selection block of `dendro.js`. The mask is Panoptic's.

**Spec:**
- Duplicate sha1s collapse.
- Null sha1s are counted.
- `requestKey` doesn't depend on order.
- With two slots on one sha1, the leaf counts only when both are selected.
- `slotsOfNodes(root)` returns every slot.

## Task 8: front API client
**File:** `src/data/api/projectApi.ts`, next to `apiGetVectorTypes`.
```ts
export async function apiGetDendroTree(vectorTypeId: number, sha1s: string[], force = false): Promise<ArrayBuffer> {
  const res = await projectApi.post('/dendro/tree', { vector_type_id: vectorTypeId, sha1s, force }, { responseType: 'arraybuffer' })
  return res.data as ArrayBuffer
}
```

## Task 9: front flat plane (after task 6)
**Files (new):** `src/components/dendroview/dendroFlat.ts`, `test/dendro/specs/flat.ts`.

**Interface:**
```ts
export interface FlatPlane { roots: number[]; k: number; cols: number; rows: number;
  img: Int32Array /* leaf or -1 */; grp: Int32Array /* index into map.groups or -1 */; at: Int32Array /* order position -> cell, -1 */;
  saved?: { cam: [number, number]; sel: [number, number]; p: number } }
export function flatOf(t, mp, aspect): FlatPlane
export function flatAt(f, x, y): number
export function flatGroup(f, x, y): number
```

**Port:** `flatOf`, without the minimap canvas.

**Spec:**
- Every leaf appears once.
- `grp` matches the group that holds each leaf.
- `at[posOf[leaf]]` points back to the leaf's cell.
- `cols * rows >= k`.

## Task 10: navigation state machine (after tasks 4, 6, 9)
**Files (new):** `src/components/dendroview/dendroNav.ts`, `test/dendro/specs/nav.ts`.

**Interface:**
```ts
export type FillMode = 'screen' | 'groups'
export interface NavPrefs { cellSize: number; gap: number; fill: FillMode; groups: number; split: SplitKey }
export interface NavBox { width: number; height: number }
export interface NavSelection { picked(v: number): number; clear(): void }
export interface CellView { i: number; node: number /* -1 off */; leaf: number /* image shown, -1 */; group: boolean;
  center: boolean; size: number; picked: number; edges: string /* flat: ' l r t b' subset */ }
export interface HudInfo { level: number; flat: boolean; flatCount: number; groupSize: number | null; groups: number; cols: number; rows: number; x: number; y: number }
export interface CrumbInfo { level: number; leaf: number; size: number; roots: number; here: boolean }
export class DendroNav {
  constructor(tree: DendroTree, prefs: NavPrefs, box: NavBox, selection: NavSelection)
  readonly tree: DendroTree; path: number[][]; cam: [number, number]; sel: [number, number]
  flat: FlatPlane | null; screen: Screen; lastZoom: 'in' | 'out' | null
  fixed(): boolean; mouseMode(): boolean; here(): DendroMap
  groupAt(x: number, y: number): number; hiGroup(): number
  moveTo(x, y): boolean; select(x, y): boolean; pan(dx, dy): boolean
  flatMove(x, y): boolean; hover(sx, sy): boolean; clickCell(sx, sy): boolean
  nextLevel(): { roots: number[]; p: number } | null
  deeper(p?: number): boolean; goTo(level: number): boolean; back(): boolean
  toggleFlat(): boolean; leaveFlat(open: boolean): boolean
  setPrefs(p: NavPrefs): void; setBox(b: NavBox): void       // relayout keeping the highlighted image
  cells(): CellView[]; hud(): HudInfo; crumbs(): CrumbInfo[]
  groupsInScreenRect(a: [number, number], b: [number, number]): number[]
  preloadLeaves(): number[]
}
```
Every move returns `true` when the view changed.

**Port (by function):**
- the state (`path`, `cam`, `sel`, `saved`, `top`, `here`, `hiGroup`, `groupAt`)
- `moveTo`, `select`, `pan`, `flatMove`
- `toggleFlat` and `leaveFlat`: recompute `screen` with `computeScreen(..., fixed && !flat)` instead of `setupView`
- `openAt`, `nextLevel`, `deeper`, `goTo`, `back`
- `relayout`, which becomes `setPrefs`/`setBox`
- `draw`, `drawFlat` and `showPick`, which become `cells()`
- the `hudUpdate` data, which becomes `hud()`/`crumbs()`
- `preload`, which becomes `preloadLeaves()`
- `el.onclick`, which becomes `clickCell`
- the pointermove hover branch, which becomes `hover`
- the rubber-band loop, which becomes `groupsInScreenRect`
- `zoom` sets `lastZoom`; `clearPick` becomes `selection.clear()`

**Spec** (`synthTree(5000)`, box 1500×900, cellSize 150, a spy selection):
- The initial map wraps with MW×MH groups.
- `deeper` pushes a level and calls `clear`, and the highlight holds the old rep.
- `back` restores `cam`/`sel`.
- With picks on 2 groups, `nextLevel().roots` is those groups.
- `deeper` returns false when nothing is left to split.
- A `toggleFlat`/`leaveFlat(false)` round trip restores the state.
- `setBox` keeps the rep under the highlight.
- `cells().length == W*H`, with one `center`.
- In 'groups' mode, `pan` clamps.
- `groupsInScreenRect` over the whole screen returns every visible group.

## Task 11: toolbar (after task 5)
**File (new):** `src/components/dendroview/DendroToolbar.vue`.

**Props:** `options: DendroOptions`, `vectorTypes: VectorType[]`, `total`, `missing`, `selected`, `busy`, `flat`.

**Emits:** `recompute`, `clear-selection`, `flatten`, `top`.

**Content** (layout and CSS like `graphview/ChartToolbar.vue`):
- the vector type select (`components/dropdowns/SelectDropdown.vue`, labels like `vectorName()` in `VectorTypeDropdown.vue`)
- a gear `components/dropdowns/Dropdown.vue` (`#button`/`#popup` slots as in `ViewSelectionDropdown.vue`) holding:
  - fill
  - groups per map (`RangeInput`, only in 'groups' mode)
  - split, cover, counts
  - gap and minimap (`RangeInput`)
  - recompute
- flatten and top buttons in `wTT`
- `NumText` for `images` and `missing`
- a selection chip (`NumText` for `selected`) with an ×, like ChartToolbar

**Checks:** `vue-tsc` passes; no `title=`.

## Task 12: DendroGrid, child stubs and harness (after tasks 5, 10)
**Files (new):**
- `src/components/dendroview/DendroGrid.vue`
- `src/components/dendroview/thumbCache.ts`
- `DendroCrumbs.vue` and `DendroMinimap.vue` as stubs (an empty `<div/>` with their final props)
- `panoptic_front/test/dendro/harness/mount.ts`

**DendroGrid props:**
- `tree`, `prefs: NavPrefs`, `cover`, `showCount`, `minimap`
- `thumbUrl(leaf, px)`
- `selection: NavSelection & { set(nodes: number[], on: boolean): void }`
- `selectionVersion: number`
- `width`, `height`

**Behaviour:**
- Create the nav with `markRaw(new DendroNav(...))`, rebuilt when `tree` changes.
- Watch `prefs` → `setPrefs`; watch the box → `setBox`.
- Bump a `version` ref after each call that returns true. The cells come from a computed over `version` and `selectionVersion`.
- Thumbnail px = `2**ceil(log2(max(128, cs*dpr)))`.

**Port:**
- the cell DOM and CSS from `dendro.html`: `.cell`, the `.group` stacked card, `.count num`, `.edge`, `.pick`, `#rubber`, the zoom keyframes; theme vars for the chrome
- `want`/`preload`, which go into `thumbCache.ts` (an LRU of 2000 `Image` objects)
- the pointer handlers
- the wheel handler (sum 40, 350 ms quiet, `passive: false`, added in `onMounted`)
- `ACTIONS`/`ONCE` with a 160 ms repeat, on the root element (`tabindex=0`, focus on `pointerenter` unless an INPUT, TEXTAREA or SELECT is active); no Tab
- the HUD via `NumText` and `main.dendro.hud_*`, and the help line
- mount `<DendroCrumbs>` (top left) and `<DendroMinimap>` (left, under the crumbs) with `nav`, `version` and `thumbUrl`; they emit `changed`, which bumps `version`
- `defineExpose({ toggleFlat, goTop })`

**Harness `mount.ts`:**
- export `mountDendroHarness(el, n = 3000)`
- `createApp(DendroGrid, {...}).use(i18n from '@/locales/i18n').mount(el)`
- tree: `synthTree(n)`
- thumbnails: SVG data URLs showing the leaf number on a `nodeColor` hue
- selection: a local `Uint8Array`
- import `@fontsource-variable/jetbrains-mono`, `bootstrap-icons/font/bootstrap-icons.css` and the app CSS used by App.vue

**Scratch Vite server (not tracked; `$SCRATCH/harness`):**
- `index.html` with `#app` and `main.ts`
- `main.ts` imports `@/../test/dendro/harness/mount`
- `vite.config.mjs`:
  - `vue` from `/Users/david/Panoptic/panoptic_front/node_modules/@vitejs/plugin-vue/dist/index.mjs`
  - root = the harness dir
  - alias `@` → `/Users/david/Panoptic/panoptic_front/src`
  - `server: { port: 5199, strictPort: true, fs: { allow: [front dir, harness dir] } }`
- Run `/Users/david/Panoptic/panoptic_front/node_modules/.bin/vite --config …` in the background and record the PID.

**Checks:**
- `vue-tsc` passes; no `title=`.
- Playwright (1500×900):
  - the `.cell` count is MW×MH
  - hover moves `.center`
  - a click gives `.pick.all`
  - a drag picks several; shift-drag removes them
  - wheel -120 → 2 crumbs, and the picks are cleared
  - wheel +120 → back
  - `f` shows the edge lines; Escape returns
  - save a screenshot
- Kill the PID.

## Task 13: crumbs (after task 12)
**File:** fill the stub `DendroCrumbs.vue`.

**Props:** `nav`, `version`, `thumbUrl`. **Emits:** `changed`.

**Port:** the crumb part of `hudUpdate` and the `#crumbs` CSS:
- a 64 px thumbnail
- the size in `.num`
- the roots badge (`.num`) when there are several roots
- each crumb in `wTT message="main.dendro.crumb"`
- a click calls `goTo` and emits `changed`

**Check:** in the harness, go 2 levels deep, click the first crumb → 1 crumb and the initial cells.

## Task 14: minimap (after task 12)
**File:** fill the stub `DendroMinimap.vue`.

**Props:** `nav`, `version`, `size`. **Emits:** `changed`.

**Port:** `drawMinimap`, `drawFlatMinimap` and the minimap pointerdown:
- hidden when `size == 0`, and in map mode when `nav.fixed()`
- the flat overview drawn once per FlatPlane into an offscreen canvas, coloured by `nodeColor(tree, map.groups[grp])`
- map cells use `nodeColor`, with alpha by log of size

**Check:** in the harness with fill 'groups', the minimap is visible and a click on its far corner changes the HUD cell; in 'screen' mode it is hidden; after `f` it shows the flat overview.

## Task 15: DendroView and registration (after tasks 7, 8, 11, 12)
**Files:**
- `src/components/dendroview/DendroView.vue` (new)
- `ViewPanel.vue`: `<DendroView v-if="tab && view && collection && view.type == 'dendro' && dimensions.width > 0" :key="rowKind" :collection="collection" :view="view" :width="dimensions.width" :height="dimensions.height - 15" />`
- `ViewSelectionDropdown.vue`: `{ id: 'dendro', icon: 'diagram-3', label: 'main.menu.dendro_view', tooltip: 'main.menu.dendro_tooltip' }`

**DendroView logic:**
1. Fill `view.dendroOptions` when missing (a watch, like GraphView).
2. Vector type: `options.vectorTypeId ?? media.vectorTypes[0]?.id`. None → `no_vector_type`.
3. Watch `[collection.version.value, root.slots.length, vectorTypeId, forceTick]`, debounced 300 ms:
   - `buildRequest(root.slots, s => col.sha1s()[s])`
   - look up the module 3-entry cache by `requestKey`, otherwise `apiGetDendroTree`, then `parseResponse`
   - a token guard drops stale answers
   - status 1 → `no_vectors`, status 2 → `scipy_missing`, an empty request → `empty`
   - while loading, show `computing` (NumText)
4. `prefs` from `view.imageSize` and the options.
5. Selection adapter:
   - `selVersion = computed(() => col.selectionTick(ns))`
   - `prefix = computed(() => (selVersion.value, pickedPrefix(tree, req, col.selectionMask(ns))))`
   - `picked` → `pickedCount`
   - `set` → `col.select`/`deselect(slotsOfNodes(...), ns)`
   - `clear` → `col.clearSelection(ns)` when something is selected
6. `thumbUrl = data.baseImgUrl + 'by_size/' + req.sha1s[tree.leafSrc[leaf]] + '?size=' + px`.
7. Toolbar (selected count from `col.selectedCount(ns)` under `selVersion`) and grid (height minus the toolbar).
8. `recompute` → `forceTick` with force. `flatten`/`top` → the grid ref.

**Checks:** `vue-tsc` passes; no `title=` under `dendroview`.

## Task 16: test suite wiring (after tasks 3, 4, 6, 7, 9, 10)
**Files:**
- `panoptic_front/test/dendro/suite.ts`: imports every spec
- `test/dendro/build.mjs`: a copy of `test/map/build.mjs` with only the suite input
- `test/dendro/README.md`
- the `package.json` "test" script: add `node test/dendro/build.mjs &&` and `test/dendro/.build/suite.mjs`
- the root `.gitignore`: add `panoptic_front/test/dendro/.build/` next to the `test/map/.build/` line

**Check:** `npm test` passes (it bundles tests only and is not the production build).

## Task 17: end-to-end in the real app (after tasks 2, 13, 14, 15)
1. Write `$SCRATCH/e2e/seed.py`:
   - 400 small PNGs in 8 colour families (PIL)
   - `Panoptic("$SCRATCH/e2e/pdb/panoptic.db").start()`, as in `cli._open_panoptic`
   - `create_project('dendro-e2e', "$SCRATCH/e2e/proj")`, then `load_project`, then `import_folder(...).wait()`
   - `upsert_vector_type(VectorType(id=1, source='e2e', params={'model':'synthetic'}))`
   - read the sha1s with `file_reads.file_rows(reader)['hashes']` inside `project._data_reader()`, as in `generate_atlas_task.py`
   - upsert 32-dimension vectors = family centroid + noise
   Run it with `panoptic_back/.venv/bin/python`.
2. Start the backend: `cd panoptic_back && PANOPTIC_DB=$SCRATCH/e2e/pdb PANOPTIC_PORT=8766 PANOPTIC_REMOTE=1 .venv/bin/panoptic` (record the PID).
3. Start the front: `cd panoptic_front && VITE_API_ROUTE=http://localhost:8766 node_modules/.bin/vite --port 5199 --strictPort` (record the PID).
4. Playwright:
   - open the project
   - switch to "Cluster map"
   - wait for `.cell img`
   - a click raises the selection count
   - a wheel-up adds a crumb and clears the selection
   - a filter change reloads the map
   - after a page reload, `dendroOptions` is still there
   - save screenshots
5. A second identical load hits the cache: the `.npz` mtime is unchanged.
6. Kill both PIDs. Report failures without fixing unrelated app code.

## Waves
- A: tasks 1, 3, 4, 5
- B: tasks 2, 6, 7, 8, 11
- C: task 9
- D: task 10
- E: task 12
- F: tasks 13, 14, 16
- G: task 15
- H: task 17
