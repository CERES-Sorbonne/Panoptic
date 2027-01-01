/** Bundle the headless data-sync suite for node. */
import { build } from 'vite'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const front = path.resolve(here, '../..')
const src = path.join(front, 'src')
const stubs = path.join(here, 'stubs')

const redirects = [
    ['data/api/projectApi', 'projectApi.ts'],
    ['data/api/panopticApi', 'panopticApi.ts'],
    ['data/stores/panopticStore', 'panopticStore.ts'],
    ['data/stores/projectLoadStore', 'projectLoadStore.ts'],
    ['data/stores/tabStore', 'tabStore.ts'],
    ['data/stores/actionStore', 'actionStore.ts'],
    ['data/stores/mediaStore', 'mediaStore.ts'],
    ['data/stores/uiStore', 'uiStore.ts'],
].map(([from, to]) => [path.join(src, from), path.join(stubs, to)])

function stubPlugin() {
    return {
        name: 'sync-test-stubs',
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
    plugins: [stubPlugin()],
    resolve: {
        alias: [
            { find: /^vue-i18n$/, replacement: path.join(stubs, 'vueI18n.ts') },
            { find: /^@\//, replacement: src + '/' },
        ],
    },
    define: {
        'import.meta.env.DEV': 'true',
        'window.__grpDebug': 'false',
    },
    build: {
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
