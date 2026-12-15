/**
 * R4 — actions and clustering on the level's rows (opti/sql-changes.md §7 step 4).
 *
 * - levelContext sends instance, file or subimage ids; contextIds reads them back.
 * - A clustering result by sha1 maps back to rows of the context's level: on file rows to the
 *   file of that hash, on subimage rows to every subimage of that file.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { contextIds, convertClusterGroupResult, levelContext } from '@/core/group/convertGroupResult'
import { reset } from '../harness/world'
import { fileRows, subimageRows } from '../harness/stubs/columnStore'

test('R4.1 levelContext sends the ids of the level', () => {
    const i = levelContext('instance', [1, 2], { groupName: 'g' })
    assert.deepEqual([i.instanceIds, i.fileIds, i.subimageIds, i.groupName], [[1, 2], undefined, undefined, 'g'])
    const f = levelContext('file', [3])
    assert.deepEqual([f.instanceIds, f.fileIds, f.subimageIds, f.rowKind], [[], [3], undefined, 'file'])
    const s = levelContext('subimage', [4, 5])
    assert.deepEqual([s.instanceIds, s.fileIds, s.subimageIds, s.rowKind], [[], undefined, [4, 5], 'subimage'])
    assert.deepEqual([contextIds(i), contextIds(f), contextIds(s), contextIds({ instanceIds: [9] })], [[1, 2], [3], [4, 5], [9]])
})

test('R4.2 sha1 clusters map back to the rows of the level', () => {
    reset()
    fileRows.setSha1s(['a', 'b', 'c'])                 // file ids 1000..1002
    subimageRows.setSha1s(['a', 'a', 'b', 'c'])        // subimages 1000..1003, two on file 'a'
    const files = convertClusterGroupResult([{ sha1s: ['a', 'c'] }, { sha1s: ['b'] }],
        levelContext('file', [1000, 1001, 1002]))
    assert.deepEqual(files.map(g => Array.from(g.slots)), [[0, 2], [1]])
    const subs = convertClusterGroupResult([{ sha1s: ['a'] }, { sha1s: ['b', 'c'] }],
        levelContext('subimage', [1000, 1001, 1002, 1003]))
    assert.deepEqual(subs.map(g => Array.from(g.slots)), [[0, 1], [2, 3]])
})
