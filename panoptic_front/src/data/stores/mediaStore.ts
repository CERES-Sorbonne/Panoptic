import { defineStore } from 'pinia'
import { computed, ref, shallowRef, triggerRef, watch } from 'vue'
import { useProjectStore } from './projectStore'
import { Job, MapIndex, VectorType, isJobActive } from '../models'
import {
    apiDeleteMap, apiDeleteVectorType, apiGetMapPoints, apiGetVectorStats, apiGetVectorTypes, apiListMaps,
} from '../api/projectApi'

/** What is computed from the images: the vectors and the maps. */
export const useMediaStore = defineStore('mediaStore', () => {

    const vectorTypes = ref<VectorType[]>([])
    // `types`: the vectors stored for each type
    const vectorStats = ref<{ contents: number, types: Record<number, number> }>({ contents: 0, types: {} })
    // Whether `vectorStats` was loaded for this project: before that its zeros mean nothing
    const vectorStatsFetched = ref(false)
    const maps        = shallowRef<MapIndex>({})
    const mapsFetched  = ref(false)

    const hasMaps  = computed(() => Object.values(maps.value).length > 0)

    // Unfinished compute job of each vector type, by vector type id. Comes from the job list, so
    // it survives page reloads and includes jobs the plugin queued by itself.
    const vectorTasks = computed(() => {
        const res: Record<number, Job> = {}
        for (const j of useProjectStore().jobs) {
            if (j.vectorTypeId != null && isJobActive(j)) res[j.vectorTypeId] = j
        }
        return res
    })

    function vectorTask(typeId: number): Job | null {
        return vectorTasks.value[typeId] ?? null
    }

    // For each vector job, by id: the part of its `done` that `vectorStats` already counts. Set
    // to the job's `done` at each stats reload. A job without an entry is counted in full while
    // it runs, and not at all once it is finished.
    let statsCountedDone: Record<string, number> = {}

    // Vectors stored for a vector type: the loaded stats plus what its jobs wrote since.
    // Compute jobs only count vectors once they are written, so this matches the database.
    function vectorCount(typeId: number): number {
        let count = vectorStats.value.types[typeId] ?? 0
        for (const j of useProjectStore().jobs) {
            if (j.vectorTypeId !== typeId) continue
            const counted = statsCountedDone[j.id]
            if (counted !== undefined) count += j.done - counted
            else if (isJobActive(j)) count += j.done
        }
        return Math.min(count, vectorStats.value.contents)
    }

    // Reload the vector counts when a compute job finishes (or is dismissed). Until the reload
    // returns, the finished job still adds its vectors to the old counts.
    watch(() => Object.values(vectorTasks.value).map(t => t.id), (ids, oldIds) => {
        const gone = oldIds?.filter(id => !ids.includes(id)) ?? []
        if (!gone.length) return
        gone.forEach(id => statsCountedDone[id] ??= 0)
        updateVectorStats()
    })

    async function updateVectorTypes() {
        vectorTypes.value = (await apiGetVectorTypes()).vectorTypes
    }

    async function deleteVectorType(id: number) {
        await apiDeleteVectorType(id)
        await updateVectorTypes()
    }

    async function updateVectorStats() {
        const stats = await apiGetVectorStats()
        const counted: Record<string, number> = {}
        for (const j of useProjectStore().jobs) {
            if (j.vectorTypeId != null) counted[j.id] = j.done
        }
        statsCountedDone = counted
        vectorStats.value = stats
        vectorStatsFetched.value = true
    }

    async function loadMaps() {
        const old = maps.value
        maps.value = Object.fromEntries((await apiListMaps()).map(m => [m.id, { ...m, data: old[m.id]?.data }]))
        mapsFetched.value = true
    }

    async function loadMapData(mapId: number) {
        const data = await apiGetMapPoints(mapId)
        if (!maps.value[mapId]) return
        maps.value[mapId].data = data
        triggerRef(maps)
    }

    async function deleteMap(mapId: number) {
        await apiDeleteMap(mapId)
        await loadMaps()
    }

    /** The backend changed the vectors, their types or the maps. */
    async function refresh() {
        await Promise.all([
            updateVectorTypes(),
            mapsFetched.value ? loadMaps() : undefined,
            vectorStatsFetched.value ? updateVectorStats() : undefined,
        ])
    }

    async function init() {
        await updateVectorTypes()
    }

    function clear() {
        vectorTypes.value = []
        vectorStats.value = { contents: 0, types: {} }
        vectorStatsFetched.value = false
        statsCountedDone = {}
        maps.value        = {}
        mapsFetched.value = false
    }

    return {
        vectorTypes, vectorStats, vectorStatsFetched, vectorTasks, maps, mapsFetched, hasMaps,
        init, clear, refresh, vectorTask, vectorCount,
        updateVectorTypes, deleteVectorType, updateVectorStats,
        loadMaps, loadMapData, deleteMap,
    }
})
