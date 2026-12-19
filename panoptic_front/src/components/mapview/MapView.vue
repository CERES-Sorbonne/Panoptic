<script setup lang="ts">
import { ref, shallowRef, reactive, onMounted, onUnmounted, watch, computed, toRaw } from 'vue'
import { Colors, greyColor, ImageAtlas, Instance, MapOptions, PointData, PropertyType } from '@/data/models'
import { useI18n } from 'vue-i18n'
import { useDataStore } from '@/data/stores/dataStore'
import { useMediaStore } from '@/data/stores/mediaStore'
import { useColumnStore } from '@/data/stores/columnStore'
import { generateColors, isTag } from '@/utils/utils'
import { Group, GroupType } from '@/core/group/types'
import { isNoValue } from '@/core/group/valueParser'
import type { GroupInspector } from '@/core/group/inspector'
import type { ClusterRequest } from '@/core/group/ClusterManager'
import { useMapRenderer } from '@/mixins/mapview/useMapRenderer'
import { imageWorldSize } from '@/mixins/mapview/MapRenderer'
import { imageTypeSizes } from '@/mixins/mapview/DetailLayer'
import { apiGetImageTypes } from '@/data/api/projectApi'
import { cellCenter, DEFAULT_GRID_DENSITY, mapGrid, type MapGrid } from '@/mixins/mapview/GridLayout'
import { mapTimeline, timePosition, timeTicks, type MapTimeline, type TimeKind } from '@/mixins/mapview/TimelineLayout'
import { konamiMatcher, SnakeGame, type Cell, type SnakeDir, type SnakeState } from '@/mixins/mapview/GridSnake'
import { isCellTool, nextBrushSize } from '@/mixins/mapview/GridBrush'
import { paintableProperty, paintTag } from './paintTag'
import { keyState } from '@/data/composables/keyState'
import { newZoomOwner, zoomModal } from '../modals/zoomModal'
import { AtlasLayerManager, type AtlasLoadProgress } from '@/mixins/mapview/AtlasLayerManager'
import { applyScoreThreshold, effectiveThreshold, isPointHidden, scoreBounds, scoreQuality, type ScoreBounds } from '@/mixins/mapview/ScoreFilter'

// Components
import Toolbar from './Toolbar.vue'
import Minimap from './Minimap.vue'
import Zoomable from '../Zoomable.vue'
import CenteredImage from '../images/CenteredImage.vue'
import InstanceData from '../data/InstanceData.vue'
import ActionButton2 from '../actions/ActionButton2.vue'
import WithToolTip from '../tooltips/withToolTip.vue'
import PropertyValueVue from '../properties/PropertyValue.vue'
import NumText from '../utils/NumText.vue'
import { RecycleScroller } from 'vue-virtual-scroller'
import TagInput from '../property_inputs/TagInput.vue'
import { MAX_SUGGESTED_IMAGES, suggestedImageCount, useTagRecommendationStore } from '@/data/stores/tagRecommendationStore'
import type { Suggestion } from '@/mixins/mapview/SuggestionLayer'

const DEFAULT_BORDER_WIDTH = 0.05
const DEFAULT_HOVER_SCALE = 2.0
const WHITE_TINT = '#FFFFFF'
const SELECTED_TINT = '#5DACFF'
// Non-members of a focused group go fully desaturated (per-pixel greyscale) rather than a flat
// black/grey wash — that reads as "muted", not "darkened", and is easier on the eye.
const DIM_DESATURATE = 1.0
// z priority tiers, front-to-back: SELECTED > BASE > DIM. Without this, "selected"/"focused" were
// colour-only, and which point actually drew on top of an overlapping neighbour was pure array
// index (AtlasLayer's STACK_Z_RANGE tie-break) — a selected or focused-group point could still
// end up hidden behind an unrelated one. Each tier is spaced well past AtlasLayer's own
// STACK_Z_RANGE (0.1) so index ties never spill into the next tier, and the top tier stays well
// under HDLayer's HD_Z_OFFSET (1.5) so the hover/hover-dot preview still always wins.
const DIM_Z = 0.0
const BASE_Z = 0.5
const SELECTED_Z = 1.0
// Within a tier, more similar images are lifted in front (stays under the 0.5 tier gap with
// AtlasLayer's STACK_Z_RANGE).
const SCORE_Z_RANGE = 0.3
// Tag brush: images carrying the painted tag get a border of its colour, the others are greyed.
const PAINT_BORDER = 0.08
const PAINT_DESATURATE = 0.7

const data = useDataStore()
const media = useMediaStore()
const columnStore = useColumnStore()
const { t } = useI18n()

const props = defineProps<{
    // The tree the map renders. Same inspection surface as the scrollers (GroupInspector):
    // membership, colouring and selection all come from it, never from pipeline internals.
    collection: GroupInspector
    // Per-view map display options (Pillar F).
    mapOptions: MapOptions
    // Shared per-view image size (ViewPanel's range input) — the map uses this instead of
    // owning a separate size setting.
    imageSize: number
}>()

const canvasContainer = ref<HTMLElement | null>(null)
const { map: renderer, hoverInstanceId } = useMapRenderer(canvasContainer)

// State
const mouseMode = ref('pan')
// Side of the cell tool's square cursor, in cells.
const brushSize = ref(1)
const defaultColor = '#777777'

// Border width of the rendered images, adjustable via the header-bar slider. Persisted per view
// through mapOptions (like selectedMap), so the setting survives reloads. Old persisted tabs
// have no borderWidth yet — fall back to the default and fill the field in.
const borderWidth = computed(() => props.mapOptions.borderWidth ?? DEFAULT_BORDER_WIDTH)
// Same story for how much the HD preview grows on hover.
const hoverScale = computed(() => props.mapOptions.hoverScale ?? DEFAULT_HOVER_SCALE)
const pointSize = computed(() => props.mapOptions.pointSize ?? 1)
const layout = computed(() => props.mapOptions.layout ?? 'grid')
// One image per cell: the grid and the timeline. Cell tools, outlines and detail tiles work in both.
const cellLayout = computed(() => layout.value !== 'scatter')
const gridDensity = computed(() => props.mapOptions.gridDensity ?? DEFAULT_GRID_DENSITY)
// Outside the grid, how far the projection is stretched: spreads the images apart.
const mapSpread = computed(() => props.mapOptions.mapSpread ?? 1)
const fillCells = computed(() => cellLayout.value && (props.mapOptions.fillCells ?? true))
const groupOutlines = computed(() => props.mapOptions.groupOutlines ?? true)
// Similarity search: range of the scores on the map (null without a search) and points kept.
const visibleScoreBounds = shallowRef<ScoreBounds | null>(null)
const shownByScore = ref(0)
const scoreThreshold = computed(() => effectiveThreshold(props.mapOptions.scoreThreshold, visibleScoreBounds.value))
const scoreFilter = computed(() => {
    const bounds = visibleScoreBounds.value
    if (!bounds || bounds.min === bounds.max) return null
    return { ...bounds, value: scoreThreshold.value, shown: shownByScore.value, total: points.value.length }
})
watch(() => props.mapOptions, (opts) => {
    if (opts && opts.borderWidth == null) opts.borderWidth = DEFAULT_BORDER_WIDTH
    if (opts && opts.hoverScale == null) opts.hoverScale = DEFAULT_HOVER_SCALE
    if (opts && opts.layout == null) opts.layout = 'grid'
    if (opts && opts.gridDensity == null) opts.gridDensity = DEFAULT_GRID_DENSITY
    if (opts && opts.fillCells == null) opts.fillCells = true
}, { immediate: true })

// Timeline layout: the project's date and number properties drive the time axis, then the system
// dates (file creation). System numbers (ids, sizes) are not times.
const timeProperties = computed(() => {
    const list = data.propertyList.filter(p => p.type === PropertyType.date || p.type === PropertyType.number)
    return [...list.filter(p => !p.systemKey), ...list.filter(p => p.systemKey && p.type === PropertyType.date)]
})
const timeProperty = computed(() => timeProperties.value.find(p => p.id === props.mapOptions.timePropertyId) ?? null)
watch([layout, timeProperties], ([l, list]) => {
    if (l === 'timeline' && !timeProperty.value) props.mapOptions.timePropertyId = list[0]?.id ?? null
}, { immediate: true })
const timeColumnLoaded = (propId: number) => columnStore.fullColumnStatus[propId] === 'loaded'

// The groups selected in the group-list island — their points render at full strength while every
// other point on the map dims out, giving a "solo these groups" effect. A plain click solos one
// group (click it again to clear), ctrl/cmd-click toggles a group, shift-click selects the range
// from the last clicked group. Groups that disappear from the tree are dropped.
const selectedGroupIds = shallowRef<ReadonlySet<number>>(new Set())
// The last group clicked without shift: where a shift-click range starts.
let groupAnchorId: number | null = null
// Group-list search. Only the list is filtered: the map keeps colouring every group.
const groupSearch = ref('')
const shownLeaves = computed(() => {
    const q = groupSearch.value.trim().toLowerCase()
    return q ? leaves.value.filter(l => l.name.toLowerCase().includes(q)) : leaves.value
})
// Slot height of one row in the virtualised group list (30px item + 2px gap).
const GROUP_ROW_HEIGHT = 32
function toggleGroupSelection(leaf: { id: number }, e: MouseEvent) {
    const cur = selectedGroupIds.value
    if (e.shiftKey && groupAnchorId != null) {
        // Range over the list as shown (search applied), added to the current selection.
        const list = shownLeaves.value
        const a = list.findIndex(l => l.id === groupAnchorId)
        const b = list.findIndex(l => l.id === leaf.id)
        if (a >= 0 && b >= 0) {
            const next = new Set(cur)
            for (let i = Math.min(a, b); i <= Math.max(a, b); i++) next.add(list[i].id)
            selectedGroupIds.value = next
            return
        }
    }
    groupAnchorId = leaf.id
    if (e.ctrlKey || e.metaKey) {
        const next = new Set(cur)
        if (!next.delete(leaf.id)) next.add(leaf.id)
        selectedGroupIds.value = next
    } else {
        selectedGroupIds.value = cur.size === 1 && cur.has(leaf.id) ? new Set() : new Set([leaf.id])
    }
}
// Whether the previous updateColors() run had a group soloed — lets updateColors skip the
// position re-upload on ticks where soloing is (and stays) off.
let hadActiveLeaf = false
// Same idea, for whether any image was selected — selection also bumps z (SELECTED_Z) now.
let hadSelected = false
let hadScores = false
// Score of each point in [0, 1], NaN when it has none.
let pointQuality = new Float64Array(0)
let hadPainting = false

// Last instance the pointer hovered over a point for — kept sticky (only overwritten on a real
// hover, never cleared) so the inspector doesn't blank out the moment the cursor leaves a point.
const lastHoverId = ref<number | null>(null)
watch(hoverInstanceId, (v) => { if (v) lastHoverId.value = v })
const hoverImage = computed<Instance | null>(() => lastHoverId.value != null ? ({ id: lastHoverId.value } as Instance) : null)

// Holding Ctrl over a point opens the full-screen zoom view, like Zoomable does for the
// scrollers' images (keyState.ctrl also covers Option on mac). It follows the hovered point
// and closes on release or once the cursor is off every point.
const zoomOwner = newZoomOwner()
// Not with the cell tools, where Ctrl + wheel sizes the cursor.
watch([() => keyState.ctrl, hoverInstanceId, mouseMode], ([held, id, mode]) => {
    const ours = zoomModal.open && zoomModal.owner === zoomOwner
    if (held && id != null && !isCellTool(mode)) {
        if (!zoomModal.open || (ours && zoomModal.image?.id !== id)) {
            zoomModal.show({ id } as Instance, zoomOwner)
        }
    } else if (ours) {
        zoomModal.hide(zoomOwner)
    }
    renderer.value?.setHoverThroughOverlays(zoomModal.open && zoomModal.owner === zoomOwner)
})
onUnmounted(() => zoomModal.hide(zoomOwner))
// The modal's image needs its instance data loaded, which the preview only does for the
// hovered image (and not at all during the find game).
const zoomedId = computed(() => zoomModal.open && zoomModal.owner === zoomOwner ? zoomModal.image?.id : null)

