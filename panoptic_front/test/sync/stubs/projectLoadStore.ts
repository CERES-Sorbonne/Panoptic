export function useProjectLoadStore() {
    return { track: async <T>(_key: string, work: () => Promise<T> | T) => work() }
}
