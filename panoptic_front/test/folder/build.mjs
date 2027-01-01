/** Bundle the folder data-flow suite for node. */
import { build } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const here = path.dirname(fileURLToPath(import.meta.url))
const front = path.resolve(here, '../..')
const src = path.join(front, 'src')
const stubs = path.join(here, 'stubs')

const redirects = [
    ['data/stores/columnStore', 'columnStore.ts'],
    ['data/stores/instanceStore', 'instanceStore.ts'],
    ['data/stores/tabStore', 'tabStore.ts'],
    ['data/stores/panopticStore', 'panopticStore.ts'],
    ['data/stores/projectLoadStore', 'projectLoadStore.ts'],
    ['data/stores/projectStore', 'projectStore.ts'],
    ['data/api/projectApi', 'projectApi.ts'],
    ['data/api/panopticApi', 'panopticApi.ts'],
    ['components/dropdowns/FileSourceOptionDropdown.vue', 'FileSourceOptionDropdown.vue'],
    ['components/utils/NumText.vue', 'NumText.vue'],
    ['components/tooltips/withToolTip.vue', 'withToolTip.vue'],
].map(([from, to]) => [path.join(src, from), path.join(stubs, to)])

function stubPlugin() {
    return {
        name: 'folder-test-stubs',
        enforce: 'pre',
        resolveId(source, importer) {
            if (!importer) return null
            let target = source
            if (target.startsWith('@/')) target = path.join(src, target.slice(2))
            else if (target.startsWith('.')) target = path.resolve(path.dirname(importer), target)
            else if (!path.isAbsolute(target)) return null
            const clean = (p) => p.replace(/\.(ts|vue)$/, '')
            for (const [from, to] of redirects) {
                if (clean(target) === clean(from)) return to
            }
            return null
        },
    }
}

await build({
    root: front,
    configFile: false,
    mode: 'development',
    logLevel: 'warn',
    plugins: [stubPlugin(), vue()],
    resolve: {
        alias: [{ find: /^@\//, replacement: src + '/' }],
    },
    define: {
        'import.meta.env.DEV': 'true',
        'import.meta.env.VITE_API_ROUTE': JSON.stringify(''),
        // debugGroup reads window.__grpDebug; node has no window.
        'window.__grpDebug': 'false',
        __SRC_DIR__: JSON.stringify(src),
    },
    build: {
        // Client Vue compilation (the components run under a custom node renderer), bundled for node.
        lib: {
            entry: path.join(here, 'suite.ts'),
            formats: ['es'],
            fileName: () => 'suite.mjs',
        },
        outDir: path.join(here, '.build'),
        emptyOutDir: true,
        copyPublicDir: false,
        target: 'node22',
        minify: false,
        sourcemap: false,
        rollupOptions: {
            external: [/^node:/],
        },
    },
})
