export interface VectorType {
    id: number
    source: string
    params: any
    dim: number | null
    vectorCount: number
}

export interface Score {
    value: number
    min: number
    max: number
    description: string
    maxIsBest: boolean
}

export interface ScoreList {
    values: number[]
    min: number
    max: number
    description: string
    maxIsBest: boolean
}

export interface GroupScoreList {
    valueIndex: ScoreIndex
    min: number
    max: number
    description: string
    maxIsBest: boolean
}

export interface ScoreIndex {
    [instanceId: number]: number
}

export interface PointMap {
    id: number
    name: string
    info: any
    /** The vector type it was computed from. */
    typeId: number | null
    /** Vectors of its type were replaced or removed since, null when it has no type. */
    outOfDate: boolean | null
    count: number
    /** [content id, x, y, ...], once read */
    data?: number[]
}

export interface MapIndex {
    [mapId: number]: PointMap
}

/**
 * Where the small image of each content is, in sheets of square cells made in the browser
 * (AtlasLayerManager). The image is stretched to its cell.
 */
export interface ImageAtlas {
    atlasNb: number
    width: number
    height: number
    cellWidth: number
    cellHeight: number
    // content id -> [sheet, cell]
    mapping: Record<number, [number, number]>
}

export interface ZoomParams {
    h: number
    z1: number
    z2: number
}

export interface PointData {
    x: number
    y: number
    z: number
    color: string
    tint?: string,
    tintAlpha: number
    // 0 = full colour, 1 = fully desaturated (per-pixel greyscale, not a flat colour wash — kept
    // separate from tint so "dim this group" and "tint this selection" can compose independently.
    desaturate?: number
    // 1 = visible, 0 = hidden by the similarity search's score threshold.
    opacity?: number
    contentId: number
    // Position in the projection; x/y are where the current layout draws the point.
    sx: number
    sy: number
    ratio: number,
    // One of the rows the point stands for
    id?: number,
    border?: number
    borderColor?: string
    order: number
}

export interface PointIndex { [pointId: number]: PointData }
