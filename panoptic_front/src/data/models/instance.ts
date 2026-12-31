export const deletedID = -999999999
export const deletedName = 'Deleted'

// Thin runtime object — only what's needed for display/identity.
// Everything else lives in the column store.
export interface Instance {
    id: number
    imageUrl: string   // base URL — append ?size=N for a specific thumbnail size
    dist?: number      // similarity score, set by search/recommend paths
    rowKind?: 'instance' | 'content' | 'subcontent'   // what `id` is an id of
}

export interface InstanceIndex {
    [id: number]: Instance
}

export type ContentToInstances = { [contentId: number]: number[] }

export type ContentScores = { [contentId: number]: number }
