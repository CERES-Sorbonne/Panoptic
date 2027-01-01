/** Controllable backend answers for the folder data-flow tests. */
export const mock = {
    state: { sequence: 10, fileSources: [], folders: [], propertyGroups: [], properties: [], tags: [] } as any,
    deltas: [] as any[],
    folderCount: null as null | (() => Promise<Record<string, number>>),
    history: { undo: [], redo: [] },
}
export async function apiGetState() { return mock.state }
export async function apiGetDelta(_since: number) {
    return mock.deltas.shift() ?? { reset: false, sequence: mock.state.sequence, rows: {}, deleted: {}, values: [] }
}
export async function apiGetHistory() { return mock.history }
export async function apiGetRowCounts() { return { instances: 0, contents: 0, subcontents: 0, files: 0, contentsWithInstance: 0 } }
export async function apiGetTagCounts() { return [] }
export async function apiGetFolderCounts() {
    return mock.folderCount ? mock.folderCount() : {}
}
export async function apiGetUIData() { return {} }
export async function apiSetUIData() {}
export async function apiCommit() { return { commitId: 1, sequence: mock.state.sequence, ids: {} } }
export async function apiUndo() {}
export async function apiRedo() {}
export async function apiStartAction() { return {} as any }
export async function apiStreamRows() { return [] as any }
export async function apiStreamColumn() { return [] as any }
export async function apiGetValues() { return [] }
export async function apiSetTab() {}
export async function apiSetTabSelection() {}
export async function apiDeleteTab() {}
export async function apiGetAllTabs() { return [] }
