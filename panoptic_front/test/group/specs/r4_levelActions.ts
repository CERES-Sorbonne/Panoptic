/**
 * R4 — actions and clustering on the level's rows.
 *
 * - levelContext sends instance, file or subcontent ids; contextIds reads them back.
 * - A clustering result by content maps back to rows of the context's level: on content rows to the
 *   file of that id, on subcontent rows to every subcontent of that file.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { contextIds, convertClusterGroupResult, levelContext } from '@/core/group/convertGroupResult'
import { reset } from '../harness/world'
import { contentIdOf, contentRows, subcontentRows } from '../harness/stubs/columnStore'

test('R4.1 levelContext sends the ids of the level', () => {
    const i = levelContext('instance', [1, 2], { groupName: 'g' })
    assert.deepEqual([i.instanceIds, i.contentIds, i.subcontentIds, i.groupName], [[1, 2], undefined, undefined, 'g'])
    const f = levelContext('content', [3])
    assert.deepEqual([f.instanceIds, f.contentIds, f.subcontentIds, f.rowKind], [[], [3], undefined, 'content'])
    const s = levelContext('subcontent', [4, 5])
    assert.deepEqual([s.instanceIds, s.contentIds, s.subcontentIds, s.rowKind], [[], undefined, [4, 5], 'subcontent'])
    assert.deepEqual([contextIds(i), contextIds(f), contextIds(s), contextIds({ instanceIds: [9] })], [[1, 2], [3], [4, 5], [9]])
})

test('R4.2 clusters by content map back to the rows of the level', () => {
    reset()
    contentRows.setHashes(['a', 'b', 'c'])                 // content ids 1000..1002
    subcontentRows.setHashes(['a', 'a', 'b', 'c'])        // subcontents 1000..1003, two on file 'a'
    const files = convertClusterGroupResult([{ contentIds: [contentIdOf('a'), contentIdOf('c')] }, { contentIds: [contentIdOf('b')] }],
        levelContext('content', [1000, 1001, 1002]))
    assert.deepEqual(files.map(g => Array.from(g.slots)), [[0, 2], [1]])
    const subs = convertClusterGroupResult([{ contentIds: [contentIdOf('a')] }, { contentIds: [contentIdOf('b'), contentIdOf('c')] }],
        levelContext('subcontent', [1000, 1001, 1002, 1003]))
    assert.deepEqual(subs.map(g => Array.from(g.slots)), [[0, 1], [2, 3]])
})
