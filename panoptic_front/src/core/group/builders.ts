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
 * - `sha1Mode: true` becomes a sha1 level drawn as cards. It is kept until the sha1 property's
 *   id is known (the row stores are set up after the project's properties load).
 * - `cards` (a card level held apart from groupBy) becomes that level.
 * Returns true when the state changed.
 */
export function normalizeGroupState(state: GroupState, sha1PropId: number | null): boolean {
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
    if (state.sha1Mode !== undefined) {
        if (state.sha1Mode && sha1PropId == null) return changed
        if (state.sha1Mode) addCardLevel(sha1PropId as number, sha1CardOption())
        delete state.sha1Mode
        changed = true
    }
    return changed
}

// The option of the sha1 card level the sha1 toggle adds: cards in the order of their first image.
export function sha1CardOption(): GroupOption {
    return { direction: SortDirection.Ascending, type: GroupSortType.Property, cards: true }
}
