import * as THREE from 'three'
import { ImageAtlas, PointData, ZoomParams } from '@/data/models'
import { InstancedImageMaterial, PointPass } from './InstancedImageMaterial'

// Total z spread used to break ties between overlapping points *within one priority tier*
// (MapView.vue's DIM_Z / BASE_Z / SELECTED_Z — dimmed, normal, selected points render in that
// front-to-back order regardless of array index). Must stay well under the 0.5 gap between
// tiers, which in turn stays well under HDLayer's HD_Z_OFFSET (1.5), so ties never spill into
// the next tier and a fully-stacked atlas layer can never render in front of the HD/hover-dot
// preview.
const STACK_Z_RANGE = 0.1
// Point mode's rim pass runs after every sheet's core pass, so rims blend over finished cores.
const RIM_RENDER_ORDER = 1

export class AtlasLayer {
    public mesh: THREE.InstancedMesh
    private geometry: THREE.PlaneGeometry
    public material: InstancedImageMaterial
    // Point mode only: the dots' antialiased rims, drawn after the cores without writing depth.
    // A child of `mesh`, so it follows its visibility and scene membership.
    private rimMesh: THREE.InstancedMesh
    private rimMaterial: InstancedImageMaterial

    // Store references to points and atlas for subsequent updates
    private points: PointData[]
    private atlas: ImageAtlas
    // Square thumbnails showing a centred crop of the image, instead of the whole image letterboxed.
    private fill = false
    // Parsed hex colours. Points share a handful of colours, and THREE.Color.set re-parsing the
    // string for each of 500k points made every recolour slow.
    private colorCache = new Map<string, THREE.Color>()

    constructor(atlas: ImageAtlas, texture: THREE.Texture, points: PointData[], currentSheetIdx: number) {
        this.points = points
        this.atlas = atlas

        const gridCols = atlas.width / atlas.cellWidth
        const gridRows = atlas.height / atlas.cellHeight
        const count = points.length

        this.geometry = new THREE.PlaneGeometry(1, 1)
        this.material = new InstancedImageMaterial({
            map: texture,
            transparent: true,
            // CRITICAL: Tells GPU to discard transparent pixels so they don't block depth.
            // Cut at half coverage, not 0.1: an antialiased edge pixel that passes the test both
            // blends with the white background AND writes depth, so the dot/photo behind it can
            // never fill in — that showed up as a pale ring tracing every overlapping point.
            alphaTest: 0.5,
            // CRITICAL: Allows Z-buffer to handle sorting automatically
            depthTest: true,
            depthWrite: true
        }, gridCols, gridRows)
        this.mesh = new THREE.InstancedMesh(this.geometry, this.material, count)

        this.rimMaterial = new InstancedImageMaterial({
            map: texture,
            transparent: true,
            depthTest: true,
            depthWrite: false
        }, gridCols, gridRows, PointPass.Rim)
        this.rimMesh = new THREE.InstancedMesh(this.geometry, this.rimMaterial, count)
        // Same instances: share the matrices so updatePositions moves both.
        this.rimMesh.instanceMatrix = this.mesh.instanceMatrix
        this.rimMesh.renderOrder = RIM_RENDER_ORDER
        this.rimMesh.frustumCulled = false
        this.rimMesh.matrixAutoUpdate = false
        this.rimMesh.visible = false
        this.mesh.add(this.rimMesh)

        // Initialize attributes with empty arrays
        this.geometry.setAttribute('vOffset', new THREE.InstancedBufferAttribute(new Float32Array(count * 2), 2))
        this.geometry.setAttribute('vUvTransform', new THREE.InstancedBufferAttribute(new Float32Array(count * 4), 4))
        this.geometry.setAttribute('vTint', new THREE.InstancedBufferAttribute(new Float32Array(count * 4), 4))
        this.geometry.setAttribute('vBorderCol', new THREE.InstancedBufferAttribute(new Float32Array(count * 3), 3))
        this.geometry.setAttribute('vBorderWidth', new THREE.InstancedBufferAttribute(new Float32Array(count), 1))
        this.geometry.setAttribute('vRatioAttr', new THREE.InstancedBufferAttribute(new Float32Array(count), 1))
        this.geometry.setAttribute('vDesaturate', new THREE.InstancedBufferAttribute(new Float32Array(count), 1))
        this.geometry.setAttribute('vOpacity', new THREE.InstancedBufferAttribute(new Float32Array(count), 1))

        // Initial population of all attributes
        this.updateUVsAndOffsets()
        this.updatePositions()
        this.updateRatios()
        this.updateTints()
        this.updateBorder()
        this.updateDesaturation()
        this.updateOpacity()

        this.mesh.frustumCulled = false
        this.mesh.matrixAutoUpdate = false
        this.mesh.updateMatrixWorld(true)
    }