// The map is keyed by sha1 (one point per sha1); the tree by slot.
let sha1ToPoint: { [sha1: string]: PointData } = {}
// Display leaves of the current tree, with the colour they paint their points with. A ref (not a
// plain let) since the group-list island reads it directly in the template.
const leaves = shallowRef<{ id: number, name: string, value?: Group['meta']['propertyValues'][number], color: string, points: PointData[], clusterParentId?: number }[]>([])
const points = shallowRef<PointData[]>([])
// For each slot, the index in `points` of the point drawing it (-1: none). Built with the
// geometry, so a selection tick finds its points with typed-array reads.
let pointOfSlot = new Int32Array(0)
// Each point's z before the selection lifts it: BASE_Z, or DIM_Z while a soloed group dims it.
let baseZ = new Float32Array(0)
// baseZ as the group/solo pass left it, before paint mode pushes unpainted points back.
let groupZ = new Float32Array(0)
// Each point's desaturation before the tag brush greys it, so the highlight can be redone alone.
let baseDesaturate = new Float32Array(0)
// Bumped whenever points move or restyle in place, so the minimap redraws.
const pointsVersion = ref(0)
// In the grid layout, the index in `points` of the image in each cell (-1: empty), for the cell
// tool.
let gridCells: { cols: number, rows: number, cellPoint: Int32Array } | null = null
// In the timeline layout, the timeline the points were placed on.
let timeline: MapTimeline | null = null
// The time axis is drawn along the bottom of the map (the HUDs move up to clear it).
const hasTimeAxis = ref(false)
// Index in `points` of each sha1's point.
let pointIndex = new Map<string, number>()
// For each point, the index in `leaves` of the group whose colour it takes (-1: none).
let pointLeaf = new Int32Array(0)

// ── Atlas status ──────────────────────────────────────────────────────────────

// Sheet-load progress of the renderer's latest atlas load (null until a load starts).
const atlasLoad = ref<AtlasLoadProgress | null>(null)
// Points on the current map whose sha1 has no atlas cell. The atlas layers skip them, so they
// are not drawn at all — in image mode or point mode.
const mapMissingCount = ref(0)

// Nothing on the map can be drawn: no atlas, or one holding none of the project's images.
// Shown as a message in the middle of the map instead of an empty canvas. Waits for the atlas
// fetch and for the project to have images, so it neither flashes on load nor asks an empty
// project to build an atlas.
const atlasUnusable = computed(() => media.atlasFetched && media.atlasCoverage.total > 0
    && (!media.hasAtlas || media.atlasCoverage.inAtlas === 0))
// Atlas ready but no map yet: points to the toolbar's create button instead of an empty canvas.
const noMaps = computed(() => media.mapsFetched && !media.hasMaps)

// Above this many images, a cold atlas load (sheet download + GPU upload) can freeze the UI for
// a while, so the map asks before loading instead of doing it as soon as the view opens.
const LARGE_ATLAS_IMAGES = 20000
// The user agreed to load the atlas (or it was cheap enough to load without asking).
const atlasLoadAllowed = ref(false)
// The atlas load is waiting for the user to agree to it.
const atlasLoadDeferred = ref(false)

function shouldDeferAtlas(atlas: ImageAtlas) {
    if (atlasLoadAllowed.value) return false
    if (media.atlasCoverage.total <= LARGE_ATLAS_IMAGES || AtlasLayerManager.wasAtlasLoaded(atlas)) {
        atlasLoadAllowed.value = true
        return false
    }
    return true
}

// Data the map waits for before it can place its points: the map's positions and the width /
// height columns. Shown as a progress bar in the middle while any of it loads.
interface PrepStep { propId?: number, done: boolean }
const prepSteps = shallowRef<PrepStep[] | null>(null)
// The data is loaded and the map is now building its points (the page is busy meanwhile).
const prepBuilding = ref(false)
const nextPaint = () => new Promise<void>(r => requestAnimationFrame(() => setTimeout(r)))
// Each step weighs the same. A column counts its streamed rows; the map data has no progress,
// so it only counts once done.
const prepPercent = computed(() => {
    const steps = prepSteps.value
    if (!steps?.length) return 0
    let sum = 0
    for (const step of steps) {
        if (step.done) { sum += 1; continue }
        const p = step.propId !== undefined ? columnStore.columnProgress[step.propId] : undefined
        if (p?.max) sum += Math.min(1, p.counter / p.max)
    }
    return Math.round(sum / steps.length * 100)
})

function loadDeferredAtlas() {
    atlasLoadAllowed.value = true
    atlasLoadDeferred.value = false
    showMap(props.mapOptions.selectedMap, true)
}

const showMinimap = computed(() => points.value.length > 0 && !atlasUnusable.value)

// Right panel: resized by dragging its left edge, never narrower than its min width.
const SIDE_PANEL_MIN = 240
const SIDE_PANEL_MAX = 600
const SIDE_PANEL_DEFAULT = 240
const sidePanelWidth = computed(() => props.mapOptions.sidePanelWidth ?? SIDE_PANEL_DEFAULT)
const hasSidePanel = computed(() => !!(hoverImage.value || leaves.value.length || showMinimap.value || mouseMode.value == 'paint'))
// Preview image box follows the panel width (minus the inspector padding), at a fixed height.
const previewSize = computed(() => {
    const width = Math.max(100, sidePanelWidth.value - 50)
    return { width, height: 160 }
})
let sidePanelDrag: { x: number, width: number } | null = null

function startSidePanelResize(e: PointerEvent) {
    e.preventDefault()
    sidePanelDrag = { x: e.clientX, width: sidePanelWidth.value }
    window.addEventListener('pointermove', onSidePanelResize)
    window.addEventListener('pointerup', stopSidePanelResize)
    document.body.style.cursor = 'col-resize'
}

function onSidePanelResize(e: PointerEvent) {
    if (!sidePanelDrag) return
    const width = sidePanelDrag.width + sidePanelDrag.x - e.clientX
    props.mapOptions.sidePanelWidth = Math.max(SIDE_PANEL_MIN, Math.min(SIDE_PANEL_MAX, width))
}

function stopSidePanelResize() {
    sidePanelDrag = null
    window.removeEventListener('pointermove', onSidePanelResize)
    window.removeEventListener('pointerup', stopSidePanelResize)
    document.body.style.cursor = ''
}
onUnmounted(stopSidePanelResize)
// The filters keep no image, so the map is empty on purpose.
const noMatch = ref(false)

// Tracks the latest showMap call to cancel stale concurrent invocations
let showMapToken = 0
// Stores args needed to call createMap once the renderer is ready
let pendingCreateMap: { atlas: any; points: PointData[]; frame: boolean } | null = null

// Geometry cache: what the current `points` array was built from. A point can only move when
// the map changes or the root's membership changes — every other tree tick (open/close, sort,
// cluster graft, selection) recolours instead of re-uploading the whole map to the GPU.
let builtMapId: number | null = null
let builtRoot: Group | null = null
let builtSlots: number[] | null = null
// Length too: an incremental add pushes into the SAME root.slots array (GroupManager
// addUpdatedToGroups), so array identity alone would miss new images.
let builtSlotCount = -1

const selectNamespace = computed(() => props.collection.selectionNamespace)

// The collection's current images, for the toolbar's 'map' action. Passed as a getter so it is
// materialised on click only — building an Instance per image on every tree tick is not free.
function getRootInstances(): Instance[] {
    const slots = props.collection.result?.root?.slots ?? []
    const ids = columnStore.instanceIds()
    return slots.map(slot => ({ id: ids[slot] })) as Instance[]
}

// ── Tree reading ──────────────────────────────────────────────────────────────

// The groups the map colours by: the tree's *display* leaves — a group with no children, or a
// closed group standing in for its subtree. This is the same level the scrollers show, so
// opening a group in another pane changes the colouring here too.
function displayLeaves(): Group[] {
    const root = props.collection.result?.root
    if (!root) return []
    const res: Group[] = []
    const walk = (g: Group) => {
        if (!g.children?.length || g.view?.closed) { res.push(g); return }
        for (const c of g.children) walk(c)
    }
    walk(root)
    // The root alone is not a grouping — nothing to colour by.
    return res.length === 1 && res[0] === root ? [] : res
}

function leafColor(group: Group, fallback: string) {
    const value = group.meta?.propertyValues?.[0]
    if (!value) return fallback
    const property = data.properties[value.propertyId]
    if (!property || !isTag(property.type)) return fallback
    if (isNoValue(value.value)) return greyColor.color
    return Colors[data.tags[value.value]?.color]?.color ?? fallback
}

function leafName(group: Group, index: number) {
    if (group.name) return group.name
    const value = group.meta?.propertyValues?.[0]
    if (!value) return `Group ${index + 1}`
    const property = data.properties[value.propertyId]
    if (!property) return `Group ${index + 1}`
    if (isTag(property.type)) return !isNoValue(value.value) ? (data.tags[value.value]?.value ?? 'undefined') : 'undefined'
    return `${property.name}: ${value.value}`
}

// The group whose clusters a leaf's "remove clusters" button drops: its parent when the leaf is
// itself a cluster, or the leaf when it is a closed group standing in for clusters.
function clusterParentOf(group: Group): number | undefined {
    if (group.type === GroupType.Cluster && group.parent) return group.parent.id
    if (group.children?.some(c => c.type === GroupType.Cluster)) return group.id
    return undefined
}

function removeClusters(groupId: number) {
    props.collection.delCustomGroups(groupId, true)
}

const hasClusters = computed(() => leaves.value.some(l => l.clusterParentId != null))

// ── Colouring ─────────────────────────────────────────────────────────────────

function buildLeaves() {
    const groups = displayLeaves()
    const sha1s = columnStore.sha1s()
    const colors = generateColors(groups.length)

    const res: { id: number, name: string, value?: Group['meta']['propertyValues'][number], color: string, points: PointData[], clusterParentId?: number }[] = []
    groups.forEach((g, index) => {
        const color = leafColor(g, colors[index])
        const seen = new Set<PointData>()
        for (const slot of g.slots ?? []) {
            const point = sha1ToPoint[sha1s[slot]]
            if (point) seen.add(point)
        }
        if (seen.size) res.push({ id: g.id, name: leafName(g, index), value: g.name ? undefined : g.meta?.propertyValues?.[0], color, points: Array.from(seen), clusterParentId: clusterParentOf(g) })
    })
    leaves.value = res

    // The tree just rebuilt (regroup, sort, open/close...): if the soloed group's id isn't among
    // the new leaves — regrouping mints new Group objects with new ids — the dim effect would
    // silently do nothing (activeLeaf never found in updateColors). Drop the stale selection
    // instead of leaving the map looking like soloing broke.
    if (selectedGroupIds.value.size) {
        const ids = new Set(res.map(l => l.id))
        const kept = [...selectedGroupIds.value].filter(id => ids.has(id))
        if (kept.length !== selectedGroupIds.value.size) selectedGroupIds.value = new Set(kept)
    }

    updateColors()
}

