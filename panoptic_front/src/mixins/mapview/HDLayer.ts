import * as THREE from 'three'
import { HDImageMaterial } from './HDImageMaterial'
import { PointData, ZoomParams } from '@/data/models'

const sharedPlaneGeo = new THREE.PlaneGeometry(1, 1)
const textureLoader = new THREE.TextureLoader()
const HD_Z_OFFSET = 1.5

const SCALE_NORMAL = 1.0
export const DEFAULT_SCALE_HOVER = 2.0
const OPACITY_HIDDEN = 0.0
const OPACITY_VISIBLE = 1.0
const LERP_FACTOR = 0.2
const ANIMATION_THRESHOLD = 0.005

interface AnimationState {
    mesh: THREE.Mesh
    point: PointData
    currentScale: number
    targetScale: number
    currentOpacity: number
    targetOpacity: number
    isHovered: boolean
    isInShowList: boolean
}

function isAnimating(state: AnimationState): boolean {
    return Math.abs(state.targetScale - state.currentScale) > ANIMATION_THRESHOLD
        || Math.abs(state.targetOpacity - state.currentOpacity) > ANIMATION_THRESHOLD
}

export class HDLayer {
    public group: THREE.Group
    private scene: THREE.Scene
    private baseImgUrl: string
    private animationMap: Map<number, AnimationState> = new Map()
    private textureCache: Map<string, THREE.Texture> = new Map()
    private zoomRef: { value: number } = { value: 1.0 }
    private zoomParams: ZoomParams = { h: 1.0, z1: 0.2, z2: 0.8 }
    private currentHoveredId: number | null = null
    // How much the preview grows over the hovered point, driven by the header-bar slider.
    private hoverScale = DEFAULT_SCALE_HOVER

    constructor(scene: THREE.Scene, baseImgUrl: string) {
        this.scene = scene
        this.baseImgUrl = baseImgUrl
        this.group = new THREE.Group()
        this.scene.add(this.group)
    }

    // --- Original Update Functions ---

    public updatePositions() {
        this.animationMap.forEach((state) => {
            const p = state.point
            state.mesh.position.set(p.x, p.y, HD_Z_OFFSET)
            state.mesh.scale.set(state.currentScale, state.currentScale, 1.0)
        })
    }

    public updateTints() {
        this.animationMap.forEach((state) => {
            const mat = state.mesh.material as HDImageMaterial
            if (mat.setTint) mat.setTint(state.point.tint, state.point.tintAlpha)
        })
    }

    public updateBorder() {
        this.animationMap.forEach((state) => {
            const mat = state.mesh.material as HDImageMaterial
            if (mat.setBorder) {
                mat.setBorder(state.point.border, state.point.borderColor)
            }
        })
    }

    // --- Core Logic ---

    public setZoomReference(zoomUniform: { value: number }) {
        this.zoomRef = zoomUniform
    }

    public show(points: PointData[]) {
        points.sort((p1, p2) => p2.order - p1.order)
        const activeIds = new Set(points.map(p => p.id!))

        this.animationMap.forEach((state, id) => {
            state.isInShowList = activeIds.has(id)
        })

        this.cleanupUnusedImages()

        points.forEach(p => {
            if (this.animationMap.has(p.id!)) {
                this.animationMap.get(p.id!)!.point = p
                this.updateImagePosition(p)
            } else {
                this.createImage(p)
            }
        })
        this.setZoomParams(this.zoomParams)
        this.updateTints()
        this.updateBorder()
    }

    /**
     * Per-frame bookkeeping: HDLayer only ever holds hover-preview meshes (hover()/unhover()
     * manage those directly), so the animation loop never has an actual "show list" to pass in.
     * This just flips isInShowList and reaps anything that finished animating out — the render
     * loop doesn't need the sort/Set/full tint+border re-apply that show([]) did every frame.
     */
    public tick() {
        if (this.animationMap.size === 0) return
        this.animationMap.forEach((state) => { state.isInShowList = false })
        this.cleanupUnusedImages()
    }

    private cleanupUnusedImages() {
        this.animationMap.forEach((state, id) => {
            if (!state.isInShowList && !state.isHovered && !isAnimating(state)) {
                this.removeImage(id)
            }
        })
    }

    private getResolutionUrl(contentId: number): string {
        const resolution = this.zoomRef.value > 7 ? 'large' : 'medium'
        return `${this.baseImgUrl}${resolution}/${contentId}`
    }

    private createImage(p: PointData) {
        const url = this.getResolutionUrl(p.contentId)
        if (this.textureCache.has(url)) {
            this.setupMesh(p, this.textureCache.get(url)!)
        } else {
            textureLoader.load(url, (tex) => {
                tex.colorSpace = THREE.SRGBColorSpace
                this.textureCache.set(url, tex)
                if (this.group.parent) this.setupMesh(p, tex)
            })
        }
    }

