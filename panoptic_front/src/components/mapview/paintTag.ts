import { isReadonly, Property, PropertyType } from '@/data/models'
import { useDataStore } from '@/data/stores/dataStore'
import { RowStore, useColumnStore } from '@/data/stores/columnStore'
import { propertyApplies } from '@/data/lib/rowIndex'
import { isTag } from '@/utils/utils'

// Tag properties the map's tag brush can write.
export function paintableProperty(p: Property) {
    return isTag(p.type) && !isReadonly(p)
}

function nextValue(type: PropertyType, old: number[], tagId: number, remove: boolean): number[] {
    if (remove) return old.filter(t => t !== tagId)
    if (type === PropertyType.tag) return [tagId]
    return old.includes(tagId) ? old : [...old, tagId]
}

function sameTags(a: number[], b: number[]) {
    return a.length === b.length && a.every(t => b.includes(t))
}

/**
 * Adds `tagId` to (or removes it from) the rows at these slots, in a single commit so one
 * brush stroke is one undo step. Rows whose value would not change are left out.
 *
 * Current values come from the full column, which commits and undos keep up to date (the map's
 * highlight reads it too).
 */
export async function paintTag(propertyId: number, tagId: number, slots: number[], remove: boolean, rows?: RowStore) {
    const data = useDataStore()
    const columnStore = rows ?? useColumnStore()
    const property = data.properties[propertyId]
    if (!property || !paintableProperty(property) || !propertyApplies(columnStore.rowKind, property)) return
    await columnStore.requireFullColumn(propertyId)

    const ids: number[] = [], values: number[][] = []
    const rowIds = columnStore.instanceIds()
    for (const slot of slots) {
        const raw = columnStore.readSlot(propertyId, slot)
        const old = Array.isArray(raw) ? raw : []
        const value = nextValue(property.type, old, tagId, remove)
        if (!sameTags(old, value)) { ids.push(rowIds[slot]); values.push(value) }
    }
    if (ids.length) await data.setValues(columnStore.rowKind, [{ propertyId, ids, values }])
}
