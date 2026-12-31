import { Property, PropertyGroup, PropertyValues } from "./property"
import { Tag } from "./tag"

type New<T> = Partial<T> & { id: number }

export type CommitPart = 'instances' | 'contents' | 'properties' | 'property_groups' | 'tags' | 'tag_lists'
    | 'files' | 'folders' | 'sources'

/**
 * A change of the user (`POST /commit`). A negative id is a new object, usable in the whole
 * commit; a null value clears a cell.
 */
export interface Commit {
    propertyGroups?: New<PropertyGroup>[]
    properties?: New<Property>[]
    tags?: New<Tag>[]
    instances?: { id: number, contents: number[] }[]
    values?: PropertyValues[]
    /** The same tags for every row, on top of (or out of) what each one has. */
    addTags?: { propertyId: number, ids: number[], tags: number[] }[]
    removeTags?: { propertyId: number, ids: number[], tags: number[] }[]
    /** Alone in its commit: the others become the first. */
    mergeTags?: number[]
    delete?: Partial<Record<CommitPart, number[] | 'all'>>
    restore?: Partial<Record<CommitPart, number[]>>
}

export interface CommitResult {
    commitId: number | null
    sequence: number
    /** The real id of each new object, by part then by the negative id it had. */
    ids: Partial<Record<string, Record<number, number>>>
}

/** A commit of the project, whoever made it. */
export interface CommitInfo {
    id: number
    author: string | null
    source: string        // 'user', 'import', 'system' or a plugin
    timestamp: number     // unix ms
    groupId: number
    active: boolean       // false: switched off (undone)
    switchable: boolean   // false: compacted, it cannot be switched anymore
}

/** One change the user can undo or redo. */
export interface UndoEntry {
    id: number
    source: string
    timestamp: number
    changes: number
}

/** What the user can undo and redo, the next one last. Kept in memory by the backend. */
export interface CommitHistory {
    undo: UndoEntry[]
    redo: UndoEntry[]
}