    private setupMesh(p: PointData, tex: THREE.Texture) {
        if (this.animationMap.has(p.id!)) return

        const mat = new HDImageMaterial({
            map: tex,
            transparent: true,
            side: THREE.DoubleSide
        })

        mat.setZoomReference(this.zoomRef)
        mat.setZoomParams(this.zoomParams)
        mat.setBorder(p.border, p.borderColor)
        mat.setRatio(p.ratio)
        mat.setTint(p.tint, p.tintAlpha)
        // Starts fully transparent — updateAnimations() fades it in toward targetOpacity, same
        // lerp as the scale-up, so the preview eases in instead of popping in at full size.
        mat.opacity = OPACITY_HIDDEN

        const mesh = new THREE.Mesh(sharedPlaneGeo, mat)
        mesh.position.set(p.x, p.y, HD_Z_OFFSET)
        mesh.renderOrder = 2000 + (p.order || 0)
        mesh.scale.set(1.0, 1.0, 1.0)

        this.group.add(mesh)

        const isActuallyHovered = this.currentHoveredId === p.id

        this.animationMap.set(p.id!, {
            mesh,
            point: p,
            currentScale: SCALE_NORMAL,
            targetScale: isActuallyHovered ? this.hoverScale : SCALE_NORMAL,
            currentOpacity: OPACITY_HIDDEN,
            targetOpacity: isActuallyHovered ? OPACITY_VISIBLE : OPACITY_HIDDEN,
            isHovered: isActuallyHovered,
            isInShowList: true
        })

        if (isActuallyHovered) {
            mesh.renderOrder = Number.MAX_SAFE_INTEGER
        }
    }

    private updateImagePosition(p: PointData) {
        const state = this.animationMap.get(p.id!)
        if (state) state.mesh.position.set(p.x, p.y, HD_Z_OFFSET)
    }

    /**
     * Triggers hover for one point and unhovers any others.
     */
    public hover(point: PointData) {
        this.currentHoveredId = point.id
        
        this.animationMap.forEach((state, id) => {
            if (id === point.id) {
                state.isHovered = true
                state.targetScale = this.hoverScale
                state.targetOpacity = OPACITY_VISIBLE
                state.mesh.renderOrder = Number.MAX_SAFE_INTEGER
            } else if (state.isHovered) {
                // If another point was hovered, reset it
                state.isHovered = false
                state.targetScale = SCALE_NORMAL
                state.targetOpacity = OPACITY_HIDDEN
                state.mesh.renderOrder = 2000 + (state.point.order || 0)
            }
        })

        if (!this.animationMap.has(point.id!)) {
            this.createImage(point)
        }
    }

    /**
     * Resets any currently hovered points to normal scale/order.
     */
    public unhover() {
        this.currentHoveredId = null
        this.animationMap.forEach((state) => {
            if (state.isHovered) {
                state.isHovered = false
                state.targetScale = SCALE_NORMAL
                state.targetOpacity = OPACITY_HIDDEN
                state.mesh.renderOrder = 2000 + (state.point.order || 0)
            }
        })
    }

    public updateAnimations() {
        let needsCleanup = false
        this.animationMap.forEach(state => {
            const scaleDiff = state.targetScale - state.currentScale
            if (Math.abs(scaleDiff) > ANIMATION_THRESHOLD) {
                state.currentScale += scaleDiff * LERP_FACTOR
                state.mesh.scale.set(state.currentScale, state.currentScale, 1.0)
            }

            const opacityDiff = state.targetOpacity - state.currentOpacity
            if (Math.abs(opacityDiff) > ANIMATION_THRESHOLD) {
                state.currentOpacity += opacityDiff * LERP_FACTOR
                ;(state.mesh.material as HDImageMaterial).opacity = state.currentOpacity
            }

            if (!isAnimating(state) && !state.isInShowList && !state.isHovered) {
                needsCleanup = true
            }
        })

        if (needsCleanup) {
            this.cleanupUnusedImages()
        }
    }

    private removeImage(id: number) {
        const state = this.animationMap.get(id)
        if (state) {
            this.group.remove(state.mesh)
            if (Array.isArray(state.mesh.material)) {
                state.mesh.material.forEach(m => m.dispose())
            } else {
                state.mesh.material.dispose()
            }
            this.animationMap.delete(id)
        }
    }

    /**
     * Retargets any live hover too, so dragging the slider resizes the preview under the cursor
     * instead of only taking effect on the next hover.
     */
    public setHoverScale(scale: number) {
        this.hoverScale = scale
        this.animationMap.forEach(state => {
            if (state.isHovered) state.targetScale = scale
        })
    }

    public setZoomParams(params: ZoomParams) {
        this.zoomParams = params
        this.animationMap.forEach(state => {
            const mat = state.mesh.material as HDImageMaterial
            if (mat.setZoomParams) mat.setZoomParams(params)
        })
    }

    public dispose() {
        const ids = Array.from(this.animationMap.keys())
        ids.forEach(id => this.removeImage(id))
        this.group.clear()
        this.textureCache.forEach(t => t.dispose())
        this.textureCache.clear()
        this.scene.remove(this.group)
    }
}