// Full restyle: group borders and solo dimming, then the selection on top.
function updateColors() {
    const pts = points.value
    if (baseZ.length !== pts.length) baseZ = new Float32Array(pts.length)
    for (let i = 0; i < pts.length; i++) {
        const p = pts[i]
        p.color = defaultColor
        p.borderColor = defaultColor
        p.border = 0.0
        p.desaturate = 0.0
        baseZ[i] = BASE_Z
    }

    // A point in several leaves (multi-tag grouping) takes the smallest one's colour, written last:
    // the most specific tag, which a bigger group would otherwise hide.
    const ls = leaves.value
    const bySize = ls.map((_, i) => i).sort((a, b) => ls[b].points.length - ls[a].points.length)
    pointLeaf = new Int32Array(pts.length).fill(-1)
    for (const li of bySize) {
        for (const point of ls[li].points) {
            point.border = borderWidth.value
            point.borderColor = ls[li].color
            const i = pointIndex.get(point.sha1)
            if (i !== undefined) pointLeaf[i] = li
        }
    }

    // Solo the selected groups: dim every point that isn't a member of one, and drop those
    // dimmed points behind so the focused groups are never occluded by an overlapping neighbour.
    const selIds = selectedGroupIds.value
    // Biggest first, so a point in several selected leaves ends with the smallest one's colour.
    const activeLeaves = selIds.size ? bySize.map(li => ls[li]).filter(l => selIds.has(l.id)) : []
    const activeLeaf = activeLeaves.length > 0
    if (activeLeaf) {
        const activeColor = new Map<PointData, string>()
        for (const l of activeLeaves) for (const point of l.points) activeColor.set(point, l.color)
        for (let i = 0; i < pts.length; i++) {
            const p = pts[i]
            const color = activeColor.get(p)
            if (color === undefined) {
                p.desaturate = DIM_DESATURATE
                baseZ[i] = DIM_Z
                // The leaf-colouring pass above already painted every OTHER leaf's border too —
                // left alone, each dimmed group keeps its own bright border ring around its
                // (now-grey) photos, which is exactly the "still has colour" a solo is meant to
                // remove. Only the focused leaves' borders should survive.
                p.border = 0.0
                p.borderColor = defaultColor
            } else {
                // A point in several leaves (multi-tag grouping) took a non-selected one's colour.
                p.border = borderWidth.value
                p.borderColor = color
            }
        }
    }

    baseDesaturate = Float32Array.from(pts, p => p.desaturate)
    groupZ = baseZ.slice()
    const painting = applyPaintHighlight()
    syncGroupRegions()
    const hasScores = applyScores()

    if (renderer.value) {
        renderer.value.updateBorder()
        renderer.value.updateDesaturation()
        renderer.value.updateOpacity()
    }
    // Soloing and scores move points in z: positions must be re-uploaded while either is or was on.
    updateSelection(activeLeaf || hadActiveLeaf || hasScores || hadScores || painting || hadPainting)
    hadActiveLeaf = activeLeaf
    hadScores = hasScores
    hadPainting = painting
}

// Returns whether the highlight is shown.
function applyPaintHighlight(): boolean {
    const propId = paintProperty.value?.id
    const tag = paintTagValue.value
    if (mouseMode.value !== 'paint' || propId == null || !tag || paintColumnReady.value !== propId) return false
    const pts = points.value
    const painted = new Uint8Array(pts.length)
    const mark = (slot: number) => {
        const i = pointOfSlot[slot]
        if (i < 0 || painted[i]) return
        const value = columnStore.readSlot(propId, slot)
        if (Array.isArray(value) && value.includes(tag.id)) painted[i] = 1
    }
    if (builtSlots) for (const slot of builtSlots) mark(slot)
    else for (let slot = 0; slot < pointOfSlot.length; slot++) mark(slot)

    for (let i = 0; i < pts.length; i++) {
        const p = pts[i]
        if (paintPending.get(p) ?? painted[i]) {
            p.border = Math.max(borderWidth.value, PAINT_BORDER)
            p.borderColor = paintColor.value
            p.desaturate = baseDesaturate[i]
            baseZ[i] = groupZ[i]
        } else {
            p.border = 0.0
            p.borderColor = defaultColor
            p.desaturate = Math.max(baseDesaturate[i], PAINT_DESATURATE)
            // Unpainted points drop behind so the painted ones are never hidden under them.
            baseZ[i] = DIM_Z
        }
    }
    return true
}

// Restyle after tag values changed in paint mode: only borders and desaturation depend on them,
// so groups, outlines, scores and positions are left alone.
function refreshPaint() {
    scheduleSuggestions()
    if (baseDesaturate.length !== points.value.length) return updateColors()
    if (!applyPaintHighlight()) return
    renderer.value?.updateBorder()
    renderer.value?.updateDesaturation()
    // Painting moves points between z tiers: re-upload positions.
    updateSelection(true)
}

// Value writes (strokes, undo, other views) restyle the highlight once per frame at most.
let paintRefresh = 0
function schedulePaintRefresh() {
    if (mouseMode.value !== 'paint' || paintRefresh) return
    paintRefresh = requestAnimationFrame(() => {
        paintRefresh = 0
        refreshPaint()
    })
}

function applyScores(): boolean {
    const pts = points.value
    const scores = props.collection.result?.root?.scores
    if (!scores) {
        for (const p of pts) p.opacity = 1.0
        visibleScoreBounds.value = null
        return false
    }
    // Through the slots, not p.id: p.id is one instance of the pile, scores are per instance.
    const pointScore = new Float64Array(pts.length).fill(NaN)
    const ids = columnStore.instanceIds()
    const read = (slot: number) => {
        const i = pointOfSlot[slot]
        if (i < 0 || !isNaN(pointScore[i])) return
        const v = scores.valueIndex[ids[slot]]
        if (v !== undefined) pointScore[i] = v
    }
    if (builtSlots) for (const slot of builtSlots) read(slot)
    else for (let slot = 0; slot < pointOfSlot.length; slot++) read(slot)

    pointQuality = pointScore.map(v => isNaN(v) ? NaN : scoreQuality(v, scores))
    for (let i = 0; i < pts.length; i++) baseZ[i] += (pointQuality[i] || 0) * SCORE_Z_RANGE
    visibleScoreBounds.value = scoreBounds(pointQuality)
    applyThreshold()
    return true
}

function applyThreshold() {
    shownByScore.value = applyScoreThreshold(points.value, pointQuality, scoreThreshold.value)
    if (findTarget.value && isPointHidden(findTarget.value)) nextFindTarget()
}

// Selection tint and z lift, on top of the style updateColors set. Selection ticks run only this.
//
// A point stands for a whole sha1-pile (possibly several instances, each independently
// selectable in the scrollers — see PileLine.vue), so it is tinted when any slot of its pile is
// selected, matching the pile-wide select/deselect handleLasso does.
function updateSelection(baseZChanged = false) {
    const pts = points.value
    const mask = columnStore.selectionMask(selectNamespace.value)
    const selected = new Uint8Array(pts.length)
    let anySelected = false
    if (mask) {
        const mark = (slot: number) => {
            if (!mask[slot]) return
            const i = pointOfSlot[slot]
            if (i >= 0) { selected[i] = 1; anySelected = true }
        }
        if (builtSlots) for (const slot of builtSlots) mark(slot)
        else for (let slot = 0; slot < pointOfSlot.length; slot++) mark(slot)
    }

    for (let i = 0; i < pts.length; i++) {
        const p = pts[i]
        if (selected[i]) {
            p.tint = SELECTED_TINT
            p.tintAlpha = 0.8
            // Selected always wins the depth tie against an overlapping neighbour, whether or
            // not a group happens to be soloed right now.
            p.z = SELECTED_Z
        } else {
            p.tint = WHITE_TINT
            p.tintAlpha = 0.0
            p.z = baseZ[i] ?? BASE_Z
        }
    }

    if (renderer.value) {
        renderer.value.updateTints()
        // Position upload (re-writes every instance matrix + flags the GPU buffer dirty) only
        // when z can have changed — plain ticks where neither soloing nor any selection is or
        // was active skip this and stay cheap.
        if (baseZChanged || anySelected || hadSelected) renderer.value.updatePosition()
    }
    hadSelected = anySelected
    pointsVersion.value++
}

// ── Geometry ──────────────────────────────────────────────────────────────────

// Sets x/y for the current layout. The grid spans the whole map (computed once per map), so a
// filtered-out image leaves its cell empty and every image keeps its cell across filters.
function applyLayout(pts: PointData[], mapId: number) {
    const mapData = media.maps[mapId]?.data
    const grid = !mapData ? null
        : layout.value === 'grid' ? mapGrid(toRaw(mapData), gridDensity.value)
        : layout.value === 'timeline' ? currentTimeline(toRaw(mapData))
        : null
    timeline = grid && 'axis' in grid ? grid as MapTimeline : null
    if (grid) {
        const size = imageWorldSize(props.imageSize)
        const cellPoint = new Int32Array(grid.cols * grid.rows).fill(-1)
        pts.forEach((p, i) => {
            const cell = grid.cells.get(p.sha1)!
            cellPoint[cell] = i
            ;[p.x, p.y] = cellCenter(grid, cell, size)
        })
        gridCells = { cols: grid.cols, rows: grid.rows, cellPoint }
    } else {
        for (const p of pts) {
            p.x = p.sx * mapSpread.value
            p.y = p.sy * mapSpread.value
        }
        gridCells = null
    }
}

// Value of the time property for each point of the map ([sha1, x, y, ...]), NaN when it has none.
// Several instances of one sha1 take the first value found.
function mapTimes(mapData: any[], propId: number): Float64Array {
    const raw = columnStore.getRawBuffer(propId) as Float64Array | undefined
    const sha1s = columnStore.sha1s()
    const deleted = columnStore.deletedMask()
    const bySha1 = new Map<string, number>()
    if (raw) {
        for (let s = 0; s < sha1s.length; s++) {
            const sha1 = sha1s[s], v = raw[s]
            if (sha1 && Number.isFinite(v) && !deleted[s] && !bySha1.has(sha1)) bySha1.set(sha1, v)
        }
    }
    const n = Math.floor(mapData.length / 3)
    const times = new Float64Array(n)
    for (let i = 0; i < n; i++) times[i] = bySha1.get(mapData[i * 3]) ?? NaN
    return times
}

function sameTimes(a: Float64Array, b: Float64Array) {
    if (a.length !== b.length) return false
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i] && !(isNaN(a[i]) && isNaN(b[i]))) return false
    return true
}

// Like the grid, the timeline spans the whole map, so a filter only empties cells. Rebuilt when
// the map, the property, the density or a value changes.
let timelineCache: { data: any[], propId: number, density: number, times: Float64Array, timeline: MapTimeline } | null = null
function currentTimeline(mapData: any[]): MapTimeline | null {
    const propId = timeProperty.value?.id
    if (propId == null || !timeColumnLoaded(propId)) return null
    const times = mapTimes(mapData, propId)
    const c = timelineCache
    if (c && c.data === mapData && c.propId === propId && c.density === gridDensity.value && sameTimes(c.times, times)) return c.timeline
    const result = mapTimeline(mapData, times, gridDensity.value)
    timelineCache = { data: mapData, propId, density: gridDensity.value, times, timeline: result }
    return result
}

function syncTimeAxis() {
    const tl = timeline
    hasTimeAxis.value = !!tl
    if (!renderer.value) return
    if (!tl) {
        renderer.value.setTimeAxis(null)
        return
    }
    const { axis } = tl
    const kind: TimeKind = timeProperty.value?.type === PropertyType.date ? 'date' : 'number'
    const integers = kind === 'number' && axis.sorted.every(Number.isInteger)
    const ticks = axis.sorted.length ? timeTicks(kind, axis.lo, axis.hi, integers) : []
    renderer.value.setTimeAxis({
        cols: tl.cols,
        cellSize: imageWorldSize(props.imageSize),
        ticks: ticks.map(tick => ({ x: timePosition(axis, tick.value), label: tick.label, level: tick.level })),
        undated: axis.undatedCol >= 0
            ? { x0: axis.undatedCol, x1: axis.undatedCol + axis.undatedCols, label: t('map.undated') }
            : null,
    })
}

