import { deletedID, Folder, FolderIndex, Tag, TagIndex } from "@/data/models"

export function buildFolderNodes(folders: Array<Folder>) {
    let res = {} as FolderIndex
    folders.forEach(f => {
        f.children = []
        res[f.id] = f
    })

    let parentMap = {} as { [key: number]: Array<Folder> }
    folders.forEach(f => {
        if (!f.parent) {
            return
        }
        if (parentMap[f.parent] == undefined) {
            parentMap[f.parent] = []
        }
        parentMap[f.parent].push(f)
    })
    Object.keys(parentMap).forEach((parentId: any) => {
        if (parentId == undefined) {
            return
        }
        // A folder whose parent is not here is not reachable from a root: leave it out.
        const parent = res[parentId]
        if (!parent) return
        parentMap[parentId].forEach(f => {
            parent.children.push(f)
        })
    })
    // Only keep folders reachable from a root: a folder whose parent is missing, or a loop
    // with no root, must not stay in the index and be picked up by searches or "expand all".
    const reachable = new Set<number>()
    const visit = (f: Folder) => {
        if (reachable.has(f.id)) return
        reachable.add(f.id)
        f.children.forEach(visit)
    }
    Object.values(res).forEach(f => { if (f.parent == null) visit(f) })
    for (const id of Object.keys(res).map(Number)) {
        if (!reachable.has(id)) delete res[id]
    }
    return res
}

// The backend stores `tag.parents` verbatim: it never validates the hierarchy, so the raw
// edge set may contain cycles (two users concurrently making A a parent of B and B a parent
// of A), self-edges and dangling ids. Resolving that is the frontend's job, and it has to be
// *deterministic*: every client must derive the same tree from the same edge set, whatever
// order the tags arrived in. So we sort the edges (child id, then parent id) and add them
// greedily, skipping any edge that would close a loop. The skipped edges are kept in
// `ignoredParents` — `parents` stays the untouched source of truth, so the user can still
// remove a dropped edge, and it is what gets sent back on the next commit.
export function buildTagTree(tags: TagIndex) {
    const ids = Object.keys(tags).map(Number).filter(id => tags[id]?.id !== deletedID)
    ids.sort((a, b) => a - b)

    for (const id of ids) {
        const tag = tags[id]
        tag.children = []
        tag.effectiveParents = []
        tag.ignoredParents = []
    }

    // Is `from` reachable from `target` by walking accepted parent edges? Only ever called on
    // the already-acyclic accepted graph, so no visited set is needed to terminate — but the
    // graph is a DAG, not a tree, so we keep one to avoid re-walking shared ancestors.
    const reaches = (from: number, target: number) => {
        const stack = [from]
        const seen = new Set<number>()
        while (stack.length) {
            const cur = stack.pop()
            if (cur === target) return true
            if (seen.has(cur)) continue
            seen.add(cur)
            const parents = tags[cur]?.effectiveParents
            if (parents) stack.push(...parents)
        }
        return false
    }

    for (const id of ids) {
        const tag = tags[id]
        const parents = [...new Set(tag.parents)].sort((a, b) => a - b)
        for (const parentId of parents) {
            // Drop self-edges, the legacy 0 root, and ids pointing at nothing (a tag deleted
            // by another user, or an unresolved negative placeholder).
            if (parentId === id || parentId <= 0) continue
            const parent = tags[parentId]
            if (!parent || parent.id === deletedID) continue

            if (reaches(parentId, id)) {
                tag.ignoredParents.push(parentId)
                continue
            }
            tag.effectiveParents.push(parentId)
            parent.children.push(id)
        }
    }
}

// Would linking `childId` under `parentId` close a loop in the currently accepted tree?
// Lets the UI refuse the edge up front instead of committing one that buildTagTree would
// silently ignore afterwards.
export function wouldCreateTagCycle(tags: TagIndex, childId: number, parentId: number) {
    if (childId === parentId) return true
    // Walking `children` (the accepted edges) rather than the cached `allChildren` keeps this
    // usable on any index, including one buildTagTree has just rebuilt.
    const stack = [childId]
    const seen = new Set<number>()
    while (stack.length) {
        const cur = stack.pop()
        if (cur === parentId) return true
        if (seen.has(cur)) continue
        seen.add(cur)
        const children = tags[cur]?.children
        if (children) stack.push(...children)
    }
    return false
}
// The other live tag of `tag`'s property already named `value`, if any: renaming `tag` to that
// name would duplicate it, so the UI offers to merge into it instead.
export function findSameNameTag(tags: TagIndex, tag: Tag, value: string): Tag | undefined {
    for (const id in tags) {
        const t = tags[id]
        if (t.id !== tag.id && !t.deleted && t.id !== deletedID && t.propertyId === tag.propertyId && t.value === value) return t
    }
}
