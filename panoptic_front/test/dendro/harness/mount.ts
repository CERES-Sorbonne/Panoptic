// Mounts DendroGrid on a synthetic tree, without a backend or stores (for a scratch Vite page).
import '@fontsource-variable/jetbrains-mono'
import 'bootstrap/dist/css/bootstrap.min.css'
import 'bootstrap-icons/font/bootstrap-icons.css'
import '@/assets/main.css'
import '@/assets/theme.css'
import { createApp, h, reactive } from 'vue'
import i18n from '@/locales/i18n'
import DendroGrid from '@/components/dendroview/DendroGrid.vue'
import { NavPrefs } from '@/components/dendroview/dendroNav'
import { synthTree, size, start } from '@/components/dendroview/dendroTree'
import { nodeColor } from '@/components/dendroview/dendroMap'

export function mountDendroHarness(el: HTMLElement, n = 3000, options: { prefs?: Partial<NavPrefs> } = {}) {
    const tree = synthTree(n)
    // one flag per order position
    const chosen = new Uint8Array(n)
    const state = reactive({
        selectionVersion: 0,
        prefs: { cellSize: 150, gap: 8, fill: 'screen', groups: 80, split: 'largest', ...options.prefs } as NavPrefs,
        width: window.innerWidth,
        height: window.innerHeight,
        // concept score of a node (see dendroConcept.ts); null: tree layout
        score: null as ((v: number) => number) | null,
    })
    const picked = (v: number) => {
        let k = 0
        for (let i = start(tree, v), e = i + size(tree, v); i < e; i++) k += chosen[i]
        return k
    }
    const selection = {
        picked,
        clear() { if (chosen.some(x => x)) { chosen.fill(0); state.selectionVersion++ } },
        set(nodes: number[], on: boolean) {
            for (const v of nodes) chosen.fill(on ? 1 : 0, start(tree, v), start(tree, v) + size(tree, v))
            state.selectionVersion++
        },
    }
    const thumbUrl = (leaf: number, px: number) => {
        const [r, g, b] = nodeColor(tree, leaf)
        const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${px}" height="${px}" viewBox="0 0 100 100">`
            + `<rect width="100" height="100" fill="rgb(${r},${g},${b})"/>`
            + `<text x="50" y="58" font-size="22" text-anchor="middle" fill="#fff" font-family="monospace">${leaf}</text></svg>`
        return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    }
    window.addEventListener('resize', () => { state.width = window.innerWidth; state.height = window.innerHeight })
    const app = createApp({
        render: () => h(DendroGrid, {
            tree, prefs: state.prefs, cover: true, showCount: true, minimap: 180, boxes: Number(new URLSearchParams(location.search).get('boxes') ?? 0), thumbUrl, selection,
            selectionVersion: state.selectionVersion, width: state.width, height: state.height, score: state.score,
        }),
    }).use(i18n)
    i18n.global.locale.value = 'en'
    app.mount(el)
    return { app, state, tree }
}
