import { ScoreInterval } from "./tab"

/** A size of large image the project keeps. */
export interface ImageType {
    id: number
    name: string
    format: string
    maxWidth: number | null
    maxHeight: number | null
    atImport: boolean
    imageCount?: number
}

/** How many contents there are, how many have their small images, and the large images of each type. */
export interface ImageStats {
    contents: number
    small: number
    types: Record<number, number>
}

export interface UiState {
    activeTab?: string
    lang?: string
    similarityIntervals: { [key: string]: ScoreInterval },
    similarityImageSize: number
}

export interface ProjectRef {
    id: string
    name: string
    folder: string
    loaded: boolean
    // its folder cannot be read
    missing: boolean
    excludedPlugins: string[]
}

export interface User {
    id: string
    name: string
}

export interface UserState extends User {
    connectedTo?: string
}

export interface ConnectionState {
    connectionId: string
    user: UserState
    connectedProject?: string
    // asked for, still opening on the backend
    loadingProject?: string
}

export type ProgressStepStatus = 'pending' | 'running' | 'done' | 'skipped' | 'failed'

// One step of a project open or close (backend), or of the front's own loading
export interface ProgressStep {
    key: string
    status: ProgressStepStatus
    // plain text, e.g. the name of a plugin
    detail?: string | null
    fraction?: number | null
    // duration once finished; time spent so far while running
    ms?: number | null
}

// Pushed by the socket (project_progress) while a project opens or closes
export interface ProjectProgress {
    projectId: string
    name?: string | null
    kind: 'open' | 'close'
    status: 'running' | 'done' | 'failed'
    error?: string | null
    ms: number
    steps: ProgressStep[]
}
