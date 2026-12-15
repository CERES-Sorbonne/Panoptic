/**
 * R2 — row sources (opti/sql-changes.md §7 step 1).
 *
 * - Instance rows read a file property through the cover index (instance slot → file slot) in
 *   the file rows: a view, so a write to the file shows on every instance of it at once.
 * - File rows skip saved filters, sorts and groups on an instance property.
 * - Switching level carries the selection through the cover index.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { GroupManager } from '@/core/GroupManager'
import { SortManager } from '@/core/SortManager'
import { PropertyMode, PropertyType } from '@/data/models'
import { buildCoverIndex, isSkippedFilter, selectionDown, selectionUp } from '@/data/lib/rowIndex'
import { reset, PROP } from '../harness/world'
import { columnStub, convertSelection, fileRows, rowSource, selectedSlots, setColumn, setCover, setSlots } from '../harness/stubs/columnStore'
import { dataStub, setProperty } from '../harness/stubs/dataStore'

const INST = 2

// 5 instances; covers: files 1000, 1000, 1002, 1001, 9999 (no file row). 3 files.
function fixture() {
    reset()
    setSlots(5)
    fileRows.setSlots(3)
    setCover([1000, 1000, 1002, 1001, 9999], [PROP])
    fileRows.setColumn(PROP, [5, 7, 9])
    setProperty(PROP, PropertyType.number, 'fileProp', PropertyMode.sha1)
    setColumn(INST, [1, 2, 3, 4, 5])
    fileRows.setColumn(INST, [undefined, undefined, undefined])
    setProperty(INST, PropertyType.number, 'instProp', PropertyMode.id)
}

test('R2: cover index maps instance slots to file slots, -1 without a file row', () => {
    const fileSlotOfHash = new Map([['h3', 0], ['h7', 1]])
    const index = buildCoverIndex(['h7', 'h3', 'h7', 'h42', null], 5, (h: string) => fileSlotOfHash.get(h))
    assert.deepEqual([...index], [1, 0, 1, -1, -1])
})

test('R2: instance rows read a file property through the cover, no copy', async () => {
    fixture()
    assert.equal(columnStub.readSlot(PROP, 1), 5)
    assert.equal(columnStub.readSlot(PROP, 2), 9)
    assert.equal(columnStub.readSlot(PROP, 4), null, 'no cover row reads empty')
    const m = new GroupManager()
    m.setGroupOption(PROP)
    await m.group(new Int32Array([0, 1, 2, 3, 4]))
    const sizes = m.result.root.children.map(g => g.slots.length).sort()
    assert.deepEqual(sizes, [1, 1, 1, 2], '5 (two instances of file 1000), 7, 9, empty')
    // One write on the file row: both of its instances read it.
    fileRows.setValue(PROP, 0, 9)
    assert.equal(columnStub.readSlot(PROP, 0), 9)
    assert.equal(columnStub.readSlot(PROP, 1), 9)
    await m.group(new Int32Array([0, 1, 2, 3, 4]))
    assert.deepEqual(m.result.root.children.map(g => g.slots.length).sort(), [1, 1, 3])
})

test('R2: the sort fast path reads a view through its cover index', async () => {
    fixture()
    const s = new SortManager()
    s.setSort(PROP)
    const sorted = await s.sort(new Int32Array([0, 1, 2, 3, 4]))
    // ascending, empty first (NEGATIVE_INFINITY): slot 4, then 5,5 (slots 0,1), 7 (3), 9 (2)
    assert.deepEqual([...sorted.slots], [4, 0, 1, 3, 2])
})

test('R2: file rows skip saved filters, sorts and groups on an instance property', async () => {
    fixture()
    assert.equal(rowSource('file').applies(dataStub.properties[INST]), false)
    assert.equal(rowSource('file').applies(dataStub.properties[PROP]), true)
    assert.equal(rowSource('instance').applies(dataStub.properties[INST]), true)

    const g = new GroupManager()
    g.rowKind = 'file'
    g.setGroupOption(INST)
    await g.group(new Int32Array([0, 1, 2]))
    assert.equal(g.result.root.children.length, 0, 'not grouped (an all-empty group would be one child)')
    assert.deepEqual(g.groupState.groupBy, [INST], 'the saved group stays in the state')

    const s = new SortManager()
    s.rowKind = 'file'
    s.setSort(INST)
    s.setSort(PROP, { direction: 'desc' as any } as any)
    const sorted = await s.sort(new Int32Array([0, 1, 2]))
    assert.deepEqual([...sorted.slots], [2, 1, 0], 'sorted by the file property only')

    const leaf = { propertyId: INST }, fileLeaf = { propertyId: PROP }
    assert.equal(isSkippedFilter('file', leaf, dataStub.properties), true)
    assert.equal(isSkippedFilter('instance', leaf, dataStub.properties), false)
    assert.equal(isSkippedFilter('file', { isGroup: true, filters: [leaf, leaf] }, dataStub.properties), true)
    assert.equal(isSkippedFilter('file', { isGroup: true, filters: [leaf, fileLeaf] }, dataStub.properties), false)
})

test('R2: selection moves up to cover files and down to instances', () => {
    fixture()
    assert.deepEqual(selectionUp(new Uint8Array([1, 1, 0, 1, 1]), 5, new Int32Array([0, 0, 2, 1, -1])).sort(), [0, 1])
    assert.deepEqual(selectionDown(new Uint8Array([1, 0, 1]), 3, new Int32Array([10, 11, 12]),
        id => id === 10 ? [0, 1] : id === 12 ? [2] : []), [0, 1, 2])

    columnStub.select([1, 2])
    assert.equal(convertSelection('instance', 'file'), 2)
    assert.deepEqual(fileRows.selectedSlots(), [0, 2], 'files 1000 and 1002')
    assert.deepEqual(selectedSlots(), [], 'instance selection cleared')

    assert.equal(convertSelection('file', 'instance'), 3)
    assert.deepEqual(selectedSlots(), [0, 1, 2], 'both instances of file 1000, and file 1002')
    assert.deepEqual(fileRows.selectedSlots(), [])
})
