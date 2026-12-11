import * as THREE from 'three'
import { SheetTextureCache } from './AtlasLayerManager'

/**
 * A WebGL renderer and the atlas sheets already uploaded to it. Switching tabs remounts every
 * map view: handing this to the next view spares it decoding and uploading each sheet again.
 */
export interface GLContext {
    renderer: THREE.WebGLRenderer
    sheets: SheetTextureCache
    project: string
}

// Split view shows at most two maps at once.
const MAX_IDLE = 2
const idle: GLContext[] = []

export function acquireGLContext(project: string): GLContext {
    disposeIdleGLContexts(ctx => ctx.project !== project)
    const ctx = idle.pop()
    if (ctx) {
        ctx.renderer.domElement.style.cursor = ''
        return ctx
    }
    return {
        renderer: new THREE.WebGLRenderer({
            antialias: true,
            alpha: false,
            powerPreference: 'high-performance',
        }),
        sheets: new SheetTextureCache(),
        project,
    }
}

export function releaseGLContext(ctx: GLContext) {
    ctx.renderer.domElement.remove()
    idle.push(ctx)
    if (idle.length > MAX_IDLE) disposeContext(idle.shift()!)
}

export function disposeIdleGLContexts(filter: (ctx: GLContext) => boolean = () => true) {
    for (let i = idle.length - 1; i >= 0; i--) {
        if (!filter(idle[i])) continue
        disposeContext(idle[i])
        idle.splice(i, 1)
    }
}

function disposeContext(ctx: GLContext) {
    ctx.sheets.dispose()
    ctx.renderer.dispose()
}
