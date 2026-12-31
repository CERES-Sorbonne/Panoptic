/**
 * Group / GroupState / GroupOption factories.
 */
import { PropertyIndex, PropertyType, DateUnit } from "@/data/models";
import { SortDirection } from "../SortManager";
import { Group, GroupType, GroupOption, GroupSortType, GroupState } from "./types";

export function buildGroup(id: string | number, slots: number[], type: GroupType = GroupType.All): Group {
    return {
        id,
        key: [],
        slots,
        type,
        children: [],
        depth: 0,
        order: -1,
        start: 0,
        end: 0,
        meta: { propertyValues: [] },
        view: { closed: false }
    } as Group
}

export function buildRoot(slots: number[]): Group {
    return buildGroup(0, slots)
}

export function buildGroupOption(propertyId: number, properties: PropertyIndex): GroupOption {
    const res: GroupOption = { direction: SortDirection.Ascending, type: GroupSortType.Property }
    const property = properties[propertyId]
    if (property?.type == PropertyType.date) res.stepUnit = DateUnit.Day
    return res
}

export function createGroupState(): GroupState {
    return { groupBy: [], options: {} }
}

/**
 * Bring a saved state to the current shape, where a card level is the last groupBy level with
 * `cards` set on its option:
 * - `stacked: true` becomes a hash level drawn as cards. It is kept until the hash property's
 *   id is known (the row stores are set up after the project's properties load).
 * - `cards` (a card level held apart from groupBy) becomes that level.
 * Returns true when the state changed.
 */
export function normalizeGroupState(state: GroupState, hashPropId: number | null): boolean {
    let changed = false
    const addCardLevel = (propertyId: number, option: GroupOption) => {
        const i = state.groupBy.indexOf(propertyId)
        if (i >= 0) state.groupBy.splice(i, 1)
        state.groupBy.push(propertyId)
        state.options[propertyId] = { ...(state.options[propertyId] ?? {}), ...option, cards: true }
    }
    if (state.cards !== undefined) {
        const cards = state.cards
        if (cards) addCardLevel(cards.propertyId, {
            direction: cards.direction,
            type: cards.sort === 'size' ? GroupSortType.Size : GroupSortType.Property,
        })
        delete state.cards
        changed = true
    }
    if (state.stacked !== undefined) {
        if (state.stacked && hashPropId == null) return changed
        if (state.stacked) addCardLevel(hashPropId as number, contentCardOption())
        delete state.stacked
        changed = true
    }
    return changed
}

// The option of the hash card level the hash toggle adds: cards in the order of their first image.
export function contentCardOption(): GroupOption {
    return { direction: SortDirection.Ascending, type: GroupSortType.Property, cards: true }
}