function syncGroupRegions() {
    const grid = gridCells
    if (!renderer.value) return
    if (!grid || !leaves.value.length || !groupOutlines.value || pointLeaf.length !== points.value.length) {
        renderer.value.setGroupRegions(null)
        return
    }
    // While groups are soloed, only their outlines are kept.
    const selIds = selectedGroupIds.value
    const activeLi = selIds.size ? new Set(leaves.value.flatMap((l, i) => selIds.has(l.id) ? [i] : [])) : null
    const cellGroup = new Int32Array(grid.cellPoint.length)
    for (let cell = 0; cell < cellGroup.length; cell++) {
        const i = grid.cellPoint[cell]
        const li = i >= 0 ? pointLeaf[i] : -1
        cellGroup[cell] = activeLi && !activeLi.has(li) ? -1 : li
    }
    renderer.value.setGroupRegions({
        cols: grid.cols,
        rows: grid.rows,
        cellSize: imageWorldSize(props.imageSize),
        cellGroup,
        groups: leaves.value.map(l => ({ name: l.name, color: l.color })),
        borderWidth: borderWidth.value,
    })
}

// Call once `points` holds the points applyLayout placed.
function syncBrushGrid() {
    renderer.value?.setBrushGrid(gridCells && {
        ...gridCells,
        cellSize: imageWorldSize(props.imageSize),
        points: points.value,
    })
}

// Re-places the points after a layout or density change, framing the images that were on screen.
function relayout() {
    if (builtMapId == null || !points.value.length) return
    const inView = renderer.value?.getPointsInView() ?? []
    applyLayout(points.value, builtMapId)
    syncBrushGrid()
    syncTimeAxis()
    syncGroupRegions()
    pointsVersion.value++
    if (!renderer.value) return
    renderer.value.updateLayout(points.value)
    lookAtPoints(inView.length ? inView : points.value)
}

function rescaleGrid(imageSize: number, previous: number) {
    if (!cellLayout.value || builtMapId == null || !points.value.length) return
    applyLayout(points.value, builtMapId)
    syncBrushGrid()
    syncTimeAxis()
    syncGroupRegions()
    pointsVersion.value++
    if (!renderer.value) return
    renderer.value.updateLayout(points.value)
    renderer.value.scaleCameraPosition(imageWorldSize(imageSize) / imageWorldSize(previous))
    renderSnake()
}

async function showMap(mapId: number, force = false) {
    if (mapId == null || !media.maps[mapId]) return
    // Build nothing (points, layout, borders) until the atlas is known and, for a large
    // project, until the user agreed to load it. The image count is only final once the column
    // store has streamed every instance. The atlas and isReady watchers call back when they are.
    if (!atlasLoadAllowed.value) {
        if (!media.atlasFetched || !columnStore.isReady) return
        if (media.atlas && shouldDeferAtlas(media.atlas)) {
            atlasLoadDeferred.value = true
            return
        }
    }

    const root = props.collection.result?.root
    const slots = root?.slots ?? null
    const fastPath = !force && mapId === builtMapId && root === builtRoot && slots === builtSlots
        && (slots?.length ?? -1) === builtSlotCount
    // Nothing that can move a point changed → recolour only (no GPU re-upload).
    if (fastPath) {
        buildLeaves()
        return
    }

    // Cancel any stale concurrent call
    const token = ++showMapToken
    const mapChanged = mapId !== builtMapId

    // Points need real width/height to get their true aspect ratio — the column store only
    // holds a property's data once something requires it (registering a single hovered instance
    // via InstanceData isn't enough to cover every point on the map).
    const widthPropId = data.getSysId('width')
    const heightPropId = data.getSysId('height')
    const loads: Promise<unknown>[] = []
    const steps: PrepStep[] = []
    const track = (step: PrepStep, load: Promise<unknown>) => {
        steps.push(step)
        loads.push(load.finally(() => { step.done = true }))
    }
    if (!media.maps[mapId].data) track(reactive({ done: false }), media.loadMapData(mapId))
    const timePropId = layout.value === 'timeline' ? timeProperty.value?.id : undefined
    for (const propId of [widthPropId, heightPropId, timePropId]) {
        if (propId === undefined || columnStore.fullColumnStatus[propId] === 'loaded') continue
        track(reactive({ propId, done: false }), columnStore.requireFullColumn(propId))
    }
    if (loads.length) {
        prepSteps.value = steps
        prepBuilding.value = false
        try {
            await Promise.all(loads)
        } catch (e) {
            if (token === showMapToken) prepSteps.value = null
            throw e
        }
        if (token !== showMapToken) return
        // Building the points below is synchronous and blocks the page, so nothing repaints until
        // it is done. Switch the box to its "building" state and let it paint first.
        prepBuilding.value = true
        await nextPaint()
        if (token !== showMapToken) return
        // Runs once the synchronous build below has finished.
        setTimeout(() => { if (token === showMapToken) prepSteps.value = null })
    }
    if (token !== showMapToken) return

    const values = media.maps[mapId].data
    const allSha1s = columnStore.sha1s()
    const allIds = columnStore.instanceIds()

    // The map draws exactly what the tree holds: the root's slots, mapped to sha1 (one point per
    // sha1, first slot wins). No second membership source — this is the same set the scrollers
    // iterate. A filter matching nothing draws nothing.
    const sha1ToId: { [sha1: string]: number } = {}
    if (slots) {
        for (let i = 0; i < slots.length; i++) {
            const sha1 = allSha1s[slots[i]]
            if (sha1 && !(sha1 in sha1ToId)) sha1ToId[sha1] = allIds[slots[i]]
        }
    } else {
        for (let s = 0; s < columnStore.slotCount(); s++) {
            const sha1 = allSha1s[s]
            if (sha1 && !(sha1 in sha1ToId)) sha1ToId[sha1] = allIds[s]
        }
    }

    const newSha1ToPoint: { [sha1: string]: PointData } = {}
    const sha1ToIndex = new Map<string, number>()
    const res: PointData[] = []
    for (let i = 0; i < values.length; i += 3) {
        const sha1 = values[i]
        const instanceId = sha1ToId[sha1]
        if (instanceId === undefined || sha1 in newSha1ToPoint) continue

        // `Instance` (data.instances) carries no width/height — those are system columns,
        // read through the column store keyed by instance id.
        const width = data.getSysField(instanceId, 'width')
        const height = data.getSysField(instanceId, 'height')
        const ratio = (width && height) ? width / height : 1

        const p: PointData = {
            id: instanceId,
            x: values[i + 1] * mapSpread.value,
            y: values[i + 2] * mapSpread.value,
            sx: values[i + 1],
            sy: values[i + 2],
            z: BASE_Z,
            color: defaultColor,
            sha1: sha1,
            ratio,
            order: 1,
            border: 0.0,
            tintAlpha: 0.0,
            desaturate: 0.0,
            opacity: 1.0,
            borderColor: defaultColor
        }
        sha1ToIndex.set(sha1, res.length)
        res.push(p)
        newSha1ToPoint[sha1] = p
    }

    const newPointOfSlot = new Int32Array(columnStore.slotCount()).fill(-1)
    const drawnSlots = slots ?? newPointOfSlot.keys()
    for (const slot of drawnSlots) {
        const sha1 = allSha1s[slot]
        const i = sha1 ? sha1ToIndex.get(sha1) : undefined
        if (i !== undefined) newPointOfSlot[slot] = i
    }

    applyLayout(res, mapId)
    sha1ToPoint = newSha1ToPoint
    pointIndex = sha1ToIndex
    pointOfSlot = newPointOfSlot
    points.value = res
    syncBrushGrid()
    syncTimeAxis()
    builtMapId = mapId
    builtRoot = root
    builtSlots = slots
    builtSlotCount = slots?.length ?? -1
    noMatch.value = slots?.length === 0
    buildLeaves()

    const atlas = media.atlas
    if (!atlas) {
        mapMissingCount.value = 0
        atlasLoad.value = null
        return
    }
    let missing = 0
    for (const p of res) if (!atlas.sha1Mapping[p.sha1]) missing++
    mapMissingCount.value = missing

    // If the renderer isn't ready yet, store args so the renderer watcher can call createMap
    if (renderer.value) {
        renderer.value.createMap(atlas, points.value, props.mapOptions.showPoints)
        // A new map is framed whatever the layout: neither the grid's extent nor the
        // projection's range (scaled by the spread) is centred on the default camera.
        if (mapChanged) lookAtPoints(res)
    } else {
        pendingCreateMap = { atlas, points: points.value, frame: mapChanged }
    }
}

// ── Actions ───────────────────────────────────────────────────────────────────

// A point stands for its sha1, so this takes every instance sharing it (sha1-pile rule).
function selectPoints(selectedPoints: PointData[], remove: boolean) {
    const ids: number[] = []
    for (const point of selectedPoints) {
        const instanceIds = columnStore.getInstancesBySha1(point.sha1)
        if (instanceIds.length) ids.push(...instanceIds)
    }
    if (remove) props.collection.unselectImages(ids)
    else props.collection.selectImages(ids)
}


// ── Tag brush ─────────────────────────────────────────────────────────────────

const paintProperties = computed(() => data.propertyList.filter(paintableProperty))
const paintProperty = computed(() => {
    const id = props.mapOptions.paintPropertyId
    return paintProperties.value.find(p => p.id === id) ?? null
})
const paintTagValue = computed(() => {
    const tag = props.mapOptions.paintTagId != null ? data.tags[props.mapOptions.paintTagId] : undefined
    return tag && tag.propertyId === paintProperty.value?.id ? tag : null
})
// A tag without a colour paints in the selection blue: grey would not stand out from the greyed
// images.
const paintColor = computed(() => {
    const color = paintTagValue.value?.color
    return (color != null && color >= 0 && Colors[color]?.color) || SELECTED_TINT
})
// Property whose full column is loaded, so the highlight can read every image's value.
const paintColumnReady = ref<number | null>(null)
// Values a stroke is writing, shown until the commit lands in the column store.
const paintPending = new Map<PointData, boolean>()

async function paintPoints(selectedPoints: PointData[], remove: boolean) {
    const property = paintProperty.value
    const tag = paintTagValue.value
    if (!property || !tag) return
    if (!rejected.has(tag.id)) rejected.set(tag.id, new Set())
    for (const p of selectedPoints) {
        if (remove) rejected.get(tag.id).add(p.sha1)
        else rejected.get(tag.id).delete(p.sha1)
    }
    for (const p of selectedPoints) paintPending.set(p, !remove)
    refreshPaint()
    try {
        await paintTag(property.id, tag.id, selectedPoints.map(p => p.sha1), remove)
    } catch (e) {
        console.error('tag brush: commit failed', e)
    } finally {
        for (const p of selectedPoints) paintPending.delete(p)
        schedulePaintRefresh()
    }
}

function onBrushCommit(selectedPoints: PointData[], remove: boolean) {
    if (mouseMode.value === 'paint') paintPoints(selectedPoints, remove)
    else selectPoints(selectedPoints, remove)
}

data.onChange.addListener(schedulePaintRefresh)
onUnmounted(() => {
    data.onChange.removeListener(schedulePaintRefresh)
    cancelAnimationFrame(paintRefresh)
})

watch([mouseMode, paintProperties], ([mode, list]) => {
    if (mode === 'paint' && !paintProperty.value) props.mapOptions.paintPropertyId = list[0]?.id ?? null
}, { immediate: true })
watch([mouseMode, () => paintProperty.value?.id], async ([mode, propId]) => {
    if (mode !== 'paint' || propId == null || paintColumnReady.value === propId) return
    try {
        await columnStore.requireFullColumn(propId)
    } catch (e) {
        console.error('tag brush: could not load the property values', e)
        return
    }
    if (paintProperty.value?.id === propId) paintColumnReady.value = propId
}, { immediate: true })
// The tag applyPaintHighlight shows, or null. Watched instead of mouseMode so switching between
// pan and the selection tools does not recolour every point.
const paintHighlightTag = computed(() => mouseMode.value === 'paint' && paintTagValue.value
    && paintColumnReady.value === paintProperty.value?.id ? paintTagValue.value : null)
