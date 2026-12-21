/**
 * Fichier servant à regrouper les fonctions permettant de communiquer avec le serveur
 */

import axios from 'axios'
import { usePanopticStore } from '../stores/panopticStore'
import {
    DbCommit,
    DbCommitInfo,
    Tag,
    UploadConfirm,
    ExecuteActionPayload,
    PluginDescription,
    ProjectVectorDescription,
    VectorDescription,
    ActionFunctions,
    TabState,
    TabData,
    ImageType,
    ImageStats,
    CommitHistory,
    ActionResult,
    Update,
    ProjectSettings,
    LoadResult,
    VectorType,
    VectorStats,
    ProjectState,
    PluginAddPayload,
    ApiRequestDescription,
    Notif,
    NotifType,
    ImportVerify,
    PointMap,
    ImageAtlas,
    PluginKey
} from '../models'
import { deepCopy, keysToCamel, keysToSnake, sleep, toCamel } from '@/utils/utils'

export const projectApi = axios.create({
    baseURL: (import.meta as any).env.VITE_API_ROUTE,
});

projectApi.interceptors.request.use(config => {
    const panoptic = usePanopticStore()
    const projectId = panoptic.connectionState?.connectedProject
    if (projectId) {
        config.url = `/projects/${projectId}${config.url}`
    } else {
        // TODO: maybe we should throw an error here?
        console.error("No project selected for API call")
    }
    config.params = config.params || {}
    if (panoptic.connectionState?.connectionId) {
        config.params.connection_id = panoptic.connectionState?.connectionId
    }
    if (panoptic.connectionState?.user?.id) {
        config.params.user_id = panoptic.connectionState.user.id
    }
    return config
})

async function uploadFile(route: string, file) {
    let formData = new FormData()
    formData.append('file', file)
    const res = await projectApi.post(route,
        formData, {
        headers: {
            'Content-Type': 'multipart/form-data'
        }
    })
    return res
}

// Define an interface for optional extra data fields
interface AdditionalData {
    [key: string]: string | number | boolean
}

async function uploadFileWithData(route: string, file: File, data: AdditionalData = {}) {
    let formData = new FormData()

    // 1. Append the file
    formData.append('file', file)

    // 2. Append additional data fields
    for (const key in data) {
        if (Object.prototype.hasOwnProperty.call(data, key)) {
            // Convert numbers/booleans to string before appending to FormData
            formData.append(key, String(data[key]))
        }
    }

    // Note: When using modern JS libraries (like Axios or Fetch) and FormData,
    // the browser usually sets the 'Content-Type': 'multipart/form-data' 
    // including the boundary automatically. While explicitly setting it often works, 
    // removing it often simplifies things and prevents boundary errors. 
    // I'll keep it simple here, assuming projectApi handles the multipart request.

    const res = await projectApi.post(route, formData, {
        headers: {
            'Content-Type': 'multipart/form-data'
        }
    })
    return res
}

projectApi.interceptors.response.use(response => response, (error) => {
    const panoptic = usePanopticStore()

    const baseURL: string = error.config.baseURL
    const method = error.config.method
    const url = error.config.url
    const data = error.config.data
    const traceback = error.response?.data?.traceback
    const message = error.response?.data?.message
    const errorName = error.response?.data?.name

    const req: ApiRequestDescription = {
        method, baseURL, url, data
    }

    const notif: Notif = { type: NotifType.ERROR, name: 'BackendError: ' + errorName, message: message, request: req, unexpected: true, traceback: traceback }
    panoptic.notify(notif)
    return Promise.reject(error)
})

export async function apiGetProjectState() {
    const res = await projectApi.get('/project_state')
    return keysToCamel(res.data) as ProjectState
}

export async function apiGetDbState() {
    const res = await projectApi.get('/db_state')
    return keysToCamel(res.data) as DbCommit
}

export const apiGetTags = async () => {
    const res = await projectApi.get('/tags')
    return keysToCamel(res.data) as Tag[]
}

