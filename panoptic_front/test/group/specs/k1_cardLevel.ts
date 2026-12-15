/**
 * K1 — a group level drawn as cards.
 *
 * The last level of groupBy can be drawn as cards (its option has `cards`): its groups are not
 * built as Group objects, they pile the slots of each leaf above it. Sort Size orders the piles
 * by size. The old sha1 mode is a sha1 level drawn as cards. Saved states in the older shapes
 * (`sha1Mode: true`, `cards: {...}`) turn into that level.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { GroupManager, GroupSortType } from '@/core/GroupManager'
import { GroupState } from '@/core/group/types'
import { normalizeGroupState } from '@/core/group/builders'
import { pileCount, pileSlots } from '@/core/piles'
import { SortDirection } from '@/core/SortManager'
import { PropertyType } from '@/data/models'
import { setSlots, setColumn, SHA1_PROP_ID } from '../harness/stubs/columnStore'
import { setProperty } from '../harness/stubs/dataStore'
import { groupedBy, reset, PROP, leaves, i2gProblems, coverageProblems } from '../harness/world'

const CARD = 2

/** Group by PROP, then by CARD; CARD is a header level until a test turns it into cards. */
async function twoLevels(values: number[], cards: string[]) {
    const m = await groupedBy(values)
    setProperty(CARD, PropertyType.string)
    setColumn(CARD, cards)
    m.setGroupOption(CARD, { direction: SortDirection.Descending, type: GroupSortType.Size })
    await m.update()
    return m
}

test('K1: a header level turned into cards piles each leaf above it, biggest first', async () => {
    // PROP: slots 0-5 are value 1, slots 6-7 value 2
    const m = await twoLevels([1, 1, 1, 1, 1, 1, 2, 2], ['a', 'b', 'b', 'c', 'b', 'c', 'z', 'z'])
    assert.equal(leaves(m).length, 4, 'CARD is a header level first')

    assert.equal(m.setCards(CARD, true), true, 'the header levels changed: a rebuild is needed')
    await m.update()
    assert.deepEqual(m.groupBy, [PROP])
    assert.equal(m.cardLevel?.propertyId, CARD)
    assert.equal(m.sha1Mode, false)

    const [one, two] = leaves(m)
    const p1 = m.result.pileIndex.get(one.id)!
    assert.deepEqual([0, 1, 2].map(k => pileSlots(p1, k)), [[1, 2, 4], [3, 5], [0]])
    assert.equal(pileCount(m.result.pileIndex.get(two.id)!), 1)
    assert.deepEqual(i2gProblems(m), [])
    assert.deepEqual(coverageProblems(m), [])
})

test('K1: the card order follows its group option', async () => {
    const m = await twoLevels([1, 1, 1, 1], ['a', 'b', 'b', 'c'])
    m.setCards(CARD, true)
    await m.update()
    const leaf = () => m.result.pileIndex.get(leaves(m)[0].id)!
    assert.deepEqual(pileSlots(leaf(), 0), [1, 2], 'size, descending')
    m.setGroupOption(CARD, { direction: SortDirection.Ascending })
    m.sortGroups()
    assert.deepEqual(pileSlots(leaf(), 2), [1, 2], 'size, ascending: the biggest is last')
    m.setGroupOption(CARD, { type: GroupSortType.Property })
    m.sortGroups()
    assert.deepEqual([0, 1, 2].map(k => pileSlots(leaf(), k)), [[0], [1, 2], [3]], 'first image order')
})

test('K1: cards off makes the level a header level again', async () => {
    const m = await twoLevels([1, 1, 1], ['a', 'b', 'a'])
    m.setCards(CARD, true)
    await m.update()
    assert.equal(m.setCards(CARD, false), true)
    await m.update()
    assert.equal(m.result.pileIndex.size, 0)
    assert.equal(leaves(m).length, 2)
})

test('K1: a card level loads its column, sha1 cards do not', async () => {
    const m = await twoLevels([1, 1], ['a', 'b'])
    m.setCards(CARD, true)
    assert.deepEqual(m.getRequiredColumns(), [PROP, CARD])
    m.setSha1Mode(true)
    assert.deepEqual(m.getRequiredColumns(), [PROP, CARD], 'CARD is a header level again, sha1 is not loaded')
})

test('K1: the sha1 toggle adds and removes a card level without touching the tree', async () => {
    const m = await groupedBy([1, 1, 2])
    const before = leaves(m).map(g => g.id)
    m.setSha1Mode(true)
    assert.equal(m.sha1Mode, true)
    assert.deepEqual(m.state.groupBy, [PROP, SHA1_PROP_ID])
    assert.deepEqual(m.groupBy, [PROP])
    assert.deepEqual(leaves(m).map(g => g.id), before)
    assert.equal(m.result.pileIndex.size, before.length)
    m.setSha1Mode(false)
    assert.equal(m.sha1Mode, false)
    assert.deepEqual(m.state.groupBy, [PROP])
    assert.equal(m.result.pileIndex.size, 0)
})

test('K1: a level added under sha1 cards goes above them', async () => {
    const m = await groupedBy([1, 1, 2])
    m.setSha1Mode(true)
    setProperty(CARD, PropertyType.string)
    m.setGroupOption(CARD)
    assert.deepEqual(m.state.groupBy, [PROP, CARD, SHA1_PROP_ID])
    assert.equal(m.sha1Mode, true)
})

test('K1: a saved sha1Mode turns into a sha1 card level', () => {
    reset()
    setSlots(3)
    const saved = { groupBy: [PROP], options: {}, sha1Mode: true } as unknown as GroupState
    const m = new GroupManager(saved)
    assert.deepEqual(m.state.groupBy, [PROP, SHA1_PROP_ID])
    assert.equal(m.state.options[SHA1_PROP_ID].cards, true)
    assert.equal('sha1Mode' in m.state, false)
    assert.equal(m.sha1Mode, true)
})

test('K1: sha1Mode is kept until the sha1 property id is known', () => {
    const state = { groupBy: [], options: {}, sha1Mode: true } as unknown as GroupState
    assert.equal(normalizeGroupState(state, null), false)
    assert.equal(state.sha1Mode, true)
    normalizeGroupState(state, 7)
    assert.deepEqual(state.groupBy, [7])
    assert.equal(state.sha1Mode, undefined)

    const off = { groupBy: [], options: {}, sha1Mode: false } as unknown as GroupState
    normalizeGroupState(off, null)
    assert.equal(off.sha1Mode, undefined)
    assert.deepEqual(off.groupBy, [])
})

test('K1: a saved separate `cards` field becomes the last level', () => {
    const state = {
        groupBy: [5, 6], options: { 5: {}, 6: {} },
        cards: { propertyId: 5, sort: 'size', direction: SortDirection.Descending },
    } as unknown as GroupState
    normalizeGroupState(state, null)
    assert.deepEqual(state.groupBy, [6, 5])
    assert.equal(state.options[5].cards, true)
    assert.equal(state.options[5].type, GroupSortType.Size)
    assert.equal('cards' in state, false)
})
