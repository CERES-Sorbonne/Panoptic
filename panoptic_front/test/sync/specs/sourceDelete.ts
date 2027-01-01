import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createPinia, setActivePinia } from 'pinia'
import { reactive } from 'vue'
import { mock, resetMock } from '../stubs/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { rowStore, useColumnStore } from '@/data/stores/columnStore'
import { CollectionManager, createCollectionState } from '@/core/CollectionManager'
import { FilterManager, createFilterState } from '@/core/FilterManager'

function freshStores() {
    setActivePinia(createPinia())
    return { data: useDataStore(), column: useColumnStore() }
}

function setupProject() {
    resetMock()
    mock.state = {
        sequence: 10,
        fileSources: [{ id: 1, dtype: 'local', name: 'animals', rootUrl: '/animals' }],
        folders: [{ id: 1, sourceId: 1, parent: null, name: 'animals', path: '/animals' }],
        propertyGroups: [],
        properties: [],
        tags: [],
    }
    mock.rows = {
        content: { ids: [1, 2, 3, 4], hashes: ['a', 'b', 'c', 'd'] },
        file: {
            ids: [1, 2, 3, 4], folderIds: [1, 1, 1, 1], contentIds: [1, 2, 3, 4],
            names: ['1.png', '2.png', '3.png', '4.png'], createdAt: [null, null, null, null],
        },
        instance: { ids: [], offsets: [0], contentIds: [] },
        subcontent: { ids: [], parentIds: [], boxes: [], polygons: [], infos: [] },
    }
    mock.deltas = []
}

test('source deletion delta removes deleted contents from the collection without reload', async () => {
    setupProject()
    const { data } = freshStores()
    await data.init()
    await data.sync()

    const manager = new CollectionManager(reactive(createCollectionState()))
    await manager.update()
    assert.deepEqual([...manager.result.root.slots].sort(), [0, 1, 2, 3])
    assert.equal(rowStore('content').slotCount(), 4)

    mock.deltas.push({
        reset: false,
        sequence: 20,
        fileSources: [],
        folders: [],
        rows: {},
        deleted: { content: [1, 2, 3, 4], file: [1, 2, 3, 4] },
        values: [],
    })
    await data.sync()
    await manager.settle()

    assert.deepEqual([...manager.result.root.slots], [], 'deleted contents must leave the collection')
})

test('FilterManager updateSelection treats deleted rows as removed', async () => {
    setupProject()
    const { data, column } = freshStores()
    await data.init()
    await data.sync()
    const contents = rowStore('content')
    const ids = contents.instanceIds()
    const filter = new FilterManager({
        get properties() { return data.properties },
        get tags() { return data.tags },
        get folders() { return data.folders },
    }, createFilterState())
    filter.rowKind = 'content'
    const slots = new Int32Array([0, 1, 2, 3])
    await filter.filter(slots)
    assert.deepEqual([...filter.result.slots], [0, 1, 2, 3])

    const removedId = ids[1]
    contents.removeRows([removedId])
    const update = await filter.updateSelection(new Set([removedId]))
    assert.deepEqual([...filter.result.slots], [0, 2, 3])
    assert.equal(update.removed.has(removedId), true)
    assert.equal(update.updated.has(removedId), false)
})

test('overlapping sync calls apply every delta in order', async () => {
    setupProject()
    const { data } = freshStores()
    await data.init()
    await data.sync()
    const manager = new CollectionManager(reactive(createCollectionState()))
    await manager.update()
    assert.deepEqual([...manager.result.root.slots].sort(), [0, 1, 2, 3])

    mock.deltas.push(
        { reset: false, sequence: 15, rows: {}, deleted: { content: [1], file: [1] }, values: [] },
        { reset: false, sequence: 20, rows: {}, deleted: { content: [2], file: [2] }, values: [] },
    )
    const first = data.sync()
    const second = data.sync()
    await Promise.all([first, second])
    await manager.settle()
    assert.equal(data.lastSequence, 20)
    const ids = rowStore('content').instanceIds()
    assert.deepEqual([...manager.result.root.slots].map(s => ids[s]).sort(), [3, 4])
})

test('a large deletion asks for a real reload; a small one keeps the mask', async () => {
    const previous = (globalThis as any).location
    let reloaded = 0
    ;(globalThis as any).location = { reload: () => { reloaded++ } }
    try {
        setupProject()
        const { data } = freshStores()
        await data.init()
        await data.sync()
        mock.deltas.push({
            reset: false, sequence: 15, rows: {},
            deleted: { content: [1, 2], file: [1, 2] }, values: [],
        })
        await data.sync()
        assert.equal(data.reloadIfSparse(0.4, 2), true, 'half the rows dead: reload')
        assert.equal(data.reloadIfSparse(0.4, 2), false, 'a reload already on its way is not asked twice')
        assert.equal(reloaded, 1)
    } finally {
        if (previous === undefined) delete (globalThis as any).location
        else (globalThis as any).location = previous
    }

    let smallReloaded = 0
    ;(globalThis as any).location = { reload: () => { smallReloaded++ } }
    try {
        setupProject()
        const { data } = freshStores()
        await data.init()
        await data.sync()
        mock.deltas.push({
            reset: false, sequence: 15, rows: {},
            deleted: { content: [1], file: [1] }, values: [],
        })
        await data.sync()
        assert.equal(data.reloadIfSparse(0.4, 2), false, 'one removed row stays on the mask')
        assert.equal(smallReloaded, 0)
    } finally {
        delete (globalThis as any).location
    }
})