export async function apiMergeTags(tagIds: number[]) {
    const res = await projectApi.post('/tags/merge', { tag_ids: tagIds })
    return keysToCamel(res.data) as DbCommit
}

export const apiGetProperties = async () => {
    const res = await projectApi.get('/property')
    return keysToCamel(res.data)
}

export const apiAddFolder = async (folder: string) => {
    return await projectApi.post('/folders', { path: folder })
}

export const apiImportIiif = async (url: string) => {
    return await projectApi.post('/import/iiif', { url })
}

export const apiGetFolders = async () => {
    let res = await projectApi.get('/folders')
    return keysToCamel(res.data)
}

export const apiGetFileSources = async () => {
    let res = await projectApi.get('/file_sources')
    return keysToCamel(res.data)
}

/** Tag counts. Instance level (default): instance and file cells, `instance_count` +
 *  `sha1_count`; file / subimage level: `count`, rows of that level holding the tag. */
export type TagCount = { tag_id: number; instance_count?: number; sha1_count?: number; count?: number }

export const apiGetTagCounts = async (propertyId?: number, level: RowLevel = 'instance') => {
    const params: Record<string, any> = propertyId !== undefined ? { property_id: propertyId } : {}
    if (level !== 'instance') params.level = level
    const res = await projectApi.get('/tags/counts', { params })
    return res.data as TagCount[]
}

/** Rows of the level under each folder, parents included. */
export const apiGetFolderCounts = async (level: RowLevel = 'instance') => {
    const res = await projectApi.get('/folders/counts', { params: level !== 'instance' ? { level } : {} })
    return res.data as Record<string, number>
}

export const apiImportFolder = async () => {
    let res = await projectApi.post('/folders')
    return res.data
}

export async function apiDeleteFolder(folderId: number) {
    let res = await projectApi.delete('/folder', { params: { folder_id: folderId } })
    return keysToCamel(res.data)
}

export async function apiDeleteFileSource(sourceId: number) {
    let res = await projectApi.delete('/file_source', { params: { source_id: sourceId } })
    return keysToCamel(res.data)
}

export async function apiGetAllTabs(): Promise<TabData[]> {
    let res = await projectApi.get('/tabs')
    return (res.data ?? []) as TabData[]
}

export async function apiCreateTab(id: string, state: TabState, selection?: number[]) {
    await projectApi.post('/tabs', { id, state, selection: selection ?? null })
}

export async function apiUpdateTabState(id: string, state: TabState) {
    await projectApi.put(`/tabs/${id}`, { state })
}

export async function apiDeleteTab(id: string) {
    await projectApi.delete(`/tabs/${id}`)
}

export const apiUploadPropFile = async (file: any) => {
    let formData = new FormData()
    formData.append('file', file)
    const res = await projectApi.post('/property/file',
        formData, {
        headers: {
            'Content-Type': 'multipart/form-data'
        }
    })
    return res
}

export async function apiUploadPropertyCsv(file) {
    const res = await uploadFile('/import/upload', file)
    console.log(res.data)
    return keysToCamel(res.data) as UploadConfirm
}

export async function apiUploadTagsCsv(file, propId) {
    const res = await uploadFileWithData('/import/tags', file, { property_id: propId })
    console.log(res.data)
    return keysToCamel(res.data) as UploadConfirm
}

export async function apiParseImport(options) {
    const res = await projectApi.post('/import/parse', options)
    return keysToCamel(res.data) as ImportVerify
}

/** Queues the import as a background task, shown with the other tasks. */
export async function apiConfirmImport(params) {
    const res = await projectApi.post('/import/confirm', params)
    return keysToCamel(res.data) as { taskId: string }
}

export const apiExportProperties = async (name?: string, images?: number[], key?: string, properties?: number[], exportImages = false,
    opts?: { level?: 'instance' | 'file'; fileIds?: number[]; fileIdColumn?: boolean }) => {
    await projectApi.post('/export', {
        name, images, properties, export_images: exportImages, key,
        level: opts?.level ?? 'instance', file_ids: opts?.fileIds, file_id_column: opts?.fileIdColumn ?? false,
    })
}

