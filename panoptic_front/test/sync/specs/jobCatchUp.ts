import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createPinia, setActivePinia } from 'pinia'
import { mock, resetMock } from '../stubs/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { useProjectStore } from '@/data/stores/projectStore'

function freshStores() {
    setActivePinia(createPinia())
    return { data: useDataStore(), project: useProjectStore() }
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

const job = (id: string, status: string, action: string) => ({ id, status, action } as any)
const flush = () => new Promise(r => setTimeout(r, 20))

test('a deletion still running does not reload when another job ends or it progresses', async () => {
    setupProject()
    const { data, project } = freshStores()
    await data.init()
    await data.sync()
    let reloads = 0
    data.reloadIfSparse = () => { reloads++; return false }
    const deleting = job('DeleteSourceTask#1', 'queued', 'source.delete')
    const counting = job('count.folders#1', 'running', 'count.folders')

    project.importJobs([deleting])
    project.importJobs([{ ...deleting, status: 'running' }])
    project.importJobs([{ ...deleting, status: 'running', done: 4, total: 8 }])
    project.importJobs([{ ...deleting, status: 'running' }, counting])
    project.importJobs([{ ...deleting, status: 'running' }])   // the count ended mid-deletion
    await flush()
    assert.equal(reloads, 0, 'a running deletion must not reload the page')

    project.importJobs([{ ...deleting, status: 'done' }])
    await flush()
    assert.equal(reloads, 1, 'the settled deletion asks for the sparse reload')
})

test('jobs that end together coalesce their data catch-up and reload', async () => {
    setupProject()
    const { data, project } = freshStores()
    await data.init()
    await data.sync()
    let syncs = 0, reloads = 0
    const sync = data.sync.bind(data)
    data.sync = () => { syncs++; return sync() }
    data.reloadIfSparse = () => { reloads++; return true }
    const deleting = job('DeleteSourceTask#1', 'running', 'source.delete')
    const counting = job('count.rows#1', 'running', 'count.rows')

    project.importJobs([deleting, counting])
    await flush()
    assert.equal(syncs, 0)

    project.importJobs([{ ...deleting, status: 'done' }, { ...counting, status: 'done' }])
    await flush()
    assert.equal(syncs, 1, 'one catch-up for the jobs that ended together')
    assert.equal(reloads, 1)
})
