import * as THREE from 'three'

// Above the atlas tiers, under the snake (1.3) and the HD hover preview (1.5).
const Z = 1.25
// Corner marks, as shares of the image size: arm length and thickness. Corners rather than a
// frame, so a suggestion never reads as the border of a painted image.
const ARM = 0.28
const THICKNESS = 0.07

// Points are read every frame, so the marks follow the layout when it moves the images.
interface Position { x: number, y: number }

export interface Suggestion {
    point: Position
    // the tagged image it was suggested from, if any
    anchor?: Position
    // 0..1, how strong the suggestion is among those shown
    strength: number
}

// Tag brush suggestions: a pulsing ring around each image suggested for the painted tag, and a line
// from it to the tagged image it resembles most.
export class SuggestionLayer {
    private scene: THREE.Scene
    private group = new THREE.Group()
    private ringGeometry: THREE.ShapeGeometry
    private ringMaterial = new THREE.MeshBasicMaterial({ transparent: true, depthWrite: false })
    private rings: THREE.InstancedMesh | null = null
    private lineMaterial = new THREE.LineBasicMaterial({ transparent: true, opacity: 0.6, depthWrite: false })
    private lines: THREE.LineSegments
    private items: Suggestion[] = []
    private linePositions = new Float32Array(0)
    private matrix = new THREE.Matrix4()

    constructor(scene: THREE.Scene) {
        this.scene = scene
        const corners: THREE.Shape[] = []
        for (const sx of [-1, 1]) {
            for (const sy of [-1, 1]) {
                // an L in the (sx, sy) corner, drawn as one polygon
                const p = (x: number, y: number) => new THREE.Vector2(sx * x, sy * y)
                const pts = [p(0.5, 0.5), p(0.5 - ARM, 0.5), p(0.5 - ARM, 0.5 - THICKNESS),
                             p(0.5 - THICKNESS, 0.5 - THICKNESS), p(0.5 - THICKNESS, 0.5 - ARM), p(0.5, 0.5 - ARM)]
                corners.push(new THREE.Shape(sx * sy > 0 ? pts : pts.reverse()))
            }
        }
        this.ringGeometry = new THREE.ShapeGeometry(corners)
        this.lines = new THREE.LineSegments(new THREE.BufferGeometry(), this.lineMaterial)
        this.lines.frustumCulled = false
        this.lines.renderOrder = Number.MAX_SAFE_INTEGER - 3
        this.group.add(this.lines)
        this.group.visible = false
        this.scene.add(this.group)
    }

    public set(items: Suggestion[], color: string) {
        this.items = items
        this.group.visible = items.length > 0
        if (!items.length) return

        const base = new THREE.Color(color)
        const white = new THREE.Color('#ffffff')
        this.lineMaterial.color.copy(base)

        if (!this.rings || this.rings.instanceMatrix.count < items.length) {
            if (this.rings) {
                this.group.remove(this.rings)
                this.rings.dispose()
            }
            let capacity = 64
            while (capacity < items.length) capacity *= 2
            this.rings = new THREE.InstancedMesh(this.ringGeometry, this.ringMaterial, capacity)
            this.rings.frustumCulled = false
            this.rings.renderOrder = Number.MAX_SAFE_INTEGER - 2
            this.group.add(this.rings)
        }
        const c = new THREE.Color()
        items.forEach((s, i) => this.rings!.setColorAt(i, c.copy(white).lerp(base, 0.4 + 0.6 * s.strength)))
        this.rings.count = items.length
        if (this.rings.instanceColor) this.rings.instanceColor.needsUpdate = true

        this.linePositions = new Float32Array(items.filter(s => s.anchor).length * 6)
        this.lines.geometry.dispose()
        this.lines.geometry = new THREE.BufferGeometry()
        this.lines.geometry.setAttribute('position', new THREE.BufferAttribute(this.linePositions, 3))
    }

    public clear() {
        this.set([], '#000000')
    }

    // `imageSize`: the world size images are drawn at right now (it changes with the zoom).
    public tick(time: number, imageSize: number) {
        if (!this.group.visible || !this.rings) return
        this.ringMaterial.opacity = 0.65 + 0.3 * (0.5 + 0.5 * Math.sin(time / 250))
        const size = imageSize * 1.2
        const lines = this.linePositions
        let l = 0
        this.items.forEach((s, i) => {
            this.matrix.makeScale(size, size, 1)
            this.matrix.setPosition(s.point.x, s.point.y, Z)
            this.rings!.setMatrixAt(i, this.matrix)
            if (!s.anchor) return
            lines[l++] = s.anchor.x; lines[l++] = s.anchor.y; lines[l++] = Z
            lines[l++] = s.point.x; lines[l++] = s.point.y; lines[l++] = Z
        })
        this.rings.instanceMatrix.needsUpdate = true
        this.lines.geometry.attributes.position.needsUpdate = true
    }

    public dispose() {
        this.scene.remove(this.group)
        this.rings?.dispose()
        this.ringGeometry.dispose()
        this.ringMaterial.dispose()
        this.lines.geometry.dispose()
        this.lineMaterial.dispose()
    }
}
