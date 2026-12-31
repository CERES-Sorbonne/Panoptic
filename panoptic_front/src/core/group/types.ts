import type { RowStore } from "@/data/stores/columnStore";
/**
 * Shared Group types. Kept dependency-free (only leaf modules + @/data) so every other
 * group/* module and the GroupManager class import from here, never the reverse — the
 * import graph stays a DAG.
 */
import { DateUnit, GroupScoreList, PropertyValue, Score } from "@/data/models";
import { SortOption } from "../SortManager";
import { PileData, PileSort } from "../piles";
import { GroupValueIndex } from "./valueIndex";
import type { ClusterOverlay } from "./ClusterOverlay";

export enum GroupType {
    All = 'all',
    Selection = 'selection',
    Property = 'property',
    Cluster = 'cluster'
}

export interface GroupState {
    groupBy: number[],
    options: { [groupId: number]: GroupOption },
    // Older shapes, read once by normalizeGroupState and then deleted: `stacked: true` meant
    // cards by hash; `cards` held the card level apart from groupBy.
    stacked?: boolean
    cards?: CardLevel | null
}

// How a card shows its images: one cover image, a mosaic of 3 (one big + two small), or a 3×3
// mosaic of 9.
export type CardView = 'single' | 'mosaic' | 'mosaic-large'

// The card level as the engine applies it: the last level of groupBy when its option has
// `cards`. Derived by GroupManager.cardLevel, not stored.
export interface CardLevel {
    propertyId: number
    sort: PileSort
    // SortDirection value; used by sort 'size'.
    direction: number
    view: CardView
}

export interface Group {
    id: number
    key: any[]
    name?: string
    slots: number[]
    type: GroupType
    subGroupType?: GroupType
    dirty?: boolean

    parent?: Group
    parentIdx?: number
    children: Group[]
    depth: number
    order: number

    // Offsets into GroupTree.orderedIds. Computed lazily with it (GroupResult.ensureOrderedIds),
    // so read them through orderedIds / ensureOrderedIds rather than straight after an edit.
    start: number
    end: number

    score?: Score
    scores?: GroupScoreList

    view: GroupView
    meta: GroupMetaData
    isContentGroup?: boolean
    // Leftover "Unclustered" bucket that receives images from deleted sibling groups.
    isLeftover?: boolean
}

export interface GroupView {
    closed: boolean
}

export interface ClusterParam {
    name: string
    label?: string
    value: any
}

export interface GroupMetaData {
    propertyValues?: PropertyValue[]
    score?: number
    clusterFunction?: string
    clusterInputs?: ClusterParam[]
    // Images this pile owns that the current build cannot show — filtered out, or gone from
    // the bucket because their value changed. Written by ClusterOverlay.resync.
    maskedCount?: number
    // Images the pile shows, its sub-piles included. A pile that has been split carries no
    // slots of its own, so a card reads its count here. Written by ClusterOverlay.resync.
    visibleCount?: number
}

export interface GroupIndex { [key: string]: Group }

export interface GroupTree {
    // The row store the slots index (instance or file rows).
    readonly col: RowStore
    root: Group
    index: GroupIndex
    imageToGroups: Map<number, Set<number>>  // instanceId → Set<leafGroupId>
    valueIndex: GroupValueIndex               // persistent across rebuilds — stable group IDs
    readonly orderedIds: Int32Array           // instance IDs in DFS display order (lazy — see GroupResult)
    cacheStale: boolean
    // Card level overlay (GroupManager.cardLevel), non-destructive. Keyed by leaf group id; empty
    // when there is no card level. Absent leaves render flat.
    pileIndex: Map<number, PileData>
}

export enum GroupSortType {
    Size,
    Property
}

export interface GroupOption extends SortOption {
    type?: GroupSortType
    // How each card shows its images: one cover, or a mosaic of the first few (see MOSAIC_GRID
    // in components/scrollers/types). Missing = single.
    cardView?: CardView
    // Draw this level as cards in its parent's grid: one packed image per group, not a header
    // per group. Applies to the last level of groupBy only; its groups are not built as Group
    // objects but as the piles of result.pileIndex. Sort Size orders the cards by size; sort
    // Property keeps them in the order of their first image.
    cards?: boolean
    stepSize?: number
    stepUnit?: DateUnit
}

export type SelectedImages = { [imageId: number]: boolean }

// ── Host interfaces (cycle-breaking) ────────────────────────────────────────
// Iterators and structural ops depend on these narrow structural contracts, not on the
// concrete GroupManager class, so those modules never import GroupManager.

// Iterators navigate the display order; they read only the tree index + pile overlay + the
// structural revision. Satisfied by GroupResult (the host is the result now, not the manager).
export interface IteratorHost {
    index: GroupIndex
    // Level of the slots (instance, file or subcontent rows); missing = instance.
    rowKind?: 'instance' | 'content' | 'subcontent'
    pileIndex: Map<number, PileData>
    // Non-reactive structural revision, bumped on every tree/order change. Iterators compare
    // against it to decide whether they still describe a real position (GroupIterator.isCurrent).
    // Deliberately a plain number, not the `version` Ref: the check sits on hot paths and must
    // not create reactive dependencies. Consumers that want reactivity read `version` too.
    rev: number
    // Materialise the display order if a structural change invalidated it. Only the
    // position-reporting iterator methods need it (start/end are lazy now).
    ensureOrderedIds(): void
}

// The tree-mutation primitives the cluster ops delegate to (provided by the tree layer /
// GroupManager). The custom-group registry itself is NOT here — it lives on ClusterManager.
export interface ClusterOpsHost {
    result: GroupTree
    setChildGroup(parent: Group, groups: Group[]): void
    removeChildren(group: Group): void
    regsiterGroup(group: Group): void
    buildOrdinalRanges(): void
    // `only` limits the recompute to the given leaves; omitted = full rebuild.
    applyPiles(only?: Iterable<Group>): void
    emitResult(): void
    // Needed by ClusterManager.cluster(): a clustered group is forced open so its new
    // sub-clusters are actually visible.
    openGroup(groupId: number, emit?: boolean): void
}

// What group/groupOps.ts needs: the tree primitives + the authored cluster membership.
// Satisfied by ClusterManager.
export interface GroupOpsHost extends ClusterOpsHost {
    overlay: ClusterOverlay
}
