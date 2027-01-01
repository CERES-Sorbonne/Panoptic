export interface FileSource {
    id: number
    dtype: string
    name: string | null
    rootUrl: string | null
}

/** The state of a source: `GET /sources/{id}`. */
export interface FileSourceStatus {
    /** its files that are no longer there */
    missing: number[]
    /** null: never read again since its import. `error`: 'stopped' when the user stopped it */
    lastScan: { finishedAt: number | null, error: string | null } | null
    [key: string]: any
}

export interface FileSourceIndex {
    [id: number]: FileSource
}

export interface SourceNode {
    id: number
    name: string
    type: 'file_source'
    children: Folder[]
}

export interface FolderNode {
    id: number
    name: string
    type: 'folder'
    children: Folder[]
}

export type RootNode = SourceNode | FolderNode

export interface Folder {
    id: number
    name: string
    path: string
    parent: number
    sourceId?: number // file source this folder belongs to
    children: Array<Folder>
    show?: boolean // frontend variable to know if exanded in view or not
    selected?: boolean // frontend variable for smart folder filter
    count?: number
}

export interface FolderIndex {
    [id: number]: Folder
}

export interface DirInfo {
    path: string,
    name: string,
    images?: number
    images_url?: string,
    isProject: boolean
}

export interface FileInfo {
    path: string,
    name: string
}