watch(paintHighlightTag, () => updateColors())
watch([mouseMode, paintTagValue, paintColor, renderer], ([mode, tag, color]) => {
    renderer.value?.setBrushColor(mode === 'paint' && tag ? color : null)
})

function choosePaintProperty(id: number) {
    props.mapOptions.paintPropertyId = id
    props.mapOptions.paintTagId = null
}

// ── Tag brush suggestions ─────────────────────────────────────────────────────
// With automatic recommendation on for the painted property, the images closest to the painted
// tag (like the images already painted, and like the tag's name) get a ring and a line to the
// painted image they resemble most.

const recommendation = useTagRecommendationStore()
const SUGGESTION_DELAY = 400
const paintRecoConfig = computed(() => paintProperty.value ? recommendation.getConfig(paintProperty.value.id) : undefined)
const canSuggest = computed(() => !!paintProperty.value && !!recommendation.suggestionFunction(paintProperty.value.id))
// a plugin can rank tags, but recommendation is off for this property: say where to turn it on
const canSuggestProperty = computed(() => recommendation.functions.length > 0)
const suggestionsOn = computed(() => !!paintHighlightTag.value && canSuggest.value)
const suggestionPoints = shallowRef<PointData[]>([])
const suggestionInfo = ref<{ visualWeight: number, tagged: number } | null>(null)
const suggestionsLoading = ref(false)
// the slider shows the weight in use: the automatic one when no weight is set
const shownVisualWeight = computed(() => paintRecoConfig.value?.visualWeight ?? suggestionInfo.value?.visualWeight ?? 0.5)
let suggestionTimer = 0
// Images the brush took the tag off, by tag: they look like the tagged ones, so they would come
// straight back as suggestions. Not offered again for that tag while the map is open.
const rejected = new Map<number, Set<string>>()
// responses of superseded requests are dropped
let suggestionRun = 0

function scheduleSuggestions() {
    clearTimeout(suggestionTimer)
    if (!suggestionsOn.value) return clearSuggestions()
    suggestionTimer = window.setTimeout(loadSuggestions, SUGGESTION_DELAY)
}

function clearSuggestions() {
    suggestionRun++
    suggestionsLoading.value = false
    if (!suggestionPoints.value.length && !suggestionInfo.value) return
    suggestionPoints.value = []
    suggestionInfo.value = null
    renderer.value?.setSuggestions([], paintColor.value)
}

async function loadSuggestions() {
    const property = paintProperty.value
    const tag = paintTagValue.value
    if (!suggestionsOn.value || !property || !tag) return
    const run = ++suggestionRun
    const pts = points.value
    suggestionsLoading.value = true
    const skip = rejected.get(tag.id)
    const ids = pts.filter(p => p.id != undefined && !skip?.has(p.sha1)).map(p => p.id)
    const res = await recommendation.suggestImages(property.id, tag.id, ids)
    if (run !== suggestionRun) return
    suggestionsLoading.value = false
    if (!res) return clearSuggestions()

    const bySha1 = new Map(pts.map(p => [p.sha1, p]))
    const found = res.suggestions
        .map(s => ({ score: s.score, point: bySha1.get(s.sha1), anchor: s.anchor ? bySha1.get(s.anchor) : undefined }))
        .filter(s => s.point && !paintPending.get(s.point))
    const scores = found.map(s => s.score)
    const min = Math.min(...scores), range = Math.max(...scores) - min || 1
    const items: Suggestion[] = found.map(s => ({ point: s.point, anchor: s.anchor, strength: (s.score - min) / range }))
    suggestionPoints.value = found.map(s => s.point)
    suggestionInfo.value = { visualWeight: res.visualWeight, tagged: res.tagged }
    renderer.value?.setSuggestions(items, paintColor.value)
}

function acceptSuggestions() {
    if (!suggestionPoints.value.length) return
    const accepted = suggestionPoints.value
    clearSuggestions()
    paintPoints(accepted, false)
}

function setSuggestionWeight(event: Event) {
    if (!paintProperty.value) return
    recommendation.setVisualWeight(paintProperty.value.id, Number((event.target as HTMLInputElement).value))
}

function setAutoWeight(auto: boolean) {
    if (!paintProperty.value) return
    recommendation.setVisualWeight(paintProperty.value.id, auto ? null : shownVisualWeight.value)
}

watch([suggestionsOn, paintHighlightTag, paintRecoConfig, points, paintColor], scheduleSuggestions)
onMounted(() => recommendation.ensureLoaded())
onUnmounted(() => clearTimeout(suggestionTimer))

async function deleteMap(mapId: number) {
    await media.deleteMap(mapId)
}

// Scroll/zoom the camera to frame a group clicked in the group-list island, and solo it the same
// way clicking the group row does — "goto" should land you looking at exactly that group, not a
// group that still needs a second click to stand out from the rest.
function focusGroup(leaf: { id: number, points: PointData[] }) {
    selectedGroupIds.value = new Set([leaf.id])
    groupAnchorId = leaf.id
    lookAtPoints(leaf.points)
}

function lookAtPoints(pts: PointData[]) {
    if (!pts.length) return
    let minX = pts[0].x, minY = pts[0].y, maxX = minX, maxY = minY
    for (const p of pts) {
        minX = Math.min(minX, p.x); minY = Math.min(minY, p.y)
        maxX = Math.max(maxX, p.x); maxY = Math.max(maxY, p.y)
    }
    lookAtBounds({ minX, minY, maxX, maxY })
}

function lookAtBounds(rect: { minX: number, minY: number, maxX: number, maxY: number }, duration?: number) {
    if (!renderer.value) return
    renderer.value.lookAtRect(rect, undefined, duration)
}

// ── Snake easter egg ──────────────────────────────────────────────────────────

// Konami code with the pointer over the map, in grid layout: a snake game over the whole grid
// (its edges are the walls), the camera following the head, the image to eat highlighted in red.
const SNAKE_START_MS = 150
const SNAKE_MIN_MS = 60
const SNAKE_SPEEDUP_MS = 4
const SNAKE_FIRST_STEP_MS = 1200
// Half extent, in cells, of the area framed around the head when a game starts.
const SNAKE_VIEW = { c: 16, r: 11 }
const SNAKE_KEYS: Record<string, SnakeDir> = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right' }

const snakeState = ref<SnakeState | null>(null)
const snakeScore = ref(0)
const pointerInside = ref(false)
let snake: SnakeGame | null = null
let snakeGrid: MapGrid | null = null
let snakeTimer: number | undefined
const konami = konamiMatcher()

function snakeCellToWorld(c: number, r: number) {
    return cellCenter(snakeGrid!, r * snakeGrid!.cols + c, imageWorldSize(props.imageSize))
}

function renderSnake() {
    if (!snake || !snakeGrid) return
    renderer.value?.snakeLayer.render(snake, snakeCellToWorld, imageWorldSize(props.imageSize))
}

// Camera target: the head, clamped so the view never drifts past the grid's edges — and the grid
// centre on an axis where the whole grid fits on screen.
function followSnake() {
    if (!snake || !snakeGrid || !renderer.value) return
    const size = imageWorldSize(props.imageSize)
    const view = renderer.value.getCameraRect()
    const [hx, hy] = snakeCellToWorld(snake.body[0].c, snake.body[0].r)
    const axis = (head: number, cells: number, viewSpan: number) => {
        const half = cells * size / 2 + size
        const room = half - viewSpan / 2
        return room <= 0 ? 0 : Math.max(-room, Math.min(room, head))
    }
    renderer.value.setFollow({
        x: axis(hx, snakeGrid.cols, view.maxX - view.minX),
        y: axis(hy, snakeGrid.rows, view.maxY - view.minY),
    })
}

function startSnake() {
    const data = builtMapId != null ? media.maps[builtMapId]?.data : null
    if (!data || !renderer.value || !points.value.length) return
    const grid = mapGrid(toRaw(data), gridDensity.value)
    const size = imageWorldSize(props.imageSize)
    const images: Cell[] = []
    for (const p of points.value) {
        const cell = grid.cells.get(p.sha1)
        if (cell != null) images.push({ c: cell % grid.cols, r: Math.floor(cell / grid.cols) })
    }
    const view = renderer.value.getCameraRect()
    const start = {
        c: Math.floor(((view.minX + view.maxX) / 2) / size + grid.cols / 2),
        r: Math.floor(((view.minY + view.maxY) / 2) / size + grid.rows / 2),
    }

    clearTimeout(snakeTimer)
    snakeGrid = grid
    snake = new SnakeGame({ c0: 0, r0: 0, cols: grid.cols, rows: grid.rows }, images, Math.random, start)
    snakeScore.value = 0
    snakeState.value = snake.state
    renderer.value.setHoverEnabled(false)
    renderer.value.setFollow(null)
    renderSnake()
    // Zoom in around the head, never past the grid's edges (a small grid fills the view); the
    // camera then follows the head.
    const head = snake.body[0]
    const [x0, y0] = snakeCellToWorld(Math.max(0, head.c - SNAKE_VIEW.c), Math.max(0, head.r - SNAKE_VIEW.r))
    const [x1, y1] = snakeCellToWorld(Math.min(grid.cols - 1, head.c + SNAKE_VIEW.c), Math.min(grid.rows - 1, head.r + SNAKE_VIEW.r))
    lookAtBounds({ minX: x0, minY: y0, maxX: x1, maxY: y1 })
    // Keep the off-screen arrow clear of the floating toolbar and the HUD.
    renderer.value.snakeLayer.setInsets({ top: 70, bottom: 60, left: 20, right: 20 })
    snakeTimer = window.setTimeout(snakeTick, SNAKE_FIRST_STEP_MS)
}

function snakeTick() {
    if (!snake) return
    snake.step()
    snakeScore.value = snake.score
    snakeState.value = snake.state
    renderSnake()
    followSnake()
    if (snake.state === 'running') {
        snakeTimer = window.setTimeout(snakeTick, Math.max(SNAKE_MIN_MS, SNAKE_START_MS - snake.score * SNAKE_SPEEDUP_MS))
    }
}

function stopSnake() {
    clearTimeout(snakeTimer)
    if (!snake) return
    snake = null
    snakeGrid = null
    snakeState.value = null
    renderer.value?.snakeLayer.hide()
    renderer.value?.setHoverEnabled(true)
    renderer.value?.setFollow(null)
}

function isTyping(e: KeyboardEvent) {
    const el = e.target as HTMLElement | null
    return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)
}

function onSnakeKey(e: KeyboardEvent) {
    if (snake) {
        if (e.key === 'Escape') stopSnake()
        else if (e.key === ' ' && snake.state !== 'running') startSnake()
        else if (SNAKE_KEYS[e.key]) snake.turn(SNAKE_KEYS[e.key])
        else return
        e.preventDefault()
        e.stopImmediatePropagation()
        return
    }
    if (layout.value !== 'grid' || !pointerInside.value || isTyping(e)) return
    if (konami(e.key)) startSnake()
}

window.addEventListener('keydown', onSnakeKey, true)
onUnmounted(() => {
    window.removeEventListener('keydown', onSnakeKey, true)
    stopSnake()
})
watch([layout, gridDensity, () => props.mapOptions.selectedMap], stopSnake)

// ── Find-the-image game ───────────────────────────────────────────────────────

// The preview shows a random image of the map; clicking it on the map scores and draws the next.
const FIND_FEEDBACK_MS = 600

const findTarget = shallowRef<PointData | null>(null)
const findScore = ref(0)
const findMisses = ref(0)
const findFeedback = ref<'hit' | 'miss' | null>(null)
// Wand hints given for the current target: the first frames its area, the second the image.
let findReveals = 0
const REVEAL_MS = 1500
// Side of the area framed by the first hint, in images.
const REVEAL_AREA = 30
let findFeedbackTimer: number | undefined

