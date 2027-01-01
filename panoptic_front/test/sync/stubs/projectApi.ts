/** Controllable backend answers for the headless sync tests. */
export const mock = {
    state: {
        sequence: 10,
        fileSources: [] as any[],
        folders: [] as any[],
        propertyGroups: [] as any[],
        properties: [] as any[],
        tags: [] as any[],
    } as any,
    rows: {
        content: { ids: [] as number[], hashes: [] as string[] },
        file: { ids: [] as number[], folderIds: [] as number[], contentIds: [] as number[], names: [] as string[], createdAt: [] as (number | null)[] },
        instance: { ids: [] as number[], offsets: [0], contentIds: [] as number[] },
        subcontent: { ids: [] as number[], parentIds: [] as number[], boxes: [] as number[][], polygons: [] as any[], infos: [] as any[] },
    } as Record<string, any>,
    deltas: [] as any[],
}

export function resetMock() {
    mock.state = { sequence: 10, fileSources: [], folders: [], propertyGroups: [], properties: [], tags: [] }
    mock.rows = {
        content: { ids: [], hashes: [] },
        file: { ids: [], folderIds: [], contentIds: [], names: [], createdAt: [] },
        instance: { ids: [], offsets: [0], contentIds: [] },
        subcontent: { ids: [], parentIds: [], boxes: [], polygons: [], infos: [] },
    }
    mock.deltas = []
}

export async function apiGetState() { return mock.state }
export async function apiGetDelta(_since: number) {
    return mock.deltas.shift() ?? { reset: false, sequence: mock.state.sequence, rows: {}, deleted: {}, values: [] }
}
export function apiStreamRows(kind: string, onCount: (n: number) => void, onPart: (rows: any) => void) {
    const rows = mock.rows[kind]
    onCount(rows.ids.length)
    if (rows.ids.length) onPart(rows)
    return Promise.resolve()
}
export function apiStreamColumn(_propertyId: number, onCount: (n: number) => void, _onPart: (part: any) => void) {
    onCount(0)
    return Promise.resolve()
}
export async function apiGetRowCounts() { return { instances: 0, contents: 0, subcontents: 0, files: 0, contentsWithInstance: 0 } }
export async function apiGetTagCounts() { return [] }
export async function apiGetFolderCounts() { return {} }
export async function apiGetUIData() { return {} }
export async function apiSetUIData() {}
export async function apiGetHistory() { return { undo: [], redo: [] } }
export async function apiCommit() { return { commitId: 1, sequence: mock.state.sequence, ids: {} } }
export async function apiUndo() {}
export async function apiRedo() {}
export async function apiStartAction() { return {} as any }
export async function apiGetValues() { return [] }
export async function apiRunAction() { return { kind: 'done', message: null, name: null } }
export function resultGroups() { return [] }

export class JobError extends Error {}
export async function apiDismissFinishedJobs() {}
export async function apiDismissJob(_id: string) {}
export async function apiGetJobs() { return [] as any[] }
export async function apiGetPluginsInfo() { return [] as any[] }
export async function apiSetPluginParams(_plugin: string, _params: any) { return [] as any[] }
export async function apiStartPlugin(_name: string) { return [] as any[] }
export async function apiStopJob(_id: string) {}
export async function apiStopPlugin(_name: string) { return [] as any[] }
