const entries: Record<string, any> = {}
export function entryStore(kind: string) {
    if (!entries[kind]) entries[kind] = {
        instanceData: {},
        refreshRows() {}, applyValues() {}, clear() {}, setLocalValue() {},
    }
    return entries[kind]
}
export function useInstanceStore() { return { instanceData: {} } }