    /**
     * Updates Matrices based on point x, y and ratio.
     *
     * All points share the same nominal z, so overlapping quads (points close together on the
     * map) had no depth ordering — whichever instance happened to rasterize last won the tie,
     * painting its border across the photo behind it. A tiny per-index z step (bounded so the
     * whole layer stays well under HDLayer's HD_Z_OFFSET) gives overlaps a stable resolution via
     * the depth buffer: later-index points sit fractionally closer to the camera and win.
     */
    public updatePositions() {
        const zStep = STACK_Z_RANGE / Math.max(1, this.points.length)
        // Instance matrices are pure translations (InstancedMesh starts them as identity), so
        // only the translation column is written.
        const array = this.mesh.instanceMatrix.array as Float32Array
        const points = this.points
        for (let i = 0; i < points.length; i++) {
            const p = points[i]
            const o = i * 16
            array[o + 12] = p.x
            array[o + 13] = p.y
            array[o + 14] = p.z + i * zStep
        }
        this.mesh.instanceMatrix.needsUpdate = true
    }

    private color(hex: string): THREE.Color {
        let c = this.colorCache.get(hex)
        if (!c) {
            c = new THREE.Color().set(hex)
            this.colorCache.set(hex, c)
        }
        return c
    }

    public updateRatios() {
        const attr = this.geometry.getAttribute('vRatioAttr') as THREE.InstancedBufferAttribute
        const array = attr.array as Float32Array

        this.points.forEach((p, i) => {
            array[i] = this.fill ? 1.0 : p.ratio // Pass the raw ratio (e.g., 1.5 for landscape)
        })
        attr.needsUpdate = true
    }

    /**
     * Updates the vDesaturate attribute — per-pixel greyscale mix amount, kept separate from
     * vTint so a dimmed-group point and a selection-tinted point can compose (grey photo, blue
     * overlay) instead of one flat-colour mix fighting the other.
     */
    public updateDesaturation() {
        const attr = this.geometry.getAttribute('vDesaturate') as THREE.InstancedBufferAttribute
        const array = attr.array as Float32Array

        this.points.forEach((p, i) => {
            array[i] = p.desaturate ?? 0.0
        })
        attr.needsUpdate = true
    }

    public updateOpacity() {
        const attr = this.geometry.getAttribute('vOpacity') as THREE.InstancedBufferAttribute
        const array = attr.array as Float32Array

        const points = this.points
        for (let i = 0; i < points.length; i++) array[i] = points[i].opacity ?? 1.0
        attr.needsUpdate = true
    }

    /**
     * Updates the vTint attribute. Assumes points have a color property or defaults to white.
     */
    public updateTints() {
        const attr = this.geometry.getAttribute('vTint') as THREE.InstancedBufferAttribute
        const array = attr.array as Float32Array

        const points = this.points
        for (let i = 0; i < points.length; i++) {
            const p = points[i]
            // If PointData has a specific color, use it, otherwise white
            const c = this.color(p.tint || '#FFFFFF')
            array[i * 4] = c.r
            array[i * 4 + 1] = c.g
            array[i * 4 + 2] = c.b
            array[i * 4 + 3] = p.tintAlpha ?? 0.0 // Default alpha to 0 (no tint effect)
        }
        attr.needsUpdate = true
    }