export async function apiReImportFolder(folderId: number) {
    let res = await projectApi.post('/reimport_folder', { id: folderId })
    return keysToCamel(res.data)
}

export async function apiResyncFileSource(sourceId: number) {
    await projectApi.post('/file_source/resync', { id: sourceId })
}

export async function apiGetPlugins() {
    let res = await axios.get('/plugins')
    return keysToCamel(res.data) as PluginKey[]
}

export async function apiAddPlugin(payload: PluginAddPayload) {
    let res = await axios.post('/plugins', payload)
    return res.data as string[]
}

export async function apiDelPlugin(name: string) {
    let res = await axios.delete('/plugins', { params: { name } })
    return res.data as string[]
}

export async function apiUpdatePlugin(name: string) {
    let res = await axios.post('/plugin/update', { name })
    return res.data as boolean
}

export async function apiGetPluginsInfo() {
    let res = await projectApi.get('/plugins_info')
    return keysToCamel(res.data) as PluginDescription[]
}

export async function apiStopPlugin(name: string) {
    let res = await projectApi.post('/plugin/stop', { name })
    return keysToCamel(res.data) as PluginDescription[]
}

export async function apiStartPlugin(name: string) {
    let res = await projectApi.post('/plugin/start', { name })
    return keysToCamel(res.data) as PluginDescription[]
}

// Task ids contain '#', so they go in the body rather than the URL
export async function apiStopTask(id: string) {
    await projectApi.post('/task/stop', { id })
}

export async function apiDismissTask(id: string) {
    await projectApi.post('/task/dismiss', { id })
}

export async function apiDismissFinishedTasks() {
    await projectApi.post('/tasks/dismiss_finished')
}

export async function apiSetPluginParams(plugin: string, params: any) {
    let res = await projectApi.post('/plugin_params', { plugin, params })
    return keysToCamel(res.data) as PluginDescription[]
}

export async function apiGetActions() {
    let res = await projectApi.get('/actions')
    const raw = res.data
    const result: ActionFunctions = {}
    for (const key in raw) {
        result[key] = keysToCamel(raw[key])
    }
    return result as ActionFunctions
}

export async function apiCallActions(req: ExecuteActionPayload) {
    let res = await projectApi.post('/action_execute', keysToSnake(req)).catch((err) => console.log(err.response))
    if (!res) return
    const ares: ActionResult = res.data
    if (ares.commit) ares.commit = keysToCamel(ares.commit)
    if (ares.groups) ares.groups = keysToCamel(ares.groups)
    if (res.data.task_id) ares.taskId = res.data.task_id
    return ares
}

export async function apiGetVectorInfo() {
    let res = await projectApi.get('/vectors_info')
    return res.data as ProjectVectorDescription
}

export function mapVectorType(p: any[]): VectorType {
    return { id: p[0], source: p[1], params: p[2] }
}

export async function apiGetVectorTypes() {
    let res = await projectApi.get('/vector_types')
    return (res.data as any[]).map(mapVectorType) as VectorType[]
}

// key: the tree's server cache key, for /dendro/score (null when there is no tree).
// job: id to poll with apiGetDendroProgress / stop with apiCancelDendro. onUpload / onDownload get
// a fraction (null when the size is unknown); signal aborts the request.
export async function apiGetDendroTree(vectorTypeId: number, contentIds: Int32Array, force = false, opts: {
    job?: string, signal?: AbortSignal,
    onUpload?: (fraction: number | null) => void, onDownload?: (fraction: number | null) => void,
} = {}) {
    // the content ids go as raw int32 (little-endian, as every platform the app runs on)
    const body = contentIds.buffer.slice(contentIds.byteOffset, contentIds.byteOffset + contentIds.byteLength)
    let res = await projectApi.post('/dendro/tree', body, {
        params: { vector_type_id: vectorTypeId, force, ...(opts.job ? { job: opts.job } : {}) },
        headers: { 'Content-Type': 'application/octet-stream' },
        responseType: 'arraybuffer',
        signal: opts.signal,
        onUploadProgress: e => opts.onUpload?.(e.total ? e.loaded / e.total : null),
        onDownloadProgress: e => opts.onDownload?.(e.total ? e.loaded / e.total : null),
    })
    return { data: res.data as ArrayBuffer, key: (res.headers['x-dendro-key'] as string | undefined) ?? null }
}

