/**
 * The routes of the open project (backend `notes/routes_reference.md`).
 */

import axios from 'axios'
import { usePanopticStore } from '../stores/panopticStore'
import {
    ActionFunctions, ActionResult, ApiRequestDescription, Commit, CommitHistory, CommitInfo, CommitResult,
    ExecuteActionPayload, FileSource, FileSourceStatus, Folder, GroupResult, ImageStats, ImageType, ImportCheck,
    Job, Notif, NotifType, PluginDescription, PointMap, Property, PropertyGroup, PropertyType, PropertyValues,
    TabData, TabState, Upload, VectorType, isJobActive,
} from '../models'
import { keysToCamel, keysToSnake, sleep, toCamel } from '@/utils/utils'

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
    return config
})

projectApi.interceptors.response.use(response => response, (error) => {
    if (axios.isCancel(error)) return Promise.reject(error)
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

function projectUrl(path: string) {
    const projectId = usePanopticStore().connectionState?.connectedProject
    return `${(import.meta as any).env.VITE_API_ROUTE}/projects/${projectId}${path}`
}

/** Who asks: every request carries it. */
function identity(): string {
    const id = usePanopticStore().connectionState?.connectionId
    return id ? '?connection_id=' + encodeURIComponent(id) : ''
}

// Top-level keys only: the columns of an answer are long flat arrays that a deep walk would copy.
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

/** Read an NDJSON answer: its header line, then each part. */
async function streamNdjson<H, P>(path: string, onHeader: (h: H) => void, onPart: (p: P) => void) {
    const response = await fetch(projectUrl(path) + identity())
    if (!response.ok || !response.body) throw new Error(`${path}: ${response.status} ${await response.text().catch(() => '')}`)
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let header = true
    let lastYield = performance.now()
    const read = (line: string) => {
        if (!line.trim()) return
        const data = shallowCamel(JSON.parse(line))
        if (header) { header = false; onHeader(data) }
        else onPart(data)
    }
    while (true) {
        const { done, value } = await reader.read()
        if (done) break
        const text = decoder.decode(value, { stream: true })
        buffer += text
        // most chunks end mid-line: only split when the chunk holds a line end
        if (text.indexOf('\n') < 0) continue
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        for (const line of lines) {
            read(line)
            if (performance.now() - lastYield > 50) {
                await yieldToPage()
                lastYield = performance.now()
            }
        }
    }
    read(buffer)
}

// ── Data ────────────────────────────────────────────────────────────────────

export type RowKind = 'instance' | 'content' | 'subcontent'
/** Kinds of rows the backend gives. A file is a place where a content is. */
export type ServerRowKind = RowKind | 'file'

export interface InstanceRows { ids: number[], offsets: number[], contentIds: number[] }
export interface ContentRows { ids: number[], hashes: string[] }
/** `boxes`: x0, y0, x1, y1 in 1/10000 of the image. */
export interface SubcontentRows { ids: number[], parentIds: number[], boxes: number[][], polygons: any[], infos: any[] }
export interface FileRows { ids: number[], folderIds: number[], contentIds: number[], names: string[], createdAt: (number | null)[] }
export interface RowsOf { instance: InstanceRows, content: ContentRows, subcontent: SubcontentRows, file: FileRows }

/** The structure of a project. In a delta, each part that is there replaces the whole part. */
export interface StateParts {
    fileSources?: FileSource[]
    folders?: Folder[]
    propertyGroups?: PropertyGroup[]
    properties?: Property[]
    tagLists?: { id: number, name: string | null }[]
    tags?: { id: number, listId: number, value: string, parents: number[], color: number }[]
}

export type Delta = { reset: true } | (StateParts & {
    reset: false
    sequence: number
    rows: Partial<RowsOf>
    deleted: { instance?: number[], content?: number[], file?: number[] }
    values: PropertyValues[]
})

/** Types the front has no way to show yet: their properties are left out. */
const UNSUPPORTED_TYPES = new Set(['weighted_multi_tags', 'zones'])

function stateParts(data: any): StateParts {
    const parts: StateParts = {}
    if (data.file_sources) parts.fileSources = keysToCamel(data.file_sources)
    if (data.folders) parts.folders = keysToCamel(data.folders)
    if (data.property_groups) parts.propertyGroups = keysToCamel(data.property_groups)
    if (data.tag_lists) parts.tagLists = keysToCamel(data.tag_lists)
    if (data.tags) parts.tags = keysToCamel(data.tags)
    if (data.properties) {
        parts.properties = (data.properties as any[]).filter(p => !UNSUPPORTED_TYPES.has(p.dtype)).map(p => ({
            id: p.id, name: p.name, type: p.dtype as PropertyType, mode: p.mode, writer: p.writer,
            systemKey: p.writer === 'system' ? p.name : undefined,
            tagListId: p.tag_list_id, propertyGroupId: p.property_group_id ?? undefined,
        }))
    }
    return parts
}

export async function apiGetState(): Promise<StateParts & { sequence: number }> {
    const res = await projectApi.get('/state')
    return { ...stateParts(res.data), sequence: res.data.sequence }
}

export async function apiGetDelta(since: number): Promise<Delta> {
    const { data } = await projectApi.get('/delta', { params: { since } })
    if (data.reset) return { reset: true }
    const rows: any = {}
    for (const kind in data.rows) rows[kind] = shallowCamel(data.rows[kind])
    return {
        ...stateParts(data), reset: false, sequence: data.sequence, rows, deleted: data.deleted,
        values: (data.values as any[]).map(shallowCamel),
    }
}

/** Every row of a kind. */
export function apiStreamRows<K extends ServerRowKind>(kind: K, onCount: (count: number) => void, onPart: (rows: RowsOf[K]) => void) {
    return streamNdjson<{ count: number }, RowsOf[K]>(`/rows/${kind}`, h => onCount(h.count), onPart)
}

/** Every cell of a property, by row of its mode. */
export function apiStreamColumn(propertyId: number, onCount: (count: number) => void, onPart: (part: { ids: number[], values: any[] }) => void) {
    return streamNdjson<{ count: number }, { ids: number[], values: any[] }>(`/columns/${propertyId}`, h => onCount(h.count), onPart)
}

/** Some cells. `ids` are rows of the mode of the properties; a cell with no value is left out. */
export async function apiGetValues(ids: number[], propertyIds: number[]): Promise<PropertyValues[]> {
    const res = await projectApi.post('/values', { ids, property_ids: propertyIds })
    return (res.data as any[]).map(shallowCamel)
}

/** The one write of the data. */
export async function apiCommit(commit: Commit): Promise<CommitResult> {
    const body: any = {}
    if (commit.propertyGroups?.length) body.property_groups = commit.propertyGroups.map(g => ({ id: g.id, name: g.name }))
    if (commit.properties?.length) {
        body.properties = commit.properties.map(p => p.id < 0
            ? { id: p.id, name: p.name, dtype: p.type, mode: p.mode, property_group_id: p.propertyGroupId ?? null }
            : { id: p.id, ...(p.name !== undefined && { name: p.name }), ...(p.propertyGroupId !== undefined && { property_group_id: p.propertyGroupId }) })
    }
    if (commit.tags?.length) {
        body.tags = commit.tags.map(t => ({
            id: t.id, ...(t.id < 0 && { property_id: t.propertyId }), ...(t.value !== undefined && { value: t.value }),
            ...(t.parents !== undefined && { parents: t.parents }), ...(t.color !== undefined && { color: t.color }),
        }))
    }
    if (commit.instances?.length) body.instances = commit.instances
    if (commit.values?.length) body.values = keysToSnake(commit.values)
    if (commit.addTags?.length) body.add_tags = keysToSnake(commit.addTags)
    if (commit.removeTags?.length) body.remove_tags = keysToSnake(commit.removeTags)
    if (commit.mergeTags?.length) body.merge_tags = commit.mergeTags
    if (commit.delete) body.delete = commit.delete
    if (commit.restore) body.restore = commit.restore
    const { data } = await projectApi.post('/commit', body)
    return { commitId: data.commit_id, sequence: data.sequence, ids: data.ids }
}

export async function apiUndo() {
    await projectApi.post('/undo')
}

export async function apiRedo() {
    await projectApi.post('/redo')
}

export async function apiGetHistory() {
    const res = await projectApi.get('/history')
    return res.data as CommitHistory
}

/** The commits of everyone, newest first. */
export async function apiGetCommits(limit = 500, before?: number): Promise<CommitInfo[]> {
    const res = await projectApi.get('/commits', { params: { limit, before } })
    return keysToCamel(res.data)
}

export async function apiSetCommitActive(id: number, active: boolean) {
    await projectApi.post('/commits/active', { id, active })
}

export async function apiGetSourceStatus(id: number): Promise<FileSourceStatus> {
    const res = await projectApi.get(`/sources/${id}`)
    return keysToCamel(res.data)
}

// ── Jobs ────────────────────────────────────────────────────────────────────

const JOB_POLL_MS = 400
const JOB_WAIT_MS = 30_000

export class JobError extends Error {
    constructor(public job: Job) {
        super(job.error?.message ?? job.status)
        this.name = job.error?.name ?? 'JobError'
    }
    get cancelled() { return this.job.status === 'cancelled' }
}

export async function apiGetActions(): Promise<ActionFunctions> {
    const res = await projectApi.get('/panel')
    return Object.fromEntries((res.data as any[]).map(a => [a.id, keysToCamel(a)]))
}

export async function apiGetJobs(): Promise<Job[]> {
    const res = await projectApi.get('/jobs')
    return keysToCamel(res.data)
}

// ids hold a '#'
const jobPath = (id: string) => '/jobs/' + encodeURIComponent(id)

async function getJob(id: string): Promise<Job> {
    return keysToCamel((await projectApi.get(jobPath(id))).data)
}

export async function apiStopJob(id: string) {
    await projectApi.post(jobPath(id) + '/stop')
}

export async function apiDismissJob(id: string) {
    await projectApi.delete(jobPath(id))
}

export async function apiDismissFinishedJobs() {
    await projectApi.delete('/jobs')
}

function jobBody(req: ExecuteActionPayload, waitMs: number) {
    const { instanceIds, contentIds, subcontentIds, groupName, uiInputs } = req.context
    // the names of the inputs are those of the action: they go as they are
    return {
        action: req.function, wait_ms: waitMs,
        context: { instance_ids: instanceIds, content_ids: contentIds, subcontent_ids: subcontentIds, group_name: groupName, ui_inputs: uiInputs ?? {} },
    }
}

/** Start an action without waiting for it: it is followed in the list of jobs. */
export async function apiStartAction(id: string, uiInputs: Record<string, any> = {}): Promise<Job> {
    const res = await projectApi.post('/jobs', jobBody({ function: id, context: { uiInputs } }, 0))
    return keysToCamel(res.data.job)
}

export interface RunOptions {
    /** Called with the job once started, then at each look. */
    onJob?: (job: Job) => void
    signal?: AbortSignal
}

/** Start an action and wait for its end. Throws a `JobError` when it failed or was stopped. */
async function runJob(req: ExecuteActionPayload, waitMs: number, opts: RunOptions = {}): Promise<{ job: Job, result: any }> {
    const res = await projectApi.post('/jobs', jobBody(req, waitMs), { signal: opts.signal })
    let job: Job = keysToCamel(res.data.job)
    opts.onJob?.(job)
    while (isJobActive(job)) {
        await sleep(JOB_POLL_MS)
        opts.signal?.throwIfAborted()
        job = await getJob(job.id)
        opts.onJob?.(job)
    }
    if (job.status !== 'done') throw new JobError(job)
    return { job, result: res.data.result }
}

export async function apiRunAction(req: ExecuteActionPayload, opts?: RunOptions): Promise<{ job: Job, result: ActionResult }> {
    const run = await runJob(req, JOB_WAIT_MS, opts)
    let raw = run.result
    if (!raw && run.job.resultKind) {
        raw = (await projectApi.get(jobPath(run.job.id) + '/result')).data
    }
    return { job: run.job, result: toResult(raw) }
}

function toResult(raw: any): ActionResult {
    if (!raw) return { kind: 'done', message: null, name: null }
    const result = shallowCamel(raw)
    if (result.kind === 'clusters') {
        result.groups = result.groups.map((g: any) => ({ ...shallowCamel(g), scores: g.scores && shallowCamel(g.scores), score: g.score && shallowCamel(g.score) }))
    }
    if (result.kind === 'ranking' && result.scores) result.scores = shallowCamel(result.scores)
    return result
}

/** The groups of images of a result: its clusters, or the one group of a search. */
export function resultGroups(result: ActionResult | undefined): GroupResult[] {
    if (result?.kind === 'clusters') return result.groups
    if (result?.kind === 'ranking') {
        const ids = result.level === 'content' ? { contentIds: result.ids } : { ids: result.ids }
        return [{ ...ids, scores: result.scores ?? undefined, name: result.name ?? undefined }]
    }
    return []
}

/** A count (`count.*`). */
async function runCount(action: string, uiInputs: Record<string, any> = {}): Promise<any> {
    const { result } = await apiRunAction({ function: action, context: { uiInputs } })
    return result.kind === 'counts' ? result.values : null
}

export type TagCount = { propertyId: number, tagId: number, count: number }

/** The rows holding each tag, of every property or of one. */
export async function apiGetTagCounts(propertyId?: number): Promise<TagCount[]> {
    return keysToCamel(await runCount('count.tags', propertyId !== undefined ? { property_id: propertyId } : {}))
}

/** Rows of the kind in each folder and its subfolders. */
export function apiGetFolderCounts(level: RowKind): Promise<Record<string, number>> {
    return runCount('count.folders', { level })
}

export interface RowCounts { instances: number, contents: number, subcontents: number, files: number, contentsWithInstance: number }

export async function apiGetRowCounts(): Promise<RowCounts> {
    return keysToCamel(await runCount('count.rows'))
}

export function apiGetImageStats(): Promise<ImageStats> {
    return runCount('count.images')
}

/** `types`: the vectors of each type. */
export function apiGetVectorStats(): Promise<{ contents: number, types: Record<number, number> }> {
    return runCount('count.vectors')
}

// ── Import and export ───────────────────────────────────────────────────────

export async function apiUploadCsv(file: File): Promise<Upload> {
    const form = new FormData()
    form.append('file', file)
    const res = await projectApi.post('/uploads', form, { headers: { 'Content-Type': 'multipart/form-data' } })
    return keysToCamel(res.data)
}

/** The options of a CSV import. */
export interface CsvImport {
    uploadId: string
    relative: boolean
    ignoreEmpty: boolean
    exclude: number[]
    properties: Record<number, { id: number, name: string, dtype: string, mode: string }>
}

const csvInputs = (o: CsvImport) => ({
    upload_id: o.uploadId, relative: o.relative, ignore_empty: o.ignoreEmpty, exclude: o.exclude, properties: o.properties,
})

export async function apiCheckCsv(options: CsvImport): Promise<ImportCheck> {
    const { result } = await apiRunAction({ function: 'import.check', context: { uiInputs: csvInputs(options) } })
    return keysToCamel((result as any).value)
}

export function apiImportCsv(options: CsvImport): Promise<Job> {
    return apiStartAction('import.csv', csvInputs(options))
}

export async function apiImportTags(uploadId: string, propertyId: number) {
    await apiRunAction({ function: 'import.tags', context: { uiInputs: { upload_id: uploadId, property_id: propertyId } } })
}

export interface ExportOptions {
    name?: string
    level: 'instance' | 'content'
    ids?: number[]
    properties?: number[]
    copyImages: boolean
    key: string
    contentIdColumn: boolean
}

export async function apiExport(o: ExportOptions) {
    const { result } = await apiRunAction({
        function: 'export.data', context: {
            uiInputs: {
                name: o.name || null, level: o.level, ids: o.ids ?? null, properties: o.properties ?? null,
                copy_images: o.copyImages, key: o.key, content_id_column: o.contentIdColumn, reveal: true,
            }
        }
    })
    return result
}

// ── Images, vectors, maps ───────────────────────────────────────────────────

export async function apiGetImageTypes(): Promise<ImageType[]> {
    const res = await projectApi.get('/image_types')
    return keysToCamel(res.data)
}

export async function apiAddImageType(type: Omit<ImageType, 'id' | 'imageCount'>): Promise<ImageType> {
    const res = await projectApi.post('/image_types', keysToSnake(type))
    return keysToCamel(res.data)
}

export async function apiUpdateImageType(id: number, name: string, atImport: boolean) {
    await projectApi.put(`/image_types/${id}`, { name, at_import: atImport })
}

export async function apiDeleteImageType(id: number) {
    await projectApi.delete(`/image_types/${id}`)
}

/** Many small images in one answer; a content without its small images is left out.
 *  16 px: raw RGB. 64 px: WebP. 256 px: JPEG. */
export async function apiGetSmallImages(size: 16 | 64 | 256, contentIds: number[], signal?: AbortSignal): Promise<{ ids: Int32Array, images: Uint8Array[] }> {
    const res = await projectApi.post(`/small_images/${size}`, { ids: contentIds }, { responseType: 'arraybuffer', signal })
    const buffer = res.data as ArrayBuffer
    const n = new Int32Array(buffer, 0, 1)[0]
    const ids = new Int32Array(buffer, 4, n)
    const lengths = new Int32Array(buffer, 4 + 4 * n, n)
    const images: Uint8Array[] = []
    let at = 4 + 8 * n
    for (const length of lengths) {
        images.push(new Uint8Array(buffer, at, length))
        at += length
    }
    return { ids, images }
}

export async function apiGetVectorTypes(): Promise<{ vectorTypes: VectorType[], defaultVectorId: number | null }> {
    const res = await projectApi.get('/vector_types')
    return {
        // the keys of `params` are the plugin's
        vectorTypes: (res.data.vector_types as any[]).map(shallowCamel),
        defaultVectorId: res.data.default_vector_id,
    }
}

export async function apiDeleteVectorType(id: number) {
    await projectApi.delete(`/vector_types/${id}`)
}

export async function apiListMaps(): Promise<PointMap[]> {
    const res = await projectApi.get('/maps')
    return (res.data as any[]).map(shallowCamel)
}

/** The points of a map, as [content id, x, y, ...]. */
export async function apiGetMapPoints(mapId: number): Promise<number[]> {
    const res = await projectApi.get(`/maps/${mapId}/points`, { responseType: 'arraybuffer' })
    const buffer = res.data as ArrayBuffer
    const n = buffer.byteLength / 12
    const ids = new Int32Array(buffer, 0, n), x = new Float32Array(buffer, 4 * n, n), y = new Float32Array(buffer, 8 * n, n)
    const points = new Array<number>(3 * n)
    for (let i = 0; i < n; i++) {
        points[3 * i] = ids[i]
        points[3 * i + 1] = x[i]
        points[3 * i + 2] = y[i]
    }
    return points
}

export async function apiDeleteMap(mapId: number) {
    await projectApi.delete(`/maps/${mapId}`)
}

/** The similarity tree of images. `key` names it for `apiGetDendroScore`. */
export async function apiGetDendroTree(vectorTypeId: number, contentIds: Int32Array, force: boolean, opts: RunOptions & {
    onDownload?: (fraction: number | null) => void
} = {}): Promise<{ data: ArrayBuffer, key: number }> {
    const { job } = await runJob({
        function: 'dendro.tree',
        context: { uiInputs: { vector_type_id: vectorTypeId, content_ids: Array.from(contentIds), force } },
    }, 0, opts)
    const res = await projectApi.get(jobPath(job.id) + '/result', {
        responseType: 'arraybuffer', signal: opts.signal,
        onDownloadProgress: e => opts.onDownload?.(e.total ? e.loaded / e.total : null),
    })
    return { data: res.data as ArrayBuffer, key: Number(res.headers['x-dendro-key']) }
}

// Concept score of every image of tree `key`, by order position. pos, neg: [start, end) order runs.
export async function apiGetDendroScore(key: number, pos: [number, number][], neg: [number, number][]) {
    const res = await projectApi.post('/dendro/score', { key, pos, neg }, { responseType: 'arraybuffer' })
    return new Float32Array(res.data as ArrayBuffer)
}

// ── Plugins ─────────────────────────────────────────────────────────────────

export async function apiGetPluginsInfo(): Promise<PluginDescription[]> {
    const res = await projectApi.get('/plugins_info')
    return keysToCamel(res.data)
}

export async function apiStopPlugin(name: string): Promise<PluginDescription[]> {
    const res = await projectApi.post('/plugin/stop', { name })
    return keysToCamel(res.data)
}

export async function apiStartPlugin(name: string): Promise<PluginDescription[]> {
    const res = await projectApi.post('/plugin/start', { name })
    return keysToCamel(res.data)
}

export async function apiSetPluginParams(plugin: string, params: any): Promise<PluginDescription[]> {
    const res = await projectApi.post('/plugin_params', { plugin, params })
    return keysToCamel(res.data)
}

// ── What a user keeps in the project ────────────────────────────────────────

export async function apiGetUIData(): Promise<Record<string, any>> {
    const res = await projectApi.get('/ui_data')
    return res.data
}

/** Keep some values; null forgets a key. */
export async function apiSetUIData(data: Record<string, any>) {
    await projectApi.post('/ui_data', data)
}

export async function apiGetAllTabs(): Promise<TabData[]> {
    const res = await projectApi.get('/tabs')
    return res.data
}

/** Create a tab, or replace its state. */
export async function apiSetTab(id: string, state: TabState) {
    await projectApi.put(`/tabs/${id}`, state)
}

export async function apiSetTabSelection(id: string, selection: number[] | null) {
    await projectApi.put(`/tabs/${id}/selection`, selection, { headers: { 'Content-Type': 'application/json' } })
}

export async function apiDeleteTab(id: string) {
    await projectApi.delete(`/tabs/${id}`)
}
