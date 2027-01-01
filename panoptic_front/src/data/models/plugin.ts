import { Notif } from "./notif"
import { ProgressStep } from "./project"
import { Score, ScoreList } from "./vector"

export interface ParamDescription {
    id?: string
    name: string
    label?: string
    description?: string | null
    type: string
    defaultValue: any
    possibleValues?: any
    // shown only when each named param has one of the values
    visibleIf?: { param: string, values: any[] }[] | null
}

export interface FunctionDescription {
    id: string
    name: string
    label?: string
    description?: string | null
    params: ParamDescription[]
    hooks: string[]
    // Its plugin, null for an action of the backend (sent by `/panel` only).
    owner?: string | null
    // Kinds of result it returns, empty when not declared.
    results?: string[]
}

export interface PluginBaseParamsDescription {
    description: string
    params: ParamDescription[]
}

export interface PluginDescription {
    name: string
    description: string
    path: string
    baseParams: PluginBaseParamsDescription
    registeredFunctions: FunctionDescription[]
    // False when the plugin is enabled for the project but stopped or failed to load
    running: boolean
}

export enum PluginType {
    PIP = "pip",
    GIT = "git",
    LOCAL = "path"
}

/** An installed plugin. */
export interface PluginKey {
    name: string
    kind: PluginType
    /** Where it comes from: a pip name, a git address, a folder. */
    location: string
    /** Where it is on the server. */
    folder?: string
}

export type PluginAddPayload = Pick<PluginKey, 'name' | 'kind' | 'location'>

export interface ActionFunctions {
    [id: string]: FunctionDescription
}

export interface ActionContext {
    instanceIds?: number[]
    /** The backend fills them when absent: the parents of the subcontents, the covers of the instances. */
    contentIds?: number[]
    subcontentIds?: number[]
    /** front only: the level the ids above were taken from (default instance) */
    rowKind?: 'instance' | 'content' | 'subcontent'
    groupName?: string
    uiInputs?: { [key: string]: any }
}

export interface ExecuteActionPayload {
    function: string
    context: ActionContext
}

export interface GroupResult {
    ids?: number[]
    contentIds?: number[]
    scores?: ScoreList

    score?: Score
    name?: string
}

/** What an action gave back, by `kind` (backend `core/actions/results.py`). */
export type ActionResult =
    | { kind: 'clusters', groups: GroupResult[], level: ResultLevel }
    | { kind: 'ranking', ids: number[], scores: ScoreList | null, level: ResultLevel, name: string | null }
    | { kind: 'map_created', mapId: number }
    | { kind: 'vector_type_created', vectorTypeId: number }
    | { kind: 'exported', path: string, missingImages: number }
    | { kind: 'counts', values: any }
    | { kind: 'maintenance', count: number, reload: boolean, details: Record<string, any> }
    | { kind: 'started', jobId: string }
    | { kind: 'done', message: string | null, name: string | null }
    | { kind: 'value', value: any }

export type ResultLevel = 'content' | 'instance' | 'subcontent'

export type JobStatus = 'queued' | 'running' | 'stopping' | 'done' | 'failed' | 'cancelled'

/** Something the backend does or did: an action, an import, a task of a plugin. */
export interface Job {
    id: string
    action: string | null
    key: string
    name: string
    /** Its plugin, null for the backend. */
    owner: string | null
    userId: string | null
    status: JobStatus
    stoppable: boolean
    listed: boolean
    step: string | null
    detail: string | null
    done: number
    failed: number
    total: number
    workers: number | null
    /** The vector type it computes vectors for. */
    vectorTypeId: number | null
    /** The source an import reads or a deletion removes. `id`: the source `root` is in, null until a new one is made. */
    source: { id: number | null, dtype: string, root: string } | null
    etaSeconds: number | null
    steps: ProgressStep[]
    startedAt: number | null
    endedAt: number | null
    elapsed: number | null
    error: { name: string, message: string } | null
    notifs: Notif[]
    resultKind: string | null
}

export function isJobActive(job: Job): boolean {
    return job.status === 'queued' || job.status === 'running' || job.status === 'stopping'
}

/** How far a job is, 0 to 100. Null while it does not know how much there is to do. */
export function jobPercent(job: Job): number | null {
    return job.total ? Math.min(100, Math.round((job.done / job.total) * 100)) : null
}
