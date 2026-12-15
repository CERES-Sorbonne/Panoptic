/**
 * R1 — file rows (opti/sql-changes.md §6 step 5).
 *
 * A collection is either over instance rows or over file rows, and each kind has its own row
 * store. File ids and instance ids both start low, so the same number means two different rows:
 * a GroupManager over file rows must read the file store for columns, ids and selection, and
 * leave the instance store untouched.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { GroupManager } from '@/core/GroupManager'
import { PropertyType } from '@/data/models'
import { reset, PROP, i2gProblems, coverageProblems } from '../harness/world'
import { fileRows, setSlots, setColumn, selectedSlots } from '../harness/stubs/columnStore'
import { setProperty } from '../harness/stubs/dataStore'

function fixture() {
    reset()
    // Instance rows: 4 slots, all with value 1.
    setSlots(4)
    setColumn(PROP, [1, 1, 1, 1])
    // File rows: 6 slots with the SAME ids (1000..1005) and other values.
    fileRows.setSlots(6)
    fileRows.setColumn(PROP, [10, 10, 20, 20, 20, 30])
    setProperty(PROP, PropertyType.number)
}

test('R1: a file-row manager groups by the file column, not the instance one', async () => {
    fixture()
    const m = new GroupManager()
    m.rowKind = 'file'
    m.setGroupOption(PROP)
    await m.group(new Int32Array([0, 1, 2, 3, 4, 5]))
    const sizes = m.result.root.children.map(g => g.slots.length).sort()
    assert.deepEqual(sizes, [1, 2, 3], 'buckets 10 / 20 / 30 of the file column')
    assert.deepEqual(i2gProblems(m), [])
    assert.deepEqual(coverageProblems(m), [])
    // orderedIds are file ids, read from the file store
    assert.equal(m.result.orderedIds.length, 6)
})

test('R1: the instance manager over the same ids is unaffected', async () => {
    fixture()
    const m = new GroupManager()
    m.setGroupOption(PROP)
    await m.group(new Int32Array([0, 1, 2, 3]))
    assert.equal(m.rowKind, 'instance')
    assert.equal(m.result.root.children.length, 1, 'one bucket: value 1')
})

test('R1: selection on file rows writes the file store only', async () => {
    fixture()
    const m = new GroupManager()
    m.rowKind = 'file'
    m.setGroupOption(PROP)
    await m.group(new Int32Array([0, 1, 2, 3, 4, 5]))
    m.selectImages([1004])
    assert.deepEqual(fileRows.selectedSlots(), [4])
    assert.deepEqual(selectedSlots(), [], 'instance 1004 (another row) is not selected')
})

test('R1: incremental update on file rows reads the file store', async () => {
    fixture()
    const m = new GroupManager()
    m.rowKind = 'file'
    m.setGroupOption(PROP)
    await m.group(new Int32Array([0, 1, 2, 3, 4, 5]))
    fileRows.setValue(PROP, 0, 30)
    m.updateSelection(new Set([1000]), new Set())
    const sizes = m.result.root.children.map(g => g.slots.length).sort()
    assert.deepEqual(sizes, [1, 2, 3].sort(), '10:1, 20:3, 30:2')
    assert.deepEqual(i2gProblems(m), [])
    assert.deepEqual(coverageProblems(m), [])
})