/** Steps of a dendro build (same shape as a project open's progress), null when unknown. */
export async function apiGetDendroProgress(job: string): Promise<any | null> {
    const res = await projectApi.get('/dendro/progress', { params: { job } })
    return res.data
}

export async function apiCancelDendro(job: string) {
    await projectApi.post('/dendro/cancel', { job })
}

// Concept score of every image of tree `key`, by order position. pos, neg: [start, end) order runs.
export async function apiGetDendroScore(key: string, pos: [number, number][], neg: [number, number][]) {
    let res = await projectApi.post('/dendro/score', { key, pos, neg }, { responseType: 'arraybuffer' })
    return new Float32Array(res.data as ArrayBuffer)
}

export async function apiGetVectorStats() {
    let res = await projectApi.get('/vector_stats')
    return keysToCamel(res.data) as VectorStats
}

export async function apiDeleteVectorType(id: number) {
    let res = await projectApi.post('/delete_vector_type', { id })
}

export async function apiSetDefaultVector(vector: VectorDescription) {
    let res = await projectApi.post('/default_vectors', vector)
    return res.data as ProjectVectorDescription
}

export async function apiGetUIData(key: string) {
    let res = await projectApi.get('/ui_data/' + key)
    return res.data as any
}

export async function apiGetAllUIData() {
    let res = await projectApi.get('/ui_data')
    return res.data as Record<string, any>
}

export async function apiSetUIData(key: string, data: any) {
    let res = await projectApi.post('/ui_data', { key, data })
    return res.data as any
}

export async function apiSetUIDataBulk(data: Record<string, any>) {
    let res = await projectApi.post('/ui_data_bulk', data)
    return res.data as any
}

export async function apiListMaps() {
    const res = await projectApi.get('/list_maps');
    return keysToCamel(res.data) as PointMap[]
}

export async function apiGetMap(mapId: number) {
    const res = await projectApi.get(`/map/${mapId}`);
    return keysToCamel(res.data) as PointMap;
}

export async function apiDeleteMap(mapId: number) {
    const res = await projectApi.delete('/map', {
        params: {
            map_id: mapId
        }
    });
    return keysToCamel(res.data);
}

export async function apiUndo() {
    const res = await projectApi.post('/undo')
    return keysToCamel(res.data) as DbCommitInfo
}

export async function apiRedo() {
    const res = await projectApi.post('/redo')
    return keysToCamel(res.data) as DbCommitInfo
}

export async function apiGetCommits(limit: number = 500): Promise<DbCommitInfo[]> {
    const res = await projectApi.get('/commits', { params: { limit } })
    return keysToCamel(res.data) as DbCommitInfo[]
}

export async function apiSetCommitActive(id: number, active: boolean) {
    const res = await projectApi.post('/set_commit_active', { id, active })
    return res.data
}

export async function apiCompact(id: number) {
    const res = await projectApi.post('/compact', { id })
    return res.data
}

export type DataActionKind = 'deleteAll' | 'eraseDeleted' | 'vacuum' | 'integrity'

export async function apiDataAction(kind: DataActionKind): Promise<{ count: number, reload: boolean, problems?: string[] }> {
    const res = await projectApi.post('/data/action', { kind })
    return res.data
}

/** Steps of the running (or last) data action, same shape as a project open's progress. */
export async function apiDataActionProgress(): Promise<any | null> {
    const res = await projectApi.get('/data/action_progress')
    return res.data
}

export async function apiAllocateTags(n: number): Promise<number[]> {
    const res = await projectApi.get('/allocate/tags', { params: { n } })
    return res.data as number[]
}

