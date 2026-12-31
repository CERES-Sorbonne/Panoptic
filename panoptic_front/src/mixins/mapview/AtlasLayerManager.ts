import * as THREE from 'three'
import { AtlasLayer } from './AtlasLayer'
import { ImageAtlas, PointData, ZoomParams } from '@/data/models'
import { apiGetSmallImages } from '@/data/api/projectApi'

// Side of a sheet and of its cells, in px. The cells hold the 64 px stored images.
const SHEET_SIZE = 2048
export const CELL_SIZE = 64
const SHEET_COLS = SHEET_SIZE / CELL_SIZE
const SHEET_CELLS = SHEET_COLS * SHEET_COLS
// Sheets read and decoded at the same time.
const SHEET_CONCURRENCY = 4
// Cell of an image that has no stored small image, so its point still shows.
const EMPTY_CELL = '#cccccc'

/** Gives a cell to each content. `contentIds`: without duplicates. */
function makeAtlas(contentIds: number[]): ImageAtlas {
    const mapping: ImageAtlas['mapping'] = {}
    contentIds.forEach((id, i) => { mapping[id] = [Math.floor(i / SHEET_CELLS), i % SHEET_CELLS] })
    return {
        atlasNb: Math.ceil(contentIds.length / SHEET_CELLS),
        width: SHEET_SIZE, height: SHEET_SIZE, cellWidth: CELL_SIZE, cellHeight: CELL_SIZE,
        mapping,
    }
}

/** Draws the small images of one sheet's contents, in cell order. */
async function drawSheet(contentIds: number[], signal: AbortSignal): Promise<THREE.Texture> {
    const { ids, images } = await apiGetSmallImages(64, contentIds, signal)
    const bitmaps = await Promise.all(images.map(bytes => createImageBitmap(new Blob([bytes as BlobPart])).catch(() => null)))
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = SHEET_SIZE
    const ctx = canvas.getContext('2d')!
    const cellOf = new Map(contentIds.map((id, i) => [id, i]))
    const at = (cell: number) => [(cell % SHEET_COLS) * CELL_SIZE, Math.floor(cell / SHEET_COLS) * CELL_SIZE] as const

    ctx.fillStyle = EMPTY_CELL
    contentIds.forEach((_, cell) => ctx.fillRect(...at(cell), CELL_SIZE, CELL_SIZE))
    bitmaps.forEach((bitmap, i) => {
        if (!bitmap) return
        ctx.drawImage(bitmap, ...at(cellOf.get(ids[i])!), CELL_SIZE, CELL_SIZE)
        bitmap.close()
    })

    const texture = new THREE.CanvasTexture(canvas)
    texture.colorSpace = THREE.SRGBColorSpace
    texture.generateMipmaps = true
    texture.minFilter = THREE.LinearMipmapLinearFilter
    // The canvas keeps the sheet's pixels (16 MB) in memory: free them once they are on the GPU.
    texture.onUpdate = () => { canvas.width = canvas.height = 0 }
    return texture
}

export interface SheetProgress {
    loaded: number
    failed: number
    total: number
}

/** The layers drawing a map's images, from sheets of small images made in the browser. */
export class AtlasLayerManager {
    private scene: THREE.Scene
    private layers: AtlasLayer[] = []
    private _isVisible: boolean = true
    private _zoomParams: ZoomParams
    // Current display mode, read when each sheet's layer is built rather than captured once at
    // loadLayers() entry: sheets load over many awaits, so a point/image toggle mid-load must
    // reach the layers that don't exist yet, not just the ones already built.
    private _showAsPoint = false
    private _fill = false
    private _pointSize = 1
    
    // The contents that have a cell (sorted), the cells, and the sheets drawn or being drawn. Kept
    // while the contents are the same: a filter, a regrouping or another map of the same images
    // draws nothing again.
    private contentIds: number[] = []
    private atlas: ImageAtlas = makeAtlas([])
    private sheets = new Map<number, Promise<THREE.Texture>>()
    private sheetLoads = new AbortController()
    // Guards against a second loadLayers() call starting before a first one's per-sheet texture
    // loads finish: disposeLayers() only clears whatever is in `this.layers` at the moment it
    // runs, it can't stop an older, already-in-flight call from later pushing its own (stale)
    // layers into the same array once its await resolves. Without this, both calls' layers end
    // up coexisting — the stale one built from whatever `points` looked like when it was
    // invoked (e.g. still ungrouped/default-coloured on a fresh reload), sitting at the same
    // positions as the correct, current layers.
    private loadToken = 0

    // Sheet-load progress of the current loadLayers() call, reported once when it starts and after
    // every sheet. A superseded call stops reporting, so the numbers always describe the newest load.
    public onProgress: ((progress: SheetProgress) => void) | null = null

    constructor(scene: THREE.Scene) {
        this.scene = scene
    }

