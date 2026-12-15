import { InjectionKey, inject } from 'vue'
import { RowKind, RowSource, RowStore, rowSource } from '@/data/stores/columnStore'
import { EntryStore, entryStore } from '@/data/stores/instanceStore'

/**
 * The row kind (instance or file rows) of the collection a component renders.
 *
 * ViewPanel / FilterPanel / TopBarPanel provide it from their collection; components below them
 * read their rows through useRowSource (or its two halves below) instead of the instance
 * stores. A component outside any view gets the instance rows. The views are keyed by the row
 * kind, so a component never outlives a switch: reading the source once in setup is safe.
 */
export const rowKindKey: InjectionKey<() => RowKind> = Symbol('rowKind')

export function useRowKind(): RowKind {
    const get = inject(rowKindKey, null)
    return get ? get() : 'instance'
}

/** The row source (opti/sql-changes.md §7) of the collection this component shows. */
export function useRowSource(): RowSource {
    return rowSource(useRowKind())
}

/** The column store of the rows this component shows. */
export function useRowColumnStore(): RowStore {
    return useRowSource().rows
}

/** The display entries (values for inputs) of the rows this component shows. */
export function useRowEntryStore(): EntryStore {
    return entryStore(useRowKind())
}