export async function apiAllocatePropertyGroups(n: number = 1): Promise<number[]> {
    const res = await projectApi.get('/allocate/property_groups', { params: { n } })
    return res.data as number[]
}

export async function apiCommitUpsert(commit: DbCommit): Promise<DbCommit> {
    const fixed: any = {}
    if (commit.properties?.length) fixed.properties = commit.properties.map(p => keysToSnake(p))
    if (commit.tags?.length) fixed.tags = commit.tags.map(t => keysToSnake(t))
    if (commit.instanceValues?.length) fixed.instance_values = commit.instanceValues.map(v => keysToSnake(v))
    if (commit.imageValues?.length) fixed.image_values = commit.imageValues.map(v => keysToSnake(v))
    if (commit.fileValues?.length) fixed.file_values = commit.fileValues.map(v => keysToSnake(v))
    if (commit.propertyGroups?.length) fixed.property_groups = commit.propertyGroups.map(g => keysToSnake(g))
    if (commit.instances?.length) fixed.instances = commit.instances.map(i => keysToSnake(i))
    const res = await projectApi.post('/commit/upsert', fixed)
    return keysToCamel(res.data) as DbCommit
}

export async function apiCommitDelete(commit: DbCommit): Promise<any> {
    const fixed: any = {}
    if (commit.emptyInstances?.length) fixed.empty_instances = commit.emptyInstances
    if (commit.emptyProperties?.length) fixed.empty_properties = commit.emptyProperties
    if (commit.emptyTags?.length) fixed.empty_tags = commit.emptyTags
    if (commit.emptyPropertyGroups?.length) fixed.empty_property_groups = commit.emptyPropertyGroups
    if (commit.emptyInstanceValues?.length) fixed.empty_instance_values = commit.emptyInstanceValues.map(v => keysToSnake(v))
    if (commit.emptyImageValues?.length) fixed.empty_image_values = commit.emptyImageValues.map(v => keysToSnake(v))
    if (commit.emptyFileValues?.length) fixed.empty_file_values = commit.emptyFileValues.map(v => keysToSnake(v))
    const res = await projectApi.post('/commit/delete', fixed)
    return keysToCamel(res.data)
}

// scope 'own' (default) = only this user's commits — the stacks Ctrl+Z acts on.
// scope 'all' = every author's commits, for displaying the project-wide history.
export async function apiGetHistory(scope: 'own' | 'all' = 'own') {
    const res = await projectApi.get('/history', { params: { scope } })
    return res.data as CommitHistory
}

export async function apiGetImageTypes(): Promise<ImageType[]> {
    const res = await projectApi.get('/image_types')
    return keysToCamel(res.data) as ImageType[]
}

export async function apiUpsertImageType(type: ImageType): Promise<ImageType> {
    const res = await projectApi.post('/image_types', keysToSnake(type))
    return keysToCamel(res.data) as ImageType
}

export async function apiDeleteImageType(typeId: number) {
    await projectApi.delete(`/image_types/${typeId}`)
}

export async function apiGenerateImages(typeIds?: number[]) {
    await projectApi.post('/image_types/generate', { type_ids: typeIds ?? null })
}

export async function apiGetImageStats(): Promise<ImageStats> {
    const res = await projectApi.get('/image_stats')
    return keysToCamel(res.data) as ImageStats
}

export async function apiGetSettings() {
    const res = await projectApi.get('/settings')
    return keysToCamel(res.data) as ProjectSettings
}

export async function apiSetSettings(settings: ProjectSettings) {
    const res = await projectApi.post('/settings', keysToSnake(settings))
    return keysToCamel(res.data)
}

// Top-level keys only: a row stream's values are flat arrays, and walking them (`keysToCamel`)
// copies every value of every line.
function shallowCamel(o: any) {
    const n: any = {}
    for (const k in o) n[toCamel(k)] = o[k]
    return n
}