    /**
     * Updates the vBorderCol + vBorderWidth attributes together — they always change together
     * (MapRenderer.updateBorder), so this avoids a second full pass over the points array.
     */
    public updateBorder() {
        const colAttr = this.geometry.getAttribute('vBorderCol') as THREE.InstancedBufferAttribute
        const widthAttr = this.geometry.getAttribute('vBorderWidth') as THREE.InstancedBufferAttribute
        const colArray = colAttr.array as Float32Array
        const widthArray = widthAttr.array as Float32Array

        const points = this.points
        for (let i = 0; i < points.length; i++) {
            const p = points[i]
            const c = this.color(p.borderColor || '#000000')
            colArray[i * 3] = c.r
            colArray[i * 3 + 1] = c.g
            colArray[i * 3 + 2] = c.b
            widthArray[i] = p.border ?? 0.0
        }
        colAttr.needsUpdate = true
        widthAttr.needsUpdate = true
    }

    /**
     * Internal helper to handle UV math and Atlas mapping
     */
    private updateUVsAndOffsets() {
        const gridCols = this.atlas.width / this.atlas.cellWidth
        const gridRows = this.atlas.height / this.atlas.cellHeight
        const cellRatio = this.atlas.cellWidth / this.atlas.cellHeight

        const bleedMargin = 0.5
        const uvMarginX = (bleedMargin / this.atlas.width) * gridCols
        const uvMarginY = (bleedMargin / this.atlas.height) * gridRows

        const offAttr = this.geometry.getAttribute('vOffset') as THREE.InstancedBufferAttribute
        const uvAttr = this.geometry.getAttribute('vUvTransform') as THREE.InstancedBufferAttribute

        const offArray = offAttr.array as Float32Array
        const uvArray = uvAttr.array as Float32Array

        this.points.forEach((p, i) => {
            const mapping = this.atlas.mapping[p.contentId]
            if (mapping) {
                const cellIndex = mapping[1]
                offArray[i * 2] = (cellIndex % gridCols) / gridCols
                offArray[i * 2 + 1] = (gridRows - 1 - Math.floor(cellIndex / gridCols)) / gridRows
            }

            const imgRatio = p.ratio
            let scaleX = 1.0, scaleY = 1.0
            if (imgRatio > cellRatio) scaleY = cellRatio / imgRatio
            else scaleX = imgRatio / cellRatio
            if (this.fill) {
                // Largest centred square of the image, in cell uv units.
                const side = Math.min(scaleX * cellRatio, scaleY)
                scaleX = side / cellRatio
                scaleY = side
            }

            uvArray[i * 4] = scaleX - (uvMarginX * 2.0)
            uvArray[i * 4 + 1] = scaleY - (uvMarginY * 2.0)
            uvArray[i * 4 + 2] = (1.0 - scaleX) * 0.5 + uvMarginX
            uvArray[i * 4 + 3] = (1.0 - scaleY) * 0.5 + uvMarginY
        })

        offAttr.needsUpdate = true
        uvAttr.needsUpdate = true
    }

    public setZoomReference(zoomUniform: { value: number }) {
        this.material.setZoomReference(zoomUniform)
        this.rimMaterial.setZoomReference(zoomUniform)
    }

    public setZoomParams(params: ZoomParams) {
        this.material.setZoomParams(params)
        this.rimMaterial.setZoomParams(params)
    }

    public setShowAsPoint(show: boolean) {
        this.material.setShowAsPoint(show)
        this.rimMaterial.setShowAsPoint(show)
        this.rimMesh.visible = show
    }

    public setPointSize(size: number) {
        this.material.setPointSize(size)
        this.rimMaterial.setPointSize(size)
    }

    public setFill(fill: boolean) {
        if (fill === this.fill) return
        this.fill = fill
        this.material.setFill(fill)
        this.rimMaterial.setFill(fill)
        this.updateUVsAndOffsets()
        this.updateRatios()
    }

    public dispose() {
        this.geometry.dispose()
        this.material.dispose()
        this.rimMaterial.dispose()
        this.rimMesh.dispose()
        this.mesh.dispose()
    }
    
}