    /**
     * Draws `points`. `contentIds`: every content of the map, drawn now or not, so a point keeps
     * its cell whatever the filters.
     */
    public async loadLayers(contentIds: number[], points: PointData[], zoomUniform: { value: number }, showAsPoint: boolean) {
        const token = ++this.loadToken
        this._showAsPoint = showAsPoint
        this.disposeLayers()
        this.setContents(contentIds)
        const atlas = this.atlas

        const sheetPoints: PointData[][] = Array.from({ length: atlas.atlasNb }, () => [])
        for (const p of points) sheetPoints[atlas.mapping[p.contentId][0]].push(p)

        // Order for instanced rendering, set up front: sheets finish loading in any order.
        const maxPerSheet = sheetPoints.reduce((max, list) => Math.max(max, list.length), 0)
        const sheets: number[] = []
        sheetPoints.forEach((list, s) => {
            if (!list.length) return
            sheets.push(s)
            list.forEach((p, i) => p.order = (s * maxPerSheet) + i)
        })

        const progress: SheetProgress = { loaded: 0, failed: 0, total: sheets.length }
        const report = () => { if (token === this.loadToken) this.onProgress?.({ ...progress }) }
        report()

        let next = 0
        const loadNext = async () => {
            while (next < sheets.length) {
                // A newer loadLayers() call started (and already disposed our layers) while we
                // were still working — abandon rather than push stale layers into its result.
                if (token !== this.loadToken) return
                const s = sheets[next++]
                try {
                    const texture = await this.sheetTexture(s)
                    // Re-check right after the await too: this is the actual window where a newer
                    // call is most likely to have started and finished its own disposeLayers().
                    if (token !== this.loadToken) return
                    this.addLayer(atlas, texture, sheetPoints[s], s, zoomUniform)
                    progress.loaded++
                } catch (error) {
                    if (token !== this.loadToken) return
                    console.error(`map: could not load the images of sheet ${s}`, error)
                    progress.failed++
                }
                report()
            }
        }
        await Promise.all(Array.from({ length: Math.min(SHEET_CONCURRENCY, sheets.length) }, loadNext))
    }

    private setContents(contentIds: number[]) {
        const sorted = [...new Set(contentIds)].sort((a, b) => a - b)
        if (sorted.length === this.contentIds.length && sorted.every((id, i) => id === this.contentIds[i])) return
        this.dropSheets()
        this.contentIds = sorted
        this.atlas = makeAtlas(sorted)
    }

    private sheetTexture(sheet: number): Promise<THREE.Texture> {
        let texture = this.sheets.get(sheet)
        if (!texture) {
            const { signal } = this.sheetLoads
            const contents = this.contentIds.slice(sheet * SHEET_CELLS, (sheet + 1) * SHEET_CELLS)
            texture = drawSheet(contents, signal).then(t => {
                if (signal.aborted) {
                    t.dispose()
                    throw new Error('sheet dropped')
                }
                return t
            })
            this.sheets.set(sheet, texture)
            // A failed sheet is read again by the next load.
            const { sheets } = this
            texture.catch(() => { if (sheets.get(sheet) === texture) sheets.delete(sheet) })
        }
        return texture
    }

    private dropSheets() {
        this.sheetLoads.abort()
        this.sheetLoads = new AbortController()
        this.sheets.forEach(sheet => sheet.then(t => t.dispose(), () => {}))
        this.sheets = new Map()
    }

    private addLayer(atlas: ImageAtlas, texture: THREE.Texture, points: PointData[], sheetIndex: number, zoomUniform: { value: number }) {
        const layer = new AtlasLayer(atlas, texture, points, sheetIndex)
        layer.setZoomReference(zoomUniform)

        // Set initial visibility state
        layer.mesh.visible = this._isVisible
        layer.setZoomParams(this._zoomParams)
        layer.setShowAsPoint(this._showAsPoint)
        layer.setFill(this._fill)
        layer.setPointSize(this._pointSize)
        this.layers.push(layer)

        this.scene.add(layer.mesh)
    }

    public show() {
        this._isVisible = true
        this.layers.forEach(l => l.mesh.visible = true)
    }

    public hide() {
        this._isVisible = false
        this.layers.forEach(l => l.mesh.visible = false)
    }

    /**
     * Disposes only the layers (meshes, geometries, materials) but keeps the sheets
     */
    private disposeLayers() {
        this.layers.forEach(l => {
            this.scene.remove(l.mesh)
            l.dispose()
        })
        this.layers = []
    }

    /**
     * Full cleanup including textures - call this when the component unmounts
     */
    public dispose() {
        // stops any running loadLayers() call
        this.loadToken++
        this.disposeLayers()
        this.dropSheets()
    }

    public setZoomParams(params: ZoomParams) {
        this._zoomParams = params
        this.layers.forEach(l => l.setZoomParams(params))
    }

    public updateTints() {
        this.layers.forEach(l => l.updateTints())
    }

    public updateDesaturation() {
        this.layers.forEach(l => l.updateDesaturation())
    }

    public updateOpacity() {
        this.layers.forEach(l => l.updateOpacity())
    }

    public updatePositions() {
        this.layers.forEach(l => l.updatePositions())
    }

    public updateBorder() {
        this.layers.forEach(l => l.updateBorder())
    }

    public setShowAsPoint(show: boolean) {
        this._showAsPoint = show
        this.layers.forEach(l => l.setShowAsPoint(show))
    }

    public setPointSize(size: number) {
        this._pointSize = size
        this.layers.forEach(l => l.setPointSize(size))
    }

    public setFill(fill: boolean) {
        this._fill = fill
        this.layers.forEach(l => l.setFill(fill))
    }
}