function nextFindTarget() {
    // Only images the atlas draws can be found on the map.
    const mapping = media.atlas?.sha1Mapping
    const pts = points.value.filter(p => !isPointHidden(p) && (!mapping || mapping[p.sha1]))
    if (!pts.length) { stopFind(); return }
    let next = pts[Math.floor(Math.random() * pts.length)]
    if (pts.length > 1) while (next === findTarget.value) next = pts[Math.floor(Math.random() * pts.length)]
    findTarget.value = next
    findReveals = 0
}

function startFind() {
    findScore.value = 0
    findMisses.value = 0
    findFeedback.value = null
    props.mapOptions.previewCollapsed = false
    nextFindTarget()
}

function stopFind() {
    clearTimeout(findFeedbackTimer)
    findTarget.value = null
    findFeedback.value = null
}

function onFindClick(point: PointData) {
    if (!findTarget.value) return
    const hit = point.sha1 === findTarget.value.sha1
    if (hit) {
        findScore.value++
        nextFindTarget()
    } else {
        findMisses.value++
    }
    findFeedback.value = hit ? 'hit' : 'miss'
    clearTimeout(findFeedbackTimer)
    findFeedbackTimer = window.setTimeout(() => { findFeedback.value = null }, FIND_FEEDBACK_MS)
}

function revealFindTarget() {
    const t = findTarget.value
    if (!t) return
    if (findReveals++ > 0) {
        lookAtBounds({ minX: t.x, minY: t.y, maxX: t.x, maxY: t.y }, REVEAL_MS)
        return
    }
    // The target lands somewhere in the area, not in its middle.
    const half = REVEAL_AREA * imageWorldSize(props.imageSize) / 2
    const cx = t.x + (Math.random() - 0.5) * half
    const cy = t.y + (Math.random() - 0.5) * half
    lookAtBounds({ minX: cx - half, minY: cy - half, maxX: cx + half, maxY: cy + half }, REVEAL_MS)
}

// The target left the map (filter, map switch): draw another one.
watch(points, (pts) => {
    if (!findTarget.value) return
    const sha1 = findTarget.value.sha1
    const same = pts.find(p => p.sha1 === sha1)
    if (same) findTarget.value = same
    else nextFindTarget()
})
onUnmounted(stopFind)

// ── Timeline values ───────────────────────────────────────────────────────────

// Relayout once the time property's values are loaded (the timeline needs all of them).
let timeLoadToken = 0
async function relayoutWhenReady() {
    const propId = timeProperty.value?.id
    if (layout.value === 'timeline' && propId != null && !timeColumnLoaded(propId)) {
        const token = ++timeLoadToken
        try {
            await columnStore.requireFullColumn(propId)
        } catch (e) {
            console.error('map: could not load the time property values', e)
            return
        }
        if (token !== timeLoadToken || layout.value !== 'timeline') return
    }
    relayout()
}

// A value edit moves its image along the timeline: check once per frame whether any time changed.
let timelineRefresh = 0
function scheduleTimelineRefresh() {
    if (layout.value !== 'timeline' || timelineRefresh) return
    timelineRefresh = requestAnimationFrame(() => {
        timelineRefresh = 0
        const c = timelineCache
        const mapData = builtMapId != null ? media.maps[builtMapId]?.data : null
        if (!c || !mapData || layout.value !== 'timeline') return
        if (!sameTimes(c.times, mapTimes(toRaw(mapData), c.propId))) relayout()
    })
}
data.onChange.addListener(scheduleTimelineRefresh)
onUnmounted(() => {
    data.onChange.removeListener(scheduleTimelineRefresh)
    cancelAnimationFrame(timelineRefresh)
})

// Watchers
watch(mouseMode, (newMode) => { renderer.value?.setMouseMode(newMode) })
watch(brushSize, (size) => renderer.value?.setBrushSize(size))
watch(() => columnStore.selectionTick(selectNamespace.value), () => updateSelection())
watch(selectedGroupIds, () => updateColors())
watch(() => props.mapOptions.selectedMap, (mapId) => { if (mapId != null) showMap(mapId) })
watch(() => props.mapOptions.showPoints, (val) => renderer.value?.setShowAsPoint(val))
watch(() => props.imageSize, (val, old) => {
    renderer.value?.setImageSize(val)
    rescaleGrid(val, old)
})
watch(layout, (val) => {
    renderer.value?.setDetailEnabled(val !== 'scatter')
    if (val === 'scatter' && isCellTool(mouseMode.value)) mouseMode.value = 'pan'
    relayoutWhenReady()
})
watch(gridDensity, () => { if (cellLayout.value) relayout() })
watch(mapSpread, () => { if (layout.value === 'scatter') relayout() })
watch(() => timeProperty.value?.id, () => { if (layout.value === 'timeline') relayoutWhenReady() })
watch(fillCells, (val) => renderer.value?.setFillCells(val))
watch(groupOutlines, () => syncGroupRegions())
watch(borderWidth, () => updateColors())
// Only opacity moves: the rest of the restyle would be wasted on every slider step.
watch(scoreThreshold, () => {
    if (!visibleScoreBounds.value) return
    applyThreshold()
    renderer.value?.updateOpacity()
    pointsVersion.value++
})
watch(hoverScale, (val) => renderer.value?.setHoverScale(val))
watch(pointSize, (val) => renderer.value?.setPointSize(val))

watch(renderer, (r) => {
    if (r) {
        r.onPointSelection = selectPoints
        r.onPointClick = onFindClick
        r.onBrushCommit = onBrushCommit
        r.onBrushResize = (dir) => { brushSize.value = nextBrushSize(brushSize.value, dir) }
        r.setBrushSize(brushSize.value)
        r.setMouseMode(mouseMode.value)
        r.atlasLayers.onProgress = (p) => { atlasLoad.value = p }
        r.setImageSize(props.imageSize)
        r.setHoverScale(hoverScale.value)
        r.setPointSize(pointSize.value)
        r.setFillCells(fillCells.value)
        r.setDetailEnabled(cellLayout.value)
        // Flush a createMap call that arrived before the renderer was ready. Read the mode now,
        // not when it was queued: the showPoints watcher had no renderer to reach in between.
        syncBrushGrid()
        syncTimeAxis()
        syncGroupRegions()
        if (pendingCreateMap) {
            r.createMap(pendingCreateMap.atlas, pendingCreateMap.points, props.mapOptions.showPoints)
            if (pendingCreateMap.frame) lookAtPoints(pendingCreateMap.points)
            pendingCreateMap = null
        } else if (points.value.length > 0 && r.atlasLayers) {
            updateColors()
        }
    }
})

// Sizes of the stored thumbnails, which the detail layer loads instead of the original files.
const detailSizes = ref<number[]>([])
apiGetImageTypes()
    .then(types => { detailSizes.value = imageTypeSizes(types) })
    .catch(e => console.error('map: could not load the image types', e))
watch([renderer, detailSizes], ([r, sizes]) => r?.setDetailSizes(sizes))

watch(() => media.atlas, () => showMap(props.mapOptions.selectedMap, true))
watch(() => columnStore.isReady, (ready) => { if (ready) showMap(props.mapOptions.selectedMap, true) })

// React to tree changes via the version tick — geometry is only rebuilt when it can have moved.
watch(() => props.collection.version.value, () => showMap(props.mapOptions.selectedMap))

onMounted(async () => {
    await media.loadMaps()
    showMap(props.mapOptions.selectedMap)
    if (renderer.value) renderer.value.setMouseMode(mouseMode.value)
})
</script>

