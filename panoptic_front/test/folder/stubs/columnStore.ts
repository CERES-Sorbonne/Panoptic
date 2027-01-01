/** Minimal column store for the folder data-flow tests. */
export type RowKind = 'instance' | 'content' | 'subcontent'
export const ROW_KINDS: RowKind[] = ['instance', 'content', 'subcontent']
const stores: Record<RowKind, any> = {
    instance: make('instance'), content: make('content'), subcontent: make('subcontent'),
}
function make(kind: RowKind) {
    return {
        kind,
        slotMap: new Map<number, number>(),
        registerProperty() {},
        registerDerived() {},
        dropColumn() {},
        requireFullColumn: async () => {},
        setRows() {},
        removeRows: (ids: number[] = []) => ids,
        refreshDerived() {},
        refreshRows() {},
        applyValues: async () => [],
        removeTagIds: () => [],
        instancesWithTagIds: () => [],
        instanceIds: () => [],
        childrenOf: () => [],
        setLocalValue() {},
        clear() {},
    }
}
export function rowStore(kind: RowKind) { return stores[kind] }
export const fileTable = {
    remove: (ids: number[] = []) => new Set(ids),
    set: () => [],
    firstOf: () => null,
    clear() {},
}
export const loadAllRows = () => Promise.resolve()
export const whenFilesReady = Promise.resolve()
export function useColumnStore() {
    return {
        slotMap: new Map<number, number>(),
        registerDerived() {},
        removeRows: (ids: number[] = []) => ids,
        getInstancesByContent: () => [],
        instancesOfContents: () => [],
        imagesOf: () => [],
    }
}
