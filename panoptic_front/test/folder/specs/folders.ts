import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { createPinia, setActivePinia } from 'pinia'
import { createRenderer, h, nextTick } from 'vue'
import { mock } from '../stubs/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { buildFolderNodes } from '@/data/lib/tree'
import SourceRow from '@/components/folder_tree/SourceRow.vue'

declare const __SRC_DIR__: string

type F = { id: number, sourceId: number, parent: number | null, name: string, path: string, children: any[] }
const src = (id: number, name: string) => ({ id, dtype: 'local', name, rootUrl: '/' + name })
const fld = (id: number, sourceId: number, parent: number | null, name: string): F =>
    ({ id, sourceId, parent, name, path: '/' + name, children: [] })
const tick = (ms = 0) => new Promise(r => setTimeout(r, ms))

function state() {
    return {
        sequence: 10,
        fileSources: [src(1, 'animals'), src(4, 'archive')],
        folders: [
            fld(1, 1, null, 'animals'),
            fld(2, 1, 1, 'cat'),
            fld(98, 4, null, 'archive'),
            fld(99, 4, 98, 'img_align_celeba'),
            fld(100, 4, 99, 'img_align_celeba'),
        ],
        propertyGroups: [],
        properties: [],
        tags: [],
    }
}

function freshStore() {
    setActivePinia(createPinia())
    return useDataStore()
}

const deletionDelta = {
    reset: false,
    sequence: 20,
    fileSources: [src(1, 'animals')],
    folders: [fld(1, 1, null, 'animals'), fld(2, 1, 1, 'cat')],
    rows: {},
    deleted: { file: [100, 101] },
    values: [],
}

test('deleting a source replaces the folder tree and hides every folder of that source', async () => {
    mock.state = state()
    mock.deltas = []
    mock.folderCount = () => new Promise(() => {})   // keep counts out of this test
    const store = freshStore()
    await store.init()
    await store.sync()   // let init's own sync finish
    assert.equal(store.rootNodes.length, 2)
    const revisionBefore = store.foldersRevision

    mock.deltas.push(deletionDelta)
    await store.sync()

    assert.deepEqual(Object.keys(store.fileSources).map(Number), [1])
    assert.deepEqual(Object.keys(store.folders).map(Number).sort((a, b) => a - b), [1, 2])
    assert.equal(store.rootNodes.length, 1)
    assert.equal(store.rootNodes[0].id, 1)
    assert.deepEqual(store.rootNodes[0].children.map(f => f.name), ['animals'])
    // No folder of the deleted source is promoted to a loose root.
    assert.ok(!store.rootNodes.some(n => n.name.includes('archive') || n.name.includes('celeba')))
    // The revision changed once, so the virtualized list is rebuilt, not left with recycled views.
    assert.equal(store.foldersRevision, revisionBefore + 1)
})

test('a folder whose parent is missing is not reachable from a root', () => {
    const nodes = buildFolderNodes([
        { id: 1, parent: null, name: 'root', sourceId: 1, path: '/root', children: [] },
        { id: 2, parent: 99, name: 'orphan', sourceId: 1, path: '', children: [] },
    ] as any)
    assert.deepEqual(Object.keys(nodes).map(Number), [1])
})

test('a folder count answer started before the deletion is discarded', async () => {
    mock.state = state()
    mock.deltas = []
    let resolveOld!: (counts: Record<string, number>) => void
    const old = new Promise<Record<string, number>>(r => { resolveOld = r })
    let calls = 0
    mock.folderCount = () => {
        calls++
        if (calls === 1) return old
        return Promise.resolve({ 1: 7, 2: 3 })
    }
    const store = freshStore()
    await store.init()
    assert.equal(calls, 1)   // init asked for counts; the answer is still in flight

    mock.deltas.push(deletionDelta)
    await store.sync()
    assert.deepEqual(Object.keys(store.folders).map(Number).sort((a, b) => a - b), [1, 2])

    // The old answer includes the deleted source's folders.
    resolveOld({ 1: 10, 2: 4, 98: 99, 99: 99 })
    await tick(20)
    assert.deepEqual(store.folderCounts, {})   // discarded, not applied

    await tick(1700)   // coalesced count refresh after the minimum gap
    assert.deepEqual(store.folderCounts, { 1: 7, 2: 3 })
})

test('SourceRow follows folderCounts when it changes without remounting', async () => {
    mock.state = {
        sequence: 10,
        fileSources: [src(1, 'animals')],
        folders: [fld(1, 1, null, 'animals')],
        propertyGroups: [],
        properties: [],
        tags: [],
    }
    mock.deltas = []
    mock.folderCount = () => new Promise(() => {})
    const store = freshStore()
    await store.init()
    await store.sync()
    store.folderCounts = { 1: 0 }

    const nodes: Record<string, any> = {}
    const renderer = createRenderer({
        patchProp(el: any, key: string, _prev: any, next: any) { el.props[key] = next },
        insert(el: any, parent: any) { if (!parent) return; (parent.children ??= []).push(el); el.parent = parent },
        remove(el: any) {
            const p = el.parent
            if (!p?.children) return
            const i = p.children.indexOf(el)
            if (i >= 0) p.children.splice(i, 1)
        },
        createElement(type: string) { return { type, props: {}, children: [] } },
        createText(text: string) { return { type: '#text', text } },
        createComment(text: string) { return { type: '#comment', text } },
        setText(node: any, text: string) { node.text = text },
        setElementText(node: any, text: string) { node.children = [{ type: '#text', text }] },
        parentNode(node: any) { return node.parent ?? null },
        nextSibling(node: any) {
            const p = node.parent
            if (!p?.children) return null
            return p.children[p.children.indexOf(node) + 1] ?? null
        },
        querySelector() { return null },
        setScopeId() {},
        cloneNode(node: any) { return { ...node, props: { ...node.props }, children: [...(node.children ?? [])] } },
        insertStaticContent() { return [{ type: '#static', children: [] }, null] },
    })
    const container = { type: 'root', props: {}, children: [] as any[], parent: null as any }
    const text = () => {
        const walk = (n: any): string => {
            if (!n) return ''
            if (n.type === '#text') return n.text
            if (n.type === '#comment') return ''
            return (n.children ?? []).map(walk).join(' ') + (n.text ?? '')
        }
        return walk(container)
    }

    const app = renderer.createApp({
        render: () => h(SourceRow, {
            source: mock.state.fileSources[0],
            root: mock.state.folders[0],
            job: null,
            status: null,
            selected: false,
            partial: false,
            expanded: true,
        }),
    })
    app.config.globalProperties.$t = (key: string) => key
    app.mount(container)
    assert.match(text(), /\b0\b/)

    store.folderCounts = { 1: 42 }
    await nextTick()
    assert.match(text(), /\b42\b/)
    assert.doesNotMatch(text(), /\b0\b/)

    app.unmount()
    void nodes
})

test('FolderPanel remounts its virtualized list when the folder structure changes', () => {
    const panel = readFileSync(path.join(__SRC_DIR__, 'components/layoutpanels/FolderPanel.vue'), 'utf8')
    assert.match(panel, /<RecycleScroller[^>]*:key="data\.foldersRevision"/)
})