<template>
    <div class="main-layout">
        <InstanceData v-if="zoomedId != null" :instance-ids="[zoomedId]" :prop-ids="[]" />
        <Toolbar :selected-map="props.mapOptions.selectedMap"
            @update:selected-map="id => props.mapOptions.selectedMap = id" :has-maps="media.hasMaps"
            :images="getRootInstances" :border-width="borderWidth"
            @update:border-width="props.mapOptions.borderWidth = $event" :hover-scale="hoverScale"
            @update:hover-scale="props.mapOptions.hoverScale = $event"
            :point-size="props.mapOptions.showPoints ? pointSize : null"
            @update:point-size="props.mapOptions.pointSize = $event"
            :grid-density="cellLayout ? gridDensity : null"
            @update:grid-density="props.mapOptions.gridDensity = $event"
            :map-spread="cellLayout || props.mapOptions.showPoints ? null : mapSpread"
            @update:map-spread="props.mapOptions.mapSpread = $event" @delete:map="deleteMap"
            :time-properties="layout == 'timeline' ? timeProperties : null" :time-property-id="timeProperty?.id ?? null"
            @update:time-property-id="props.mapOptions.timePropertyId = $event"
            :atlas-load="atlasLoad" :map-missing="mapMissingCount" :score-filter="scoreFilter"
            @update:score-threshold="props.mapOptions.scoreThreshold = $event" />

        <div class="map-body">
            <div class="map-view-container" :class="{ 'with-time-axis': hasTimeAxis }" @mouseenter="pointerInside = true" @mouseleave="pointerInside = false">
                <div class="map-container"
                    :class="{ 'cursor-grab': mouseMode == 'pan', 'cursor-lasso': mouseMode.startsWith('lasso') }">
                    <div ref="canvasContainer" class="canvas-wrapper"></div>
                </div>

                <div v-if="hasSidePanel && props.mapOptions.sidePanelCollapsed" class="panel-open">
                    <WithToolTip message="map.open_panel">
                        <div class="tool" @click="props.mapOptions.sidePanelCollapsed = false">
                            <i class="bi bi-layout-sidebar-inset-reverse"></i>
                        </div>
                    </WithToolTip>
                </div>

                <div class="floating-toolbar">
                    <WithToolTip message="map.show_points">
                        <div class="tool" :class="{ selected: props.mapOptions.showPoints }"
                            @click="props.mapOptions.showPoints = !props.mapOptions.showPoints">
                            <i class="bi bi-dot"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip message="map.grid_layout">
                        <div class="tool" :class="{ selected: layout == 'grid' }"
                            @click="props.mapOptions.layout = layout == 'grid' ? 'scatter' : 'grid'">
                            <i class="bi bi-grid-3x3"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip message="map.timeline_layout">
                        <div class="tool" :class="{ selected: layout == 'timeline' }"
                            @click="props.mapOptions.layout = layout == 'timeline' ? 'scatter' : 'timeline'">
                            <i class="bi bi-clock-history"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip v-if="cellLayout" message="map.fill_cells">
                        <div class="tool" :class="{ selected: fillCells }"
                            @click="props.mapOptions.fillCells = !props.mapOptions.fillCells">
                            <i class="bi bi-aspect-ratio"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip v-if="cellLayout && leaves.length" message="map.group_outlines">
                        <div class="tool" :class="{ selected: groupOutlines }"
                            @click="props.mapOptions.groupOutlines = !groupOutlines">
                            <i class="bi bi-collection"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip message="map.pan">
                        <div class="tool" :class="{ selected: mouseMode == 'pan' }" @click="mouseMode = 'pan'">
                            <i class="bi bi-hand-index-thumb"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip v-if="cellLayout" message="map.cell_select">
                        <div class="tool" :class="{ selected: mouseMode == 'cells' }" @click="mouseMode = 'cells'">
                            <i class="bi bi-bounding-box"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip v-if="cellLayout" message="map.paint">
                        <div class="tool" :class="{ selected: mouseMode == 'paint' }" @click="mouseMode = 'paint'">
                            <i class="bi bi-brush"></i>
                        </div>
                    </WithToolTip>
                    <WithToolTip message="map.lasso">
                        <div class="tool" :class="{ selected: mouseMode == 'lasso' }" @click="mouseMode = 'lasso'">
                            <i class="bi bi-plus-circle-dotted"></i>
                        </div>
                    </WithToolTip>
                </div>

                <div v-if="mouseMode == 'cells' && !snakeState" class="snake-hud cell-hud">
                    <i class="bi bi-bounding-box"></i>
                    <span class="num">{{ brushSize }}×{{ brushSize }}</span>
                    <span class="snake-hint">{{ $t('map.cell_select_hint') }}</span>
                </div>

                <div v-if="mouseMode == 'paint' && !snakeState" class="snake-hud cell-hud">
                    <template v-if="paintTagValue">
                        <span class="paint-dot" :style="{ backgroundColor: paintColor }"></span>
                        <span class="paint-hud-tag">{{ paintTagValue.value }}</span>
                        <span class="num">{{ brushSize }}×{{ brushSize }}</span>
                        <span class="snake-hint">{{ $t('map.paint_hint') }}</span>
                    </template>
                    <template v-else>
                        <i class="bi bi-brush"></i>
                        <span class="snake-hint">{{ $t('map.paint_pick_tag') }}</span>
                    </template>
                </div>

                <div v-if="snakeState" class="snake-hud">
                    <i class="bi bi-controller"></i>
                    <NumText keypath="map.snake.score" :values="{ score: snakeScore }" />
                    <span class="snake-hint">{{ $t('map.snake.' + (snakeState === 'running' ? 'hint' : snakeState)) }}</span>
                </div>

                <div v-if="atlasUnusable" class="atlas-empty">
                    <i class="bi bi-grid-3x3-gap atlas-empty-icon"></i>
                    <div class="atlas-empty-title">
                        {{ media.hasAtlas ? $t('map.atlas_empty') : $t('map.atlas_none_title') }}
                    </div>
                    <div class="atlas-empty-text">{{ $t('map.atlas_none') }}</div>
                    <template v-if="media.atlasTask">
                        <div class="atlas-empty-progress">
                            <span>{{ $t('map.atlas_generating') }}</span>
                            <span class="num">{{ media.atlasTaskPercent }}%</span>
                        </div>
                        <div class="atlas-bar"><div :style="{ width: media.atlasTaskPercent + '%' }"></div></div>
                    </template>
                    <button v-else class="atlas-generate" :disabled="media.atlasRequested" @click="media.generateAtlas()">
                        {{ media.hasAtlas ? $t('map.atlas_regenerate') : $t('map.atlas_generate') }}
                    </button>
                </div>

                <div v-else-if="noMaps" class="atlas-empty">
                    <i class="bi bi-boxes atlas-empty-icon"></i>
                    <div class="atlas-empty-title">{{ $t('map.no_map') }}</div>
                    <div class="atlas-empty-text">{{ $t('map.no_map_help') }}</div>
                </div>

                <div v-else-if="atlasLoadDeferred" class="atlas-empty">
                    <i class="bi bi-images atlas-empty-icon"></i>
                    <div class="atlas-empty-title">{{ $t('map.atlas_deferred_title') }}</div>
                    <div class="atlas-empty-text">
                        <NumText keypath="map.atlas_deferred" :values="{ count: media.atlasCoverage.total.toLocaleString() }" />
                    </div>
                    <button class="atlas-generate" @click="loadDeferredAtlas">{{ $t('map.atlas_load') }}</button>
                </div>

                <div v-else-if="prepSteps" class="atlas-empty">
                    <div class="atlas-empty-title">{{ $t('map.prep_loading') }}</div>
                    <div v-if="prepBuilding" class="atlas-empty-text">{{ $t('map.prep_building') }}</div>
                    <template v-else>
                        <div class="atlas-empty-progress">
                            <span>{{ $t('map.prep_loading_text') }}</span>
                            <span class="num">{{ prepPercent }}%</span>
                        </div>
                        <div class="atlas-bar"><div :style="{ width: prepPercent + '%' }"></div></div>
                    </template>
                </div>

                <div v-else-if="layout == 'timeline' && !timeProperty" class="atlas-empty">
                    <i class="bi bi-clock-history atlas-empty-icon"></i>
                    <div class="atlas-empty-title">{{ $t('map.no_time_property_title') }}</div>
                    <div class="atlas-empty-text">{{ $t('map.no_time_property') }}</div>
                </div>

                <div v-else-if="noMatch" class="atlas-empty">
                    <i class="bi bi-funnel atlas-empty-icon"></i>
                    <div class="atlas-empty-title">{{ $t('map.no_match_title') }}</div>
                    <div class="atlas-empty-text">{{ $t('map.no_match') }}</div>
                </div>

                </div>

                <div v-if="hasSidePanel && !props.mapOptions.sidePanelCollapsed" class="side-panel"
                    :style="{ flexBasis: sidePanelWidth + 'px' }">
                    <div class="side-panel-resizer" @pointerdown="startSidePanelResize"></div>
                    <template v-if="showMinimap">
                        <div class="section-header" :class="{ collapsed: props.mapOptions.minimapCollapsed }"
                            @click="props.mapOptions.minimapCollapsed = !props.mapOptions.minimapCollapsed">
                            <i class="bi section-chevron" :class="props.mapOptions.minimapCollapsed ? 'bi-chevron-right' : 'bi-chevron-down'"></i>
                            <span class="flex-grow-1">{{ $t('map.minimap') }}</span>
                            <WithToolTip message="map.collapse_panel">
                                <div class="panel-toggle" @click.stop="props.mapOptions.sidePanelCollapsed = true">
                                    <i class="bi bi-layout-sidebar-inset-reverse"></i>
                                </div>
                            </WithToolTip>
                        </div>
                        <Minimap v-if="!props.mapOptions.minimapCollapsed" :renderer="renderer" :points="points"
                            :version="pointsVersion" :point-size="imageWorldSize(props.imageSize)" />
                    </template>

                    <template v-if="hoverImage || showMinimap">
                        <div class="section-header" :class="{ collapsed: props.mapOptions.previewCollapsed }"
                            @click="props.mapOptions.previewCollapsed = !props.mapOptions.previewCollapsed">
                            <i class="bi section-chevron" :class="props.mapOptions.previewCollapsed ? 'bi-chevron-right' : 'bi-chevron-down'"></i>
                            <span class="flex-grow-1">{{ $t('map.preview') }}</span>
                            <WithToolTip v-if="findTarget" message="map.find.reveal">
                                <div class="group-action-btn" @click.stop="revealFindTarget()">
                                    <i class="bi bi-magic"></i>
                                </div>
                            </WithToolTip>
                            <WithToolTip v-if="showMinimap" :message="findTarget ? 'map.find.stop' : 'map.find.play'">
                                <div class="group-action-btn" @click.stop="findTarget ? stopFind() : startFind()">
                                    <i class="bi" :class="findTarget ? 'bi-stop-fill' : 'bi-play-fill'"></i>
                                </div>
                            </WithToolTip>
                        </div>
                        <template v-if="!props.mapOptions.previewCollapsed">
                            <InstanceData v-if="findTarget" :instance-ids="[findTarget.id]" :prop-ids="[]">
                                <div class="group-inspector find-target" :class="findFeedback ? 'find-' + findFeedback : ''">
                                    <CenteredImage :instance-id="findTarget.id" :width="previewSize.width" :height="previewSize.height" />
                                    <span class="find-hint">{{ $t('map.find.hint') }}</span>
                                    <span class="section-count num">
                                        {{ $t('map.find.score', { score: findScore, misses: findMisses }) }}
                                    </span>
                                </div>
                            </InstanceData>
                            <InstanceData v-else-if="hoverImage" :instance-ids="[hoverImage.id]" :prop-ids="[]">
                                <div class="group-inspector">
                                    <Zoomable :image="hoverImage">
                                        <CenteredImage :instance-id="hoverImage.id" :width="previewSize.width" :height="previewSize.height" />
                                    </Zoomable>
                                </div>
                            </InstanceData>
                            <div v-else class="group-inspector find-hint">{{ $t('map.find.hover_hint') }}</div>
                        </template>
                    </template>

                    <template v-if="mouseMode == 'paint'">
                        <div class="section-header" :class="{ collapsed: props.mapOptions.paintCollapsed }"
                            @click="props.mapOptions.paintCollapsed = !props.mapOptions.paintCollapsed">
                            <i class="bi section-chevron" :class="props.mapOptions.paintCollapsed ? 'bi-chevron-right' : 'bi-chevron-down'"></i>
                            <span class="flex-grow-1">{{ $t('map.paint_title') }}</span>
                        </div>
                        <div v-if="!props.mapOptions.paintCollapsed" class="paint-body">
                            <div v-if="!paintProperties.length" class="find-hint">{{ $t('map.paint_no_property') }}</div>
                            <template v-else>
                                <select class="paint-input" :value="paintProperty?.id ?? ''"
                                    @change="choosePaintProperty(Number(($event.target as HTMLSelectElement).value))">
                                    <option v-for="p in paintProperties" :key="p.id" :value="p.id">{{ p.name }}</option>
                                </select>
                                <!-- The tag editor used under the images: search, create on the fly, colour.
                                     One tag at a time; its badge's cross clears it. -->
                                <TagInput v-if="paintProperty" :key="paintProperty.id" class="paint-tags"
                                    :property="paintProperty" :model-value="paintTagValue ? [paintTagValue.id] : []"
                                    :force-mono="true" :can-create="true" :can-customize="true" :max-height="150"
                                    :placeholder="$t('tag_menu_hint')"
                                    @update:model-value="(v: number[]) => props.mapOptions.paintTagId = v[0] ?? null" />
                                <div v-if="paintRecoConfig && canSuggest" class="paint-suggest">
                                    <div class="d-flex align-items-center">
                                        <i class="bi bi-stars me-1"></i>
                                        <span class="flex-grow-1">{{ $t('map.suggest.title') }}</span>
                                        <span v-if="suggestionsLoading" class="spinner-border spinner-border-sm"></span>
                                    </div>
                                    <template v-if="paintTagValue">
                                        <label class="suggest-row">
                                            <span class="flex-grow-1">{{ $t('map.suggest.count') }}</span>
                                            <input type="number" class="suggest-num" min="1" :max="MAX_SUGGESTED_IMAGES"
                                                :value="suggestedImageCount(paintRecoConfig)"
                                                @change="e => recommendation.setImageCount(paintProperty!.id, Number((e.target as HTMLInputElement).value))" />
                                        </label>
                                        <div class="suggest-row">
                                            <span>{{ $t('map.suggest.text') }}</span>
                                            <input type="range" class="flex-grow-1 mx-1" min="0" max="1" step="0.05"
                                                :value="shownVisualWeight" :disabled="paintRecoConfig.visualWeight == null"
                                                @change="setSuggestionWeight" />
                                            <span>{{ $t('map.suggest.images') }}</span>
                                        </div>
                                        <label class="suggest-row">
                                            <input type="checkbox" class="me-1" :checked="paintRecoConfig.visualWeight == null"
                                                @change="e => setAutoWeight((e.target as HTMLInputElement).checked)" />
                                            <span class="flex-grow-1">{{ $t('map.suggest.auto') }}</span>
                                        </label>
                                        <button type="button" class="suggest-accept" :disabled="!suggestionPoints.length"
                                            @click="acceptSuggestions">
                                            {{ $t('map.suggest.accept', { n: suggestionPoints.length }) }}
                                        </button>
                                    </template>
                                    <div v-else class="find-hint">{{ $t('map.suggest.pick_tag') }}</div>
                                </div>
                                <div v-else-if="canSuggestProperty && !paintRecoConfig" class="find-hint">
                                    {{ $t('map.suggest.off_hint') }}
                                </div>
                            </template>
                        </div>
                    </template>

                    <template v-if="leaves.length">
                        <div class="section-header" :class="{ collapsed: props.mapOptions.groupsCollapsed }"
                            @click="props.mapOptions.groupsCollapsed = !props.mapOptions.groupsCollapsed">
                            <i class="bi section-chevron" :class="props.mapOptions.groupsCollapsed ? 'bi-chevron-right' : 'bi-chevron-down'"></i>
                            <span class="flex-grow-1">{{ $t('map.groups') }}</span>
                            <WithToolTip v-if="hasClusters" message="btn.clear-all-clusters">
                                <div class="group-action-btn danger-btn me-1" @click.stop="props.collection.clearCustomGroups(true)">
                                    <i class="bi bi-x-lg"></i>
                                </div>
                            </WithToolTip>
                            <span class="section-count num">{{ leaves.length }}</span>
                        </div>
                        <div v-if="!props.mapOptions.groupsCollapsed" class="group-list-tools">
                            <input v-model="groupSearch" class="group-search" type="search" :placeholder="$t('map.group_search')" />
                        </div>
                        <!-- Virtualised: a clustering can produce thousands of leaves. Rows are a fixed
                             GROUP_ROW_HEIGHT (the 2px gap lives inside the row's slot). -->
                        <RecycleScroller v-if="!props.mapOptions.groupsCollapsed" class="group-list-body group-list-virtual"
                            :items="shownLeaves" key-field="id" :item-size="GROUP_ROW_HEIGHT" :buffer="GROUP_ROW_HEIGHT * 10">
                            <template v-slot="{ item: leaf }">
                            <div class="group-row" :style="{ height: GROUP_ROW_HEIGHT + 'px' }">
                            <div class="group-item"
                                :class="{ active: selectedGroupIds.has(leaf.id) }" @click="toggleGroupSelection(leaf, $event)">
                                <div class="group-color" :style="{ backgroundColor: leaf.color }"></div>
                                <PropertyValueVue v-if="leaf.value" class="group-name" :value="leaf.value" />
                                <span v-else class="group-name">{{ leaf.name }}</span>
                                <span class="group-count num">{{ leaf.points.length }}</span>
                                <div class="group-actions" @click.stop>
                                    <WithToolTip message="btn.goto-group">
                                        <div class="group-action-btn" @click="focusGroup(leaf)">
                                            <i class="bi bi-crosshair"></i>
                                        </div>
                                    </WithToolTip>
                                    <div class="group-action-btn cluster-btn">
                                        <ActionButton2 action="group" :no-border="true" :defer="true"
                                            :busy="props.collection.isClustering(leaf.id)"
                                            @submit="(req: ClusterRequest) => props.collection.cluster(leaf.id, req)">
                                            <i class="bi bi-intersect"></i>
                                        </ActionButton2>
                                    </div>
                                    <WithToolTip v-if="leaf.clusterParentId != null" message="btn.close-clusters">
                                        <div class="group-action-btn danger-btn" @click="removeClusters(leaf.clusterParentId)">
                                            <i class="bi bi-x-lg"></i>
                                        </div>
                                    </WithToolTip>
                                </div>
                            </div>
                            </div>
                            </template>
                        </RecycleScroller>
                    </template>
                    <!-- No grouping yet: offer to cluster the whole collection (the root). -->
                    <template v-else-if="props.collection.result?.root">
                        <div class="section-header no-toggle">
                            <span class="flex-grow-1">{{ $t('map.groups') }}</span>
                        </div>
                        <div class="group-list-body">
                            <div class="group-item cluster-all cluster-btn">
                                <ActionButton2 action="group" :no-border="true" :defer="true"
                                    :busy="props.collection.isClustering(props.collection.result.root.id)"
                                    @submit="(req: ClusterRequest) => props.collection.cluster(props.collection.result.root.id, req)">
                                    <i class="bi bi-intersect me-1"></i>{{ $t('map.cluster_all') }}
                                </ActionButton2>
                            </div>
                        </div>
                    </template>
                </div>
        </div>
    </div>
</template>

<style scoped>
.with-time-axis .snake-hud {
    bottom: 46px;
}

.main-layout {
    display: flex;
    flex-direction: column;
    height: 100%;
    width: 100%;
    overflow: hidden;
}

.map-view-container {
    display: flex;
    flex-direction: row;
    flex-grow: 1;
    min-width: 0;
    overflow: hidden;
    position: relative;
}

.map-container {
    width: 100%;
    height: 100%;
    z-index: 1;
    position: absolute;
}

.canvas-wrapper {
    width: 100%;
    height: 100%;
    background-color: var(--bg-primary);
}

.floating-toolbar {
    position: absolute;
    left: 50%;
    top: 20px;
    transform: translateX(-50%);
    z-index: 2;
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 4px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.tool {
    color: var(--text-primary);
    line-height: 100%;
    padding: 6px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    transition: all 0.2s ease;
    display: flex;
    align-items: center;
    justify-content: center;
}

.tool:hover {
    background-color: var(--hover-bg);
}

.selected,
.selected:hover {
    color: var(--text-inverse);
    background-color: var(--primary);
}

.map-body {
    display: flex;
    flex-direction: row;
    flex-grow: 1;
    min-height: 0;
}

.panel-open {
    position: absolute;
    top: 20px;
    right: 20px;
    z-index: 2;
    padding: 4px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.panel-toggle {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border-radius: var(--radius-sm);
    color: var(--text-tertiary);
}

.panel-toggle:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

/* Drag zone on the panel's left edge. */
.side-panel-resizer {
    position: absolute;
    top: 0;
    bottom: 0;
    left: -3px;
    width: 6px;
    z-index: 3;
    cursor: col-resize;
}

.side-panel-resizer:hover {
    background-color: var(--primary);
    opacity: 0.4;
}

/* Right column beside the map (not over it): the canvas shrinks to make room. */
.side-panel {
    flex: 0 0 240px;
    position: relative;
    display: flex;
    flex-direction: column;
    background: var(--bg-primary);
    border-left: 1px solid var(--border-color);
    overflow-y: auto;
}

.section-header {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
    /* fixed height: headers with action buttons must not stand taller than plain ones */
    height: 34px;
    padding: 0 10px;
    font-size: 13px;
    font-weight: var(--font-weight-semibold);
    color: var(--text-primary);
    border-bottom: 1px solid var(--border-color);
    cursor: pointer;
    user-select: none;
}

.section-header:hover {
    background-color: var(--hover-bg);
}

.section-chevron {
    font-size: 11px;
    color: var(--text-tertiary);
}

.section-count {
    font-size: 12px;
    color: var(--text-tertiary);
}

.side-panel > :last-child {
    border-bottom: none;
}

.group-inspector {
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    padding: 10px;
    border-bottom: 1px solid var(--border-color);
}

.find-target {
    flex-direction: column;
    gap: 6px;
    transition: background-color 0.2s ease;
}

.find-hit {
    background-color: color-mix(in srgb, #2fb344 20%, transparent);
}

.find-miss {
    background-color: color-mix(in srgb, #d63939 20%, transparent);
}

.find-hint {
    font-size: 12px;
    color: var(--text-secondary);
    text-align: center;
}

.group-list-body {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 4px;
    border-bottom: 1px solid var(--border-color);
    flex: 1;
    min-height: 0;
    overflow-y: auto;
}

.group-list-tools {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
    padding: 4px;
    border-bottom: 1px solid var(--border-color);
}

.group-search {
    flex: 1;
    min-width: 0;
    height: 24px;
    padding: 0 6px;
    font-size: 12px;
    color: var(--text-primary);
    background: transparent;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    outline: none;
}

.group-search:focus {
    border-color: var(--primary);
}

.group-list-virtual {
    display: block;
}

.group-row {
    padding-bottom: 2px;
}

.group-item {
    height: 100%;
    /* shift-click selects a range of groups, not text */
    user-select: none;
    box-sizing: border-box;
    overflow: hidden;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px;
    border-radius: var(--radius-sm);
    cursor: pointer;
}

.group-item:hover {
    background-color: var(--hover-bg);
}

.group-item.active {
    background-color: var(--hover-bg);
    outline: 1px solid var(--primary);
    outline-offset: -1px;
}

.group-color {
    width: 12px;
    height: 12px;
    border-radius: 50%;
    flex-shrink: 0;
}

.group-name {
    flex: 1;
    min-width: 0;
    font-size: 13px;
    color: var(--text-primary);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.group-count {
    font-size: 11px;
    color: var(--text-tertiary);
    flex-shrink: 0;
}

.group-actions {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
    font-size: 13px;
}

.danger-btn:hover {
    color: var(--danger, #dc3545) !important;
}

.group-action-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 3px;
    border-radius: var(--radius-sm);
    color: var(--text-tertiary);
    cursor: pointer;
}

.group-action-btn:hover {
    background-color: var(--island-border);
    color: var(--text-primary);
}

.section-header.no-toggle {
    cursor: default;
}

.cluster-btn :deep(.b-box) {
    padding: 3px;
    margin: 0;
}

.atlas-empty {
    position: absolute;
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
    z-index: 2;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    width: 280px;
    padding: 20px;
    text-align: center;
    font-size: 13px;
    color: var(--text-primary);
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.atlas-empty-icon {
    font-size: 24px;
    color: var(--text-tertiary);
}

.atlas-empty-title {
    font-weight: var(--font-weight-semibold);
}

.atlas-empty-text {
    color: var(--text-secondary);
}

.atlas-empty-progress {
    display: flex;
    justify-content: space-between;
    align-self: stretch;
    margin-top: 6px;
    font-size: 12px;
}

.atlas-bar {
    align-self: stretch;
    height: 4px;
    border-radius: 2px;
    background: var(--border-color);
    overflow: hidden;
}

.atlas-bar > div {
    height: 100%;
    background: var(--primary);
    transition: width 0.2s ease;
}

.atlas-generate {
    margin-top: 8px;
    padding: 5px 12px;
    border: none;
    border-radius: var(--radius-sm);
    color: var(--text-inverse);
    background: var(--primary);
    cursor: pointer;
}

.atlas-generate:disabled {
    opacity: 0.6;
    cursor: default;
}

.snake-hud {
    position: absolute;
    left: 50%;
    bottom: 20px;
    transform: translateX(-50%);
    z-index: 2;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 6px 12px;
    font-size: 13px;
    color: var(--text-primary);
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.snake-hint {
    color: var(--text-secondary);
}

/* Lets the cell tool work under it. */
.cell-hud {
    pointer-events: none;
}

.paint-dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    flex-shrink: 0;
}

.paint-hud-tag {
    font-weight: var(--font-weight-semibold);
}

.paint-body {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 6px;
    border-bottom: 1px solid var(--border-color);
    /* sized by its content (the tag list caps its own height): shrinking it let the list spill
       over the next section */
    flex-shrink: 0;
}

.paint-input {
    width: 100%;
    padding: 3px 6px;
    font-size: 13px;
    color: var(--text-primary);
    background: var(--bg-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
}

/* The tag list scrolls itself (TagListScroller caps its height): no second scrollbar here. */
.paint-suggest {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 12px;
    color: var(--text-primary);
}

.suggest-row {
    display: flex;
    align-items: center;
    gap: 4px;
    margin: 0;
    color: var(--text-secondary);
}

.suggest-num {
    width: 52px;
    font-size: 12px;
    padding: 0 4px;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
}

.suggest-accept {
    padding: 3px 6px;
    font-size: 12px;
    color: var(--text-primary);
    background: var(--bg-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
}

.suggest-accept:disabled {
    opacity: 0.5;
}

.paint-tags {
    flex-shrink: 0;
    overflow: hidden;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
}

/* TagBadge takes its host's text size: pinned to the panel's scale, as in PropertyOptions. */
.paint-tags :deep(.tag-badge) {
    font-size: var(--font-size-xs);
    line-height: 18px;
}

.cursor-grab {
    cursor: grab;
}

.cursor-lasso {
    cursor: crosshair;
}
</style>