// Yields to the page now and then while a stream is parsed, so the progress bar paints. A
// message, not requestAnimationFrame (one line per frame, and none at all in a hidden tab) nor
// setTimeout (clamped to 1 s in a hidden tab).
function yieldToPage(): Promise<void> {
    return new Promise(r => {
        const c = new MessageChannel()
        c.port1.onmessage = () => r()
        c.port2.postMessage(null)
    })
}

async function _streamNdjson<T>(url: string, callback: (data: T) => void | Promise<void>, deep = true) {
    const response = await fetch(url, { method: 'GET' })
    if (!response.ok) throw new Error('Failed to fetch data from the stream')
    const reader = response.body?.getReader()
    if (!reader) throw new Error('No reader available')

    const camel = deep ? keysToCamel : shallowCamel
    const decoder = new TextDecoder()
    let buffer = ''
    let lastYield = performance.now()
    try {
        while (true) {
            const { done, value } = await reader.read()
            if (done) {
                if (buffer.trim()) {
                    try { await callback(camel(JSON.parse(buffer))) }
                    catch (e) { console.error('Failed to parse final chunk:', buffer, e) }
                }
                break
            }
            const text = decoder.decode(value, { stream: true })
            // most chunks end mid-line: only split when the chunk holds a line end
            if (text.indexOf('\n') < 0) { buffer += text; continue }
            buffer += text
            const lines = buffer.split('\n')
            buffer = lines.pop() || ''
            for (const line of lines) {
                const trimmed = line.trim()
                if (!trimmed) continue
                try { await callback(camel(JSON.parse(trimmed))) }
                catch (e) { console.error('Failed to parse line:', trimmed, e) }
            }
            if (performance.now() - lastYield > 50) {
                await yieldToPage()
                lastYield = performance.now()
            }
        }
    } finally {
        reader.releaseLock()
    }
}

export async function apiStreamSlimState(callback: (data: LoadResult) => void) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    await _streamNdjson(
        `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}/db_state_slim`,
        callback
    )
}

export async function apiStreamLoadState(callback: (data: LoadResult) => void) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    await _streamNdjson(
        `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}/db_state_stream`,
        callback
    )
}

export type InstanceBaseBatch = {
    ids: number[]
    sha1s: (string | null)[]
    fileIds: (number | null)[]
    total?: number
}

export async function apiStreamInstanceBase(callback: (batch: InstanceBaseBatch) => void | Promise<void>) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    await _streamNdjson<InstanceBaseBatch>(
        `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}/instances/base`,
        callback,
    )
}

export async function apiStreamColumn(propId: number, callback: (data: LoadResult) => void | Promise<void>) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    await _streamNdjson<LoadResult>(
        `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}/instances/column/${propId}`,
        callback,
    )
}

export async function apiGetInitState() {
    const res = await projectApi.get('/init_state')
    return keysToCamel(res.data)
}

export async function apiBenchmark() {
    console.log('start bench')
    let old = performance.now()
    const res = await projectApi.get('/benchmark')
    console.log((performance.now()-old) / 1000)
    console.log(res.data)
    return res.data
}

export async function apiGetAtlas(atlasId: number) {
    const res = await projectApi.get('/atlas/' + String(atlasId))
    return keysToCamel(res.data) as ImageAtlas
}

export async function apiGenerateAtlas() {
    await projectApi.post('/atlas/generate')
}

/** `/delta` answers `{reset: true}` when the deletes since `since` are no longer known (the
 *  backend restarted, or dropped them): only a reload brings the page back in sync. */
function resetIfStale(data: any) {
    if (data?.reset) {
        location.reload()
        throw new Error('delta: out of sync with the backend, reloading')
    }
}

