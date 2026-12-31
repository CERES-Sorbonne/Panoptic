import { ActionContext, ContentToInstances, GroupResult } from "@/data/models"
import { RowKind, RowStore, rowSource } from "@/data/stores/columnStore"
import { convertScoreListToGroupScoreList, getTmpId } from "@/utils/utils"
import { buildGroup } from "./builders"
import { ClusterParam, Group, GroupType } from "./types"

/**
 * The action context of rows of one kind: instances, contents or subcontents (the backend
 * finds the contents of the others). `rowKind` stays in the front: it tells which store the result ids belong to.
 */
export function levelContext(kind: RowKind, ids: number[], base: ActionContext = {}): ActionContext {
    if (kind === 'content') return { ...base, rowKind: kind, instanceIds: [], contentIds: ids, subcontentIds: undefined }
    if (kind === 'subcontent') return { ...base, rowKind: kind, instanceIds: [], contentIds: undefined, subcontentIds: ids }
    return { ...base, rowKind: 'instance', instanceIds: ids, contentIds: undefined, subcontentIds: undefined }
}

/** The row ids a context was built on, at its level. */
export function contextIds(ctx: ActionContext): number[] {
    const kind = ctx.rowKind ?? 'instance'
    return (kind === 'content' ? ctx.contentIds : kind === 'subcontent' ? ctx.subcontentIds : ctx.instanceIds) ?? []
}

function _idsToSlots(col: RowStore, ids: number[]): number[] {
    const slots: number[] = []
    for (const id of ids) {
        const s = col.slotMap.get(id)
        if (s !== undefined) slots.push(s)
    }
    return slots
}

export function convertClusterGroupResult(groups: GroupResult[], ctx: ActionContext, funcInfo?: { function: string, inputs: ClusterParam[] }) {
    // Results by content map back to the context's rows showing it. A subcontent also answers
    // to the content it is in, so the parts of one image land in the same group.
    const col = rowSource(ctx.rowKind ?? 'instance').rows
    const contentIndex: ContentToInstances = {}
    for (const id of contextIds(ctx)) {
        const slot = col.slotMap.get(id)
        if (slot === undefined) continue
        for (const c of [col.contentOf(slot), col.parentOf(slot)]) {
            if (c !== null) (contentIndex[c] ??= []).push(id)
        }
    }

    return groups.map((group) => {
        const ids: number[] = []
        if (group.ids) {
            ids.push(...group.ids)
        } else {
            group.contentIds?.forEach(c => contentIndex[c]?.forEach(id => ids.push(id)))
        }
        const res = buildGroup(getTmpId(), _idsToSlots(col, ids), GroupType.Cluster)
        res.meta.score = Math.round(group.score?.value ?? undefined)
        if (funcInfo) {
            res.meta.clusterFunction = funcInfo.function
            res.meta.clusterInputs = funcInfo.inputs
        }
        res.name = group.name
        res.isContentGroup = group.ids ? false : true
        res.score = group.score
        res.scores = convertScoreListToGroupScoreList(group, contentIndex)
        return res
    })
}

export function convertSearchGroupResult(groups: GroupResult[], kind: RowKind = 'instance') {
    const col = rowSource(kind).rows

    return groups.map((group) => {
        const contentIndex: ContentToInstances = {}
        const ids: number[] = []
        if (group.ids) {
            ids.push(...group.ids)
        } else {
            for (const c of (group.contentIds ?? [])) {
                const instanceIds = col.getInstancesByContent(c)
                contentIndex[c] = instanceIds
                ids.push(...instanceIds)
            }
        }
        const res = buildGroup(0, _idsToSlots(col, ids), GroupType.Cluster)
        res.meta.score = Math.round(group.score?.value)
        res.name = group.name
        res.isContentGroup = !group.ids
        res.score = group.score
        res.scores = convertScoreListToGroupScoreList(group, contentIndex)
        return res
    })
}

export function sortGroupByScore(group: Group, kind: RowKind = 'instance') {
    const col = rowSource(kind).rows
    const ids = col.instanceIds()
    const dir = group.scores.maxIsBest ? -1 : 1
    group.slots.sort((s1, s2) => {
        return (group.scores.valueIndex[ids[s1]] - group.scores.valueIndex[ids[s2]]) * dir
    })
    return group
}
