import { FilterState } from "@/core/FilterManager"
import { GroupState } from "@/core/GroupManager"
import type { CardView } from "@/core/group/types"
import { SortState } from "@/core/SortManager"
import { PropertyOption } from "./property"

// Bump when TabState changes shape: persisted tabs with another version are reset.
export const TAB_MODEL_VERSION = 12

export interface CollectionState {
    autoReload: boolean,
    filterBySelection?: boolean
    // What the rows of the collection are (default: contents).
    rowKind?: 'instance' | 'content' | 'subcontent'
}

export interface ScoreInterval {
    min: number
    max: number
    maxIsBest: boolean
    values: number[]
    description: string
}

// 'cluster' is the legacy name of the 'group' view, kept so views persisted before the
// rename still resolve. Nothing creates it anymore.
export type ViewType = 'tree' | 'grid' | 'graph' | 'map' | 'reco' | 'group' | 'cluster' | 'dendro'

/**
 * Per-view display state (Pillar F). A tab holds a fixed pair of views and a list of
 * CollectionConfigs; each view names the one it renders through `collectionId` (M4 —
 * multiple collections per tab). Two views may name the same config, and then share one
 * filter/sort/group pipeline; otherwise each has its own. Everything else here is display
 * options the view owns alone.
 */
export interface ViewState {
    type: ViewType
    imageSize: number
    mapOptions: MapOptions
    recoOptions: RecoOptions
    clusterOptions: ClusterOptions
    // Optional so tabs persisted before the graph view had options still load (the view
    // fills it in on first render). Do not make it required without a TAB_MODEL_VERSION bump.
    graphOptions?: GraphOptions
    // Optional so tabs persisted before the cluster map view still load (the view fills it
    // in on first render). Do not make it required without a TAB_MODEL_VERSION bump.
    dendroOptions?: DendroOptions
    showProperties: boolean
    // Tree view: group headers stick to the top while their group is scrolled through.
    // Optional (undefined = on) so tabs persisted before the option still load.
    stickyGroups?: boolean
    // Instances with several images: drawn as their cover ('single') or a mosaic. Optional
    // (undefined = DEFAULT_INSTANCE_VIEW) so tabs persisted before the option still load.
    instanceView?: CardView
    // Tree view: images fill their cell (cropped) instead of showing whole. Undefined = off.
    imageCover?: boolean
    // Which collection (filter/sort/group pipeline) this view renders. Two views
    // may share one collectionId (computed once) or reference different ones.
    collectionId: string
}

// The filter/sort/group pipeline config for one collection. A tab holds a list
// of these; views reference them by id (M4 — multiple collections per tab).
export interface CollectionConfig {
    id: string
    collectionState: CollectionState
    filterState: FilterState
    sortState: SortState
    groupState: GroupState
}

export interface TabState {
    version: number
    id: string
    name: string
    selected?: boolean

    // Collection pipeline config promoted from tab-level to a per-tab list (M4).
    // Views reference an entry by `collectionId`.
    collections: CollectionConfig[]

    // Per-view display state. Fixed pair; view2 is rendered only when splitView.
    views: [ViewState, ViewState]
    splitView: boolean
    splitRatio: number

    // Shared tab-level state
    visibleProperties: { [key: number]: boolean }
    visibleFolders: { [key: number]: boolean }
    selectedFolders: { [key: number]: boolean }
    propertyOptions: { [key: number]: PropertyOption }

    isSelection?: boolean
}

export type MapLayout = 'scatter' | 'grid' | 'timeline'

export interface MapOptions {
    showPoints: boolean
    selectedMap: number
    // Border width of the rendered images. Optional so tabs persisted before this existed still
    // load — the map view fills it in on first render (same pattern as graphOptions).
    borderWidth?: number
    // How much the HD preview grows over the hovered point. Optional for the same reason.
    hoverScale?: number
    // Multiplier on the dot size in point mode. Optional for the same reason.
    pointSize?: number
    // Projection as computed, one image per grid cell, or a grid with time along x. Optional
    // for the same reason.
    layout?: MapLayout
    // Grid cells per image: 1 fills the grid, more leaves empty cells between distant groups.
    gridDensity?: number
    // Timeline layout: the date or number property along the horizontal axis.
    timePropertyId?: number | null
    // Outside the grid, factor on the projection's coordinates: more spreads the images apart.
    mapSpread?: number
    // During a similarity search, images under this score (0 to 1, 1 the best) are hidden.
    // Unset until the slider is moved: the middle of the scores on the map.
    scoreThreshold?: number
    // In the grid, thumbnails fill their cell with a centred square crop.
    fillCells?: boolean
    // In the grid, lines between groups and group names over their islands.
    groupOutlines?: boolean
    // Tag brush of the grid layout: the tag property and tag it paints.
    paintPropertyId?: number | null
    paintTagId?: number | null
    paintCollapsed?: boolean
    previewCollapsed?: boolean
    groupsCollapsed?: boolean
    minimapCollapsed?: boolean
    // the whole right-hand panel hidden; reopened from a button over the map
    sidePanelCollapsed?: boolean
    sidePanelWidth?: number
}

// Per-view options for the group recommendation view. Stores which group the
// recommendation grid is currently showing so the selection survives re-renders.
export interface RecoOptions {
    selectedGroupId: number | null
    // View type to restore when the reco view is closed (set when opened from a group).
    previousType: ViewType | null
}

// Per-view options for the cluster view. Stores which cluster group is
// currently shown so the selection survives re-renders.
export interface ClusterOptions {
    selectedGroupId: number | null
    // How each group card shows its images (single or mosaic). Missing = single.
    viewMode?: CardView
}

// Per-view options for the cluster map (dendro) view. Cell size is the view's imageSize.
export interface DendroOptions {
    vectorTypeId: number | null     // null = the first vector type
    fill: 'screen' | 'images' | 'groups' // screen: as many groups as fit; images: `groups` images fitted; groups: `groups` groups at imageSize
    groups: number                  // 2..600 images/groups per map (at least 2 in 'images' mode)
    split: 'largest' | 'spread'     // which group is split first
    gap: number                     // 0..30 px between cells
    cover: boolean
    showCount: boolean
    boxes?: number                  // 0..60 cluster boxes, 0 = plain grid
    minimap: number                 // 0..400 px, 0 = hidden
    similarCount?: number           // 10..20000 images on the similar map, the query included
}

// Per-view options for the graph view: how the grouped counts are drawn.
export interface GraphOptions {
    chartType: 'line' | 'area' | 'bar'
    stacked: boolean
    // Draw one thumbnail per data point, on top of the marks.
    showThumbnails: boolean
}

export interface TabData {
    id: string
    state: TabState | null
    selection: number[] | null
}

export interface TabIndex {
    [tabId: string]: TabState
}