export async function apiGetDelta(
    since: number,
    opts?: { fullPropIds?: number[]; pointPropIds?: number[]; instanceIds?: number[]; files?: boolean; levels?: RowLevel[] }
): Promise<LoadResult & { fileDelta?: FileDelta, levelDeltas?: Partial<Record<RowLevel, LevelDelta>> }> {
    const params: Record<string, string> = { since: String(since) }
    if (opts?.files) params.files = 'true'
    if (opts?.levels?.length) params.levels = opts.levels.join(',')
    if (opts?.fullPropIds?.length)  params.full_prop_ids  = opts.fullPropIds.join(',')
    if (opts?.pointPropIds?.length) params.point_prop_ids = opts.pointPropIds.join(',')
    if (opts?.instanceIds?.length)  params.instance_ids   = opts.instanceIds.join(',')
    const res = await projectApi.get('/delta', { params })
    resetIfStale(res.data)
    return keysToCamel(res.data) as LoadResult & { fileDelta?: FileDelta, levelDeltas?: Partial<Record<RowLevel, LevelDelta>> }
}
// ---------------------------------------------------------------------------
// Files by id. Here a file is the storage file (one per
// hash, `files.id`), not a path: the instance routes' `fileId` is a path id. A file property
// has mode 'sha1'. The file row store (columnStore RowKind 'file') reads them.
// ---------------------------------------------------------------------------

export type FileBaseBatch = {
    ids: number[]
    hashes: (string | null)[]
    sizes: number[]
    kinds: number[]
    /** per file: its path ids, present paths first */
    pathIds: number[][]
    /** per file: its full paths, same order as pathIds */
    paths: (string | null)[][]
    /** first line only */
    total?: number
}

export type FileColumnBatch = {
    fileColumns: { propertyId: number, ids: number[], values: string[] }[]
    state: { counterFileValue?: number, maxFileValue?: number }
}

export type FileDelta = {
    ids?: number[]
    hashes?: (string | null)[]
    sizes?: number[]
    kinds?: number[]
    pathIds?: number[][]
    paths?: (string | null)[][]
    emptyFiles?: number[]
    emptyPaths?: number[]
    values?: { propertyId: number, ids: number[], values: string[] }[]
    emptyValues?: { propertyId: number, fileId: number }[]
}

export type LevelCounts = {
    instances: number
    files: number
    paths: number
    filesWithInstance: number
    subimages?: number
}

export type FileValueWrite = { propertyId: number, fileId: number, value: any }

function _projectUrl(path: string) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    return `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}${path}`
}

/** Every file, with or without an instance. */
export async function apiStreamFileBase(callback: (batch: FileBaseBatch) => void | Promise<void>) {
    await _streamNdjson<FileBaseBatch>(_projectUrl('/files/base'), callback)
}

/** Values of a file property keyed by file id; values are JSON strings. */
export async function apiStreamFileColumn(propId: number, callback: (batch: FileColumnBatch) => void | Promise<void>) {
    await _streamNdjson<FileColumnBatch>(_projectUrl(`/files/column/${propId}`), callback)
}

/** {fileId: {propId: value}}; instance properties are skipped. */
/** Values of some rows of a level (the visible ones): `{row id: {prop id: value}}`. */
export async function apiGetRowValues(level: RowLevel, ids: number[], propIds: number[]): Promise<Record<number, Record<number, any>>> {
    const res = await projectApi.post(`/rows/${level}/values`, { ids, prop_ids: propIds })
    return res.data
}

/** Some rows of a level, in the /rows/{level}/base shape (a file's paths, a subimage's file and
 *  rectangle). Unknown ids are left out. */
export async function apiGetRows(level: RowLevel, ids: number[]): Promise<RowBaseBatch> {
    const res = await projectApi.post(`/rows/${level}/rows`, { ids })
    return keysToCamel(res.data) as RowBaseBatch
}

export async function apiGetFileValues(fileIds: number[], propIds: number[]): Promise<Record<number, Record<number, any>>> {
    const res = await projectApi.post('/files/values', { ids: fileIds, prop_ids: propIds })
    return res.data
}

/** One undoable commit; a null value clears the cell, a tag value is a list of tag ids. */
export async function apiSetFileValues(values: FileValueWrite[]): Promise<{ ok: boolean, written: number }> {
    const res = await projectApi.post('/commit/file_values', {
        values: values.map(v => ({ property_id: v.propertyId, file_id: v.fileId, value: v.value }))
    })
    return res.data
}

