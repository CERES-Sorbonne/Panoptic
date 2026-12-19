/**
 * Automatic tag recommendation for tag / multi-tag properties.
 * The config (per property) is stored in the project's ui data; the ranking itself is done by a
 * plugin action registered with the `tag_recommendation` hook (PanopticML: text embeddings of the
 * tags compared with the image vectors).
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { FunctionDescription, NotifType, UIDataKeys, VectorType } from "../models";
import { apiCallActions, apiGetUIData, apiSetUIData } from "../api/projectApi";
import { objValues } from "../lib/builders";
import { useActionStore } from "./actionStore";
import { useMediaStore } from "./mediaStore";
import { usePanopticStore } from "./panopticStore";
import { sourceFromFunction } from "@/utils/utils";
import { i18n } from "@/locales/i18n";

export const TAG_RECOMMENDATION_HOOK = 'tag_recommendation'
// images to suggest for a tag, in the map's tag brush
export const TAG_IMAGE_SUGGESTION_HOOK = 'tag_image_suggestion'

export interface TagRecommendationConfig {
    functionId: string
    vecType: VectorType
    // how many of the closest tags are put first (older configs have none)
    count?: number
    // tag brush: images suggested, and weight of the visual similarity (0..1, unset: automatic)
    imageCount?: number
    visualWeight?: number | null
}

export const DEFAULT_RECOMMENDATION_COUNT = 5
export const MAX_RECOMMENDATION_COUNT = 50

export function recommendationCount(cfg: TagRecommendationConfig) {
    return cfg.count ?? DEFAULT_RECOMMENDATION_COUNT
}

export const DEFAULT_SUGGESTED_IMAGES = 30
export const MAX_SUGGESTED_IMAGES = 200

export function suggestedImageCount(cfg: TagRecommendationConfig) {
    return cfg.imageCount ?? DEFAULT_SUGGESTED_IMAGES
}

export interface ImageSuggestion {
    sha1: string
    score: number
    // the tagged image it resembles most, none when suggested from the tag name alone
    anchor: string | null
}

export interface ImageSuggestions {
    suggestions: ImageSuggestion[]
    // weight the visual similarity was given (automatic or not)
    visualWeight: number
    tagged: number
}

export type TagScores = { [tagId: number]: number }

// lazy, so a cluster card does not build its id list on every render
export type InstanceIdsSource = number[] | (() => number[])

const CACHE_TTL = 2 * 60 * 1000
const CACHE_SIZE = 50

export const useTagRecommendationStore = defineStore('tagRecommendationStore', () => {
    const config = ref<{ [propertyId: number]: TagRecommendationConfig }>({})
    let loaded: Promise<void> | undefined
    const cache = new Map<string, { at: number, scores: Promise<TagScores | undefined> }>()

    const functions = computed<FunctionDescription[]>(() => {
        const actions = useActionStore()
        return objValues(actions.index).filter(f => f.hooks.includes(TAG_RECOMMENDATION_HOOK))
    })

    function ensureLoaded() {
        if (!loaded) {
            loaded = apiGetUIData(UIDataKeys.TAG_RECOMMENDATION)
                .then(res => { config.value = res ?? {} })
                .catch(() => { loaded = undefined })
        }
        return loaded
    }

    // A config whose action or vector type has gone (plugin stopped, vector type deleted) is off.
    function getConfig(propertyId: number): TagRecommendationConfig | undefined {
        const cfg = config.value[propertyId]
        if (!cfg || !functions.value.some(f => f.id == cfg.functionId)) return undefined
        if (!useMediaStore().vectorTypes.some(v => v.id == cfg.vecType?.id)) return undefined
        return cfg
    }

    function vectorCount(v: VectorType) {
        return useMediaStore().vectorStats.count[v.id] ?? 0
    }

    // Vector types made by a model, whichever plugin instance made them (the same plugin
    // registered under another name reads them too), those with the most vectors first.
    function vectorTypes(): VectorType[] {
        return useMediaStore().vectorTypes.filter(v => v.params?.model).sort((a, b) => vectorCount(b) - vectorCount(a))
    }

    async function save() {
        cache.clear()
        await apiSetUIData(UIDataKeys.TAG_RECOMMENDATION, config.value)
    }

    async function enable(propertyId: number, vecType?: VectorType) {
        await ensureLoaded()
        const fn = functions.value[0]
        if (!fn) return
        const types = vectorTypes()
        const type = vecType ?? types.find(v => v.id == config.value[propertyId]?.vecType?.id) ?? types[0]
        if (!type) {
            usePanopticStore().notify({ type: NotifType.ERROR, name: 'TagRecommendation', message: i18n.global.t('tag_recommendation.no_vector_type') })
            return
        }
        config.value = { ...config.value, [propertyId]: { ...config.value[propertyId], functionId: fn.id, vecType: type } }
        await save()
        // embeds the tags right away, and reports a model that cannot handle text
        const res = await call(propertyId, [])
        if (res?.notifs?.length) {
            usePanopticStore().notify(res.notifs)
        }
    }

    // Settings that do not change the tag scores: the cache is kept.
    async function update(propertyId: number, patch: Partial<TagRecommendationConfig>) {
        const cfg = config.value[propertyId]
        if (!cfg) return
        config.value = { ...config.value, [propertyId]: { ...cfg, ...patch } }
        await apiSetUIData(UIDataKeys.TAG_RECOMMENDATION, config.value)
    }

    function clampCount(value: number, max: number) {
        return Number.isFinite(value) ? Math.min(max, Math.max(1, Math.round(value))) : undefined
    }

    async function setCount(propertyId: number, count: number) {
        const cfg = config.value[propertyId]
        const clamped = clampCount(count, MAX_RECOMMENDATION_COUNT)
        if (!cfg || clamped == undefined || clamped == recommendationCount(cfg)) return
        await update(propertyId, { count: clamped })
    }

    async function setImageCount(propertyId: number, count: number) {
        const cfg = config.value[propertyId]
        const clamped = clampCount(count, MAX_SUGGESTED_IMAGES)
        if (!cfg || clamped == undefined || clamped == suggestedImageCount(cfg)) return
        await update(propertyId, { imageCount: clamped })
    }

    async function setVisualWeight(propertyId: number, weight: number | null) {
        const value = weight == null ? null : Math.min(1, Math.max(0, weight))
        await update(propertyId, { visualWeight: value })
    }

    // The image suggestion action of the plugin that does the tag recommendation.
    function suggestionFunction(propertyId: number): FunctionDescription | undefined {
        const cfg = getConfig(propertyId)
        if (!cfg) return undefined
        const source = sourceFromFunction(cfg.functionId)
        const actions = useActionStore()
        return objValues(actions.index).find(f => f.hooks.includes(TAG_IMAGE_SUGGESTION_HOOK) && sourceFromFunction(f.id) == source)
    }

    /** Images (among instanceIds) to suggest for a tag, or undefined when off or failed. */
    async function suggestImages(propertyId: number, tagId: number, instanceIds: number[]): Promise<ImageSuggestions | undefined> {
        await ensureLoaded()
        const fn = suggestionFunction(propertyId)
        if (!fn || !instanceIds.length) return undefined
        const cfg = getConfig(propertyId)
        const res = await apiCallActions({
            function: fn.id,
            context: {
                instanceIds,
                uiInputs: {
                    tags: propertyId, vec_type: cfg.vecType, tag: tagId,
                    visual_weight: cfg.visualWeight ?? -1, max_results: suggestedImageCount(cfg),
                }
            }
        }).catch(() => undefined)
        const value = res?.value
        if (!value?.suggestions) return undefined
        return { suggestions: value.suggestions, visualWeight: value.visual_weight, tagged: value.tagged }
    }

    async function disable(propertyId: number) {
        await ensureLoaded()
        const { [propertyId]: _, ...rest } = config.value
        config.value = rest
        await save()
    }

    function call(propertyId: number, instanceIds: number[]) {
        const cfg = config.value[propertyId]
        return apiCallActions({
            function: cfg.functionId,
            context: { instanceIds, uiInputs: { tags: propertyId, vec_type: cfg.vecType } }
        })
    }

    /** Similarity score of each tag of the property with the images, or undefined when off. */
    async function recommend(propertyId: number, ids: InstanceIdsSource, tagCount: number): Promise<TagScores | undefined> {
        await ensureLoaded()
        const cfg = getConfig(propertyId)
        if (!cfg) return undefined
        const instanceIds = typeof ids === 'function' ? ids() : ids
        if (!instanceIds?.length) return undefined

        const key = [propertyId, cfg.vecType.id, tagCount, [...instanceIds].sort((a, b) => a - b).join(',')].join('|')
        const hit = cache.get(key)
        if (hit && Date.now() - hit.at < CACHE_TTL) return hit.scores

        // errors stay silent here: they were reported when the mode was enabled
        const scores = call(propertyId, instanceIds)
            .then(res => res?.value?.scores as TagScores | undefined)
            .catch(() => undefined)
        cache.set(key, { at: Date.now(), scores })
        if (cache.size > CACHE_SIZE) cache.delete(cache.keys().next().value)
        return scores
    }

    function clear() {
        config.value = {}
        loaded = undefined
        cache.clear()
    }

    return { config, functions, ensureLoaded, getConfig, vectorTypes, vectorCount, enable, setCount, setImageCount, setVisualWeight, suggestionFunction, suggestImages, disable, recommend, clear }
})
