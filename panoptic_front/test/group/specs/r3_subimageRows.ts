/**
 * R3 — the subimage source.
 *
 * - Subimage rows have the user file properties only, with their own values (not the file's).
 * - media(slot) is the file's hash plus the rectangle.
 * - Their parent index points at the file rows; the selection moves subimage ↔ file, and
 *   instance ↔ subimage through the files.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { GroupManager } from '@/core/GroupManager'
import { SortManager } from '@/core/SortManager'
import { PropertyMode, PropertyType } from '@/data/models'
import { isSkippedFilter, propertyApplies, selectionPath } from '@/data/lib/rowIndex'
import { reset, PROP } from '../harness/world'
import { columnStub, contentIdOf, convertSelection, fileRows, rowSource, selectedSlots, setCover, setSlots, subimageRows } from '../harness/stubs/columnStore'
import { dataStub, setProperty } from '../harness/stubs/dataStore'

const INST = 2
const SYS = 3

// 3 files (ids 1000..1002). 4 subimages: two on file 1000, one on 1001, one on 1002.
// 3 instances, covers 1000, 1001, 1001.
function fixture() {
    reset()
    fileRows.setSlots(3)
    fileRows.setColumn(PROP, [5, 7, 9])
    subimageRows.setSlots(4)
    subimageRows.setCover([1000, 1000, 1001, 1002])
    subimageRows.setCrops([[0, 0, 0.5, 0.5], [0.5, 0.5, 1, 1], [0.1, 0.2, 0.3, 0.4], [0, 0, 1, 1]])
    // own values: not the file's 5, 7, 9
    subimageRows.setColumn(PROP, [1, 2, 1, null])
    subimageRows.setColumn(INST, [undefined, undefined, undefined, undefined])
    setSlots(3)
    setCover([1000, 1001, 1001], [PROP])
    setProperty(PROP, PropertyType.number, 'fileProp', PropertyMode.sha1)
    setProperty(INST, PropertyType.number, 'instProp', PropertyMode.id)
    setProperty(SYS, PropertyType.string, 'sha1', PropertyMode.sha1)
    ;(dataStub.properties[SYS] as any).systemKey = 'sha1'
}

test('R3: subimage rows take the user file properties only', () => {
    fixture()
    const src = rowSource('subimage')
    assert.equal(src.applies(dataStub.properties[PROP]), true)
    assert.equal(src.applies(dataStub.properties[INST]), false, 'no instance property')
    assert.equal(src.applies(dataStub.properties[SYS]), false, 'no system property')
    assert.equal(rowSource('file').applies(dataStub.properties[SYS]), true, 'files keep sha1')
    assert.equal(propertyApplies('subimage', PropertyMode.file), false)
    assert.equal(isSkippedFilter('subimage', { propertyId: INST }, dataStub.properties), true)
    assert.equal(isSkippedFilter('subimage', { propertyId: PROP }, dataStub.properties), false)
})

test('R3: media is the file content and the rectangle; the parent index points at file slots', () => {
    fixture()
    const src = rowSource('subimage')
    assert.deepEqual(src.media(2), { contentId: contentIdOf('h2'), crop: { x0: 0.1, y0: 0.2, x1: 0.3, y1: 0.4 } })
    assert.equal(rowSource('file').media(0).crop, undefined, 'files have no crop')
    assert.deepEqual([...src.parent.index()], [0, 0, 1, 2])
    assert.equal(src.parent.source.kind, 'file')
})

test('R3: subimage rows group and sort on their own values', async () => {
    fixture()
    const g = new GroupManager()
    g.rowKind = 'subimage'
    g.setGroupOption(PROP)
    await g.group(new Int32Array([0, 1, 2, 3]))
    const sizes = g.result.root.children.map(c => c.slots.length).sort()
    assert.deepEqual(sizes, [1, 1, 2], 'values 1 (two), 2, empty: not the files 5, 7, 9')

    const s = new SortManager()
    s.rowKind = 'subimage'
    s.setSort(INST)
    s.setSort(PROP, { direction: 'desc' as any } as any)
    const sorted = await s.sort(new Int32Array([0, 1, 2, 3]))
    assert.equal(sorted.slots[0], 1, 'value 2 first, the instance sort skipped')
})

test('R3: selection subimage ↔ file, and instance ↔ subimage through the files', () => {
    fixture()
    assert.deepEqual(selectionPath('instance', 'subimage'), [{ from: 'instance', to: 'file' }, { from: 'file', to: 'subimage' }])
    assert.deepEqual(selectionPath('subimage', 'file'), [{ from: 'subimage', to: 'file' }])
    assert.deepEqual(selectionPath('file', 'file'), [])

    subimageRows.columnStub.select([0, 1, 3])
    assert.equal(convertSelection('subimage', 'file'), 2)
    assert.deepEqual(fileRows.selectedSlots(), [0, 2], 'files 1000 and 1002, once each')
    assert.deepEqual(subimageRows.selectedSlots(), [])

    fileRows.columnStub.clearSelection()
    fileRows.columnStub.select([0])
    assert.equal(convertSelection('file', 'subimage'), 2)
    assert.deepEqual(subimageRows.selectedSlots(), [0, 1], 'both subimages of file 1000')

    // instance 1 (cover 1001) → subimage 2
    subimageRows.columnStub.clearSelection()
    columnStub.select([1])
    assert.equal(convertSelection('instance', 'subimage'), 1)
    assert.deepEqual(subimageRows.selectedSlots(), [2])
    assert.deepEqual(selectedSlots(), [], 'instance selection cleared')
    assert.deepEqual(fileRows.selectedSlots(), [], 'no file selection left behind')

    // subimage 2 → file 1001 → both its instances
    assert.equal(convertSelection('subimage', 'instance'), 2)
    assert.deepEqual(selectedSlots(), [1, 2])
    assert.deepEqual(subimageRows.selectedSlots(), [])
})