/** The delta since a sequence with its file part (`fileDelta`); the other fields as apiGetDelta. */
export async function apiGetDeltaWithFiles(since: number): Promise<LoadResult & { fileDelta?: FileDelta }> {
    const res = await projectApi.get('/delta', { params: { since: String(since), files: 'true' } })
    resetIfStale(res.data)
    return keysToCamel(res.data) as LoadResult & { fileDelta?: FileDelta }
}

export async function apiGetLevelCounts(): Promise<LevelCounts> {
    const res = await projectApi.get('/counts')
    return keysToCamel(res.data) as LevelCounts
}

/** One new instance per file, cover = that file; one undoable commit. Returns the new ids. */
export async function apiCreateInstancesFromFiles(fileIds: number[]): Promise<{ ids: number[] }> {
    const res = await projectApi.post('/instances/create', { file_ids: fileIds })
    return keysToCamel(res.data)
}

// ---------------------------------------------------------------------------
// Rows by level: one set of routes for instance, file and
// subimage rows. `parents` is the index to the level above: an instance's cover file (storage
// file id), a subimage's root file (at any nesting depth); files have none.
// ---------------------------------------------------------------------------

export type RowLevel = 'instance' | 'file' | 'subimage'

export type RowBaseBatch = {
    ids: number[]
    /** instance: cover file id; subimage: file id; absent for files */
    parents?: (number | null)[]
    /** instance: cover hash; file: its hash; subimage: its file's hash */
    hashes: (string | null)[]
    /** instance: the cover's path id (number | null); file (`/rows/file/rows` only): every path id of the file */
    pathIds?: (number | null)[] | number[][]
    /** file (`/rows/file/rows` only): every full path of the file */
    paths?: (string | null)[] | (string | null)[][]
    /** instance only: how many images the instance has */
    fileCounts?: number[]
    /** instance only: the hashes of all its images when it has several (cover first), else null */
    imageHashes?: (string[] | null)[]
    /** file (`/rows/file/rows` only) */
    sizes?: number[]
    kinds?: number[]
    /** subimage only: the rectangle, fractions 0..1 of the root file's EXIF-rotated frame */
    x0?: number[]; y0?: number[]; x1?: number[]; y1?: number[]
    /** subimage only: the direct parent content (the file, or another subimage when nested) */
    parentIds?: number[]
    /** subimage only: the label given at creation (e.g. 'face'), null when none */
    labels?: (string | null)[]
    /** subimage only: the outline as a flat [x, y, …] list in the same fractions, null for the plain box */
    polygons?: (number[] | null)[]
    /** first line only */
    total?: number
    level?: RowLevel
}

export type RowColumnBatch = {
    propertyId: number
    ids: number[]
    /** JSON strings */
    values: string[]
    /** first line only */
    total?: number
}

export type LevelDelta = Omit<RowBaseBatch, 'total' | 'level'> & {
    removed: number[]
    values: { propertyId: number, ids: number[], values: string[] }[]
    emptyValues: { propertyId: number, id: number }[]
}

export type RowValueWrite = { propertyId: number, id: number, value: any }

export async function apiStreamRowsBase(level: RowLevel, callback: (batch: RowBaseBatch) => void | Promise<void>) {
    await _streamNdjson<RowBaseBatch>(_projectUrl(`/rows/${level}/base`), callback, false)
}

/** Values of a property keyed by row id of the level (HTTP 400: no cells at that level). */
export async function apiStreamRowsColumn(level: RowLevel, propId: number, callback: (batch: RowColumnBatch) => void | Promise<void>) {
    await _streamNdjson<RowColumnBatch>(_projectUrl(`/rows/${level}/column/${propId}`), callback, false)
}

/** One undoable commit; a null value clears the cell, a tag value is a list of tag ids. */
export async function apiSetRowValues(level: RowLevel, values: RowValueWrite[]): Promise<{ ok: boolean, written: number }> {
    const res = await projectApi.post(`/commit/rows/${level}/values`, {
        values: values.map(v => ({ property_id: v.propertyId, id: v.id, value: v.value }))
    })
    return res.data
}
