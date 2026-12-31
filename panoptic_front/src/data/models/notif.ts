import { ActionContext, ExecuteActionPayload } from "./plugin"

export enum NotifType {
    DEBUG = 'debug',
    INFO = 'info',
    WARNING = 'warning',
    ERROR = 'error'
}

export interface NotifFunction extends ExecuteActionPayload {
    message: string
    context: ActionContext
}

export interface ApiRequestDescription {
    method: string,
    baseURL: string,
    url: string,
    data: any
}

export interface Notif {
    type?: NotifType

    id?: number
    createdAt?: Date
    receivedAt?: Date
    name?: string
    message?: string
    data?: any

    functions?: NotifFunction[]

    read?: boolean
    unexpected?: boolean
    traceback?: string[]

    request?: ApiRequestDescription
}

/** An uploaded CSV (`POST /uploads`). A column is known by its place in the file. */
export interface Upload {
    uploadId: string
    /** What names a row: its first column. */
    key: 'id' | 'path' | 'content_id'
    columns: Record<number, CsvColumn>
    errors: Record<number, string>
    /** read-only columns, not imported: place -> name */
    ignored: Record<number, string>
}

/** Where a column goes. A negative id is a new property. */
export interface CsvColumn {
    id: number
    name: string
    dtype: string
    mode: string
}

/** What the import would change. */
export interface ImportPreview {
    updated: number
    created: number
    /** Images added to the new instances after their first (rows repeating a new id) */
    attached: number
    written: number
    cleared: number
    failed: number
    /** [row, column name] */
    conflicts: [number, string][]
}

export interface ImportCheck {
    /** [row, key, reason] */
    missingRows: [number, string, string][]
    preview?: ImportPreview
}
