/**
 * R3 — the subcontent source.
 *
 * - Subcontent rows have the user content properties only, with their own values (not the file's).
 * - boxOf(slot) is the part of the image it shows.
 * - Their parent index points at the content rows; the selection moves subcontent ↔ content, and
 *   instance ↔ subcontent through the contents.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { GroupManager } from '@/core/GroupManager'
import { SortManager } from '@/core/SortManager'
import { PropertyMode, PropertyType } from '@/data/models'
import { isSkippedFilter, propertyApplies, selectionPath } from '@/data/lib/rowIndex'
import { reset, PROP } from '../harness/world'
import { columnStub, convertSelection, contentRows, rowSource, selectedSlots, setCover, setSlots, subcontentRows } from '../harness/stubs/columnStore'
import { dataStub, setProperty } from '../harness/stubs/dataStore'

const INST = 2
const SYS = 3

// 3 files (ids 1000..1002). 4 subcontents: two on content 1000, one on 1001, one on 1002.
// 3 instances, covers 1000, 1001, 1001.
function fixture() {
    reset()
    contentRows.setSlots(3)
    contentRows.setColumn(PROP, [5, 7, 9])
    subcontentRows.setSlots(4)
    subcontentRows.setCover([1000, 1000, 1001, 1002])
    subcontentRows.setBoxes([[0, 0, 0.5, 0.5], [0.5, 0.5, 1, 1], [0.1, 0.2, 0.3, 0.4], [0, 0, 1, 1]])
    // own values: not the file's 5, 7, 9
    subcontentRows.setColumn(PROP, [1, 2, 1, null])
    subcontentRows.setColumn(INST, [undefined, undefined, undefined, undefined])
    setSlots(3)
    setCover([1000, 1001, 1001], [PROP])
    setProperty(PROP, PropertyType.number, 'fileProp', PropertyMode.content)
    setProperty(INST, PropertyType.number, 'instProp', PropertyMode.instance)
    setProperty(SYS, PropertyType.string, 'width', PropertyMode.content)
    ;(dataStub.properties[SYS] as any).systemKey = 'width'
}

test('R3: subcontent rows take the user content properties only', () => {
    fixture()
    const src = rowSource('subcontent')
    assert.equal(src.applies(dataStub.properties[PROP]), true)
    assert.equal(src.applies(dataStub.properties[INST]), false, 'no instance property')
    assert.equal(src.applies(dataStub.properties[SYS]), false, 'no system property')
    assert.equal(rowSource('content').applies(dataStub.properties[SYS]), true, 'contents keep it')
    assert.equal(propertyApplies('subcontent', { mode: PropertyMode.instance }), false)
    assert.equal(isSkippedFilter('subcontent', { propertyId: INST }, dataStub.properties), true)
    assert.equal(isSkippedFilter('subcontent', { propertyId: PROP }, dataStub.properties), false)
})

test('R3: a subcontent has a box; the parent index points at content slots', () => {
    fixture()
    const src = rowSource('subcontent')
    assert.deepEqual(src.rows.boxOf(2), { x0: 0.1, y0: 0.2, x1: 0.3, y1: 0.4 })
    assert.equal(rowSource('content').rows.boxOf(0), null, 'contents have no box')
    assert.deepEqual([...src.parent.index()], [0, 0, 1, 2])
    assert.equal(src.parent.source.kind, 'content')
})

test('R3: subcontent rows group and sort on their own values', async () => {
    fixture()
    const g = new GroupManager()
    g.rowKind = 'subcontent'
    g.setGroupOption(PROP)
    await g.group(new Int32Array([0, 1, 2, 3]))
    const sizes = g.result.root.children.map(c => c.slots.length).sort()
    assert.deepEqual(sizes, [1, 1, 2], 'values 1 (two), 2, empty: not the contents 5, 7, 9')

    const s = new SortManager()
    s.rowKind = 'subcontent'
    s.setSort(INST)
    s.setSort(PROP, { direction: 'desc' as any } as any)
    const sorted = await s.sort(new Int32Array([0, 1, 2, 3]))
    assert.equal(sorted.slots[0], 1, 'value 2 first, the instance sort skipped')
})

test('R3: selection subcontent ↔ content, and instance ↔ subcontent through the contents', () => {
    fixture()
    assert.deepEqual(selectionPath('instance', 'subcontent'), [{ from: 'instance', to: 'content' }, { from: 'content', to: 'subcontent' }])
    assert.deepEqual(selectionPath('subcontent', 'content'), [{ from: 'subcontent', to: 'content' }])
    assert.deepEqual(selectionPath('content', 'content'), [])

    subcontentRows.columnStub.select([0, 1, 3])
    assert.equal(convertSelection('subcontent', 'content'), 2)
    assert.deepEqual(contentRows.selectedSlots(), [0, 2], 'contents 1000 and 1002, once each')
    assert.deepEqual(subcontentRows.selectedSlots(), [])

    contentRows.columnStub.clearSelection()
    contentRows.columnStub.select([0])
    assert.equal(convertSelection('content', 'subcontent'), 2)
    assert.deepEqual(subcontentRows.selectedSlots(), [0, 1], 'both subcontents of content 1000')

    // instance 1 (cover 1001) → subcontent 2
    subcontentRows.columnStub.clearSelection()
    columnStub.select([1])
    assert.equal(convertSelection('instance', 'subcontent'), 1)
    assert.deepEqual(subcontentRows.selectedSlots(), [2])
    assert.deepEqual(selectedSlots(), [], 'instance selection cleared')
    assert.deepEqual(contentRows.selectedSlots(), [], 'no file selection left behind')

    // subcontent 2 → content 1001 → both its instances
    assert.equal(convertSelection('subcontent', 'instance'), 2)
    assert.deepEqual(selectedSlots(), [1, 2])
    assert.deepEqual(subcontentRows.selectedSlots(), [])
})
