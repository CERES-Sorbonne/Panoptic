/**
 * UI Store - Manages all UI state (panels, resizes, layout)
 * Persists UI preferences to backend (`layout`)
 */

import { defineStore } from 'pinia'
import { reactive, watch, ref } from 'vue'
import { apiGetUIData, apiSetUIData } from '../api/projectApi'
import { UIDataKeys } from '../models'
import { deepCopy } from '@/utils/utils'

export type BottomPanel = 'properties' | null

export interface PanelStates {
    leftPanelOpen: boolean
    rightPanelOpen: boolean
    showSplitView: boolean
    viewsLinked: boolean
    activeBottomPanel: BottomPanel
    groupExpansions: Record<number, boolean>
    folderExpansions: Record<number, boolean>
    sourceExpansions: Record<number, boolean>
    propertySelectionExpansions: Record<number, boolean>
}

export interface ResizeStates {
    splitRowSecondaryHeight: number
    splitColumnSecondaryWidth: number
    leftSidebarWidth: number
    foldersHeight: number
    propertiesHeight: number
}

export interface ScrollStates {
    leftPanelScrollX: number
    leftPanelScrollY: number
    rightPanelScrollX: number
    rightPanelScrollY: number
}

export const useUiStore = defineStore('uiStore', () => {
    const loaded = ref(false)

    const panelStates = reactive<PanelStates>({
        leftPanelOpen: true,
        rightPanelOpen: true,
        showSplitView: true,
        viewsLinked: false,
        activeBottomPanel: 'properties',
        groupExpansions: {},
        folderExpansions: {},
        sourceExpansions: {},
        propertySelectionExpansions: {}
    })

    const resizeStates = reactive<ResizeStates>({
        splitRowSecondaryHeight: 200,
        splitColumnSecondaryWidth: 300,
        leftSidebarWidth: 280,
        foldersHeight: 0.4,
        propertiesHeight: 250,
    })

    const scrollStates = reactive<ScrollStates>({
        leftPanelScrollX: 0,
        leftPanelScrollY: 0,
        rightPanelScrollX: 0,
        rightPanelScrollY: 0
    })

    // Watch for changes and save to backend (only after loaded)
    watch(() => ({
        panelStates: deepCopy(panelStates),
        resizeStates: deepCopy(resizeStates),
        scrollStates: deepCopy(scrollStates)
    }), async (layoutState) => {
        if (!loaded.value) return

        try {
            await apiSetUIData({ [UIDataKeys.LAYOUT]: layoutState })
        } catch (e) {
            console.error('[uiStore] layout not saved', e)
        }
    }, { deep: true })

    async function init() {
        try {
            const layout = (await apiGetUIData())[UIDataKeys.LAYOUT]
            if (layout) {
                if (layout.panelStates) {
                    Object.assign(panelStates, layout.panelStates)
                }
                if (layout.resizeStates) {
                    Object.assign(resizeStates, layout.resizeStates)
                }
                if (layout.scrollStates) {
                    Object.assign(scrollStates, layout.scrollStates)
                }
            }
        } catch (e) {
            console.error('[uiStore] layout not read', e)
        } finally {
            loaded.value = true
        }
    }

    type BooleanPanelKey = { [K in keyof PanelStates]: PanelStates[K] extends boolean ? K : never }[keyof PanelStates]

    function setPanelState(key: BooleanPanelKey, value: boolean) {
        panelStates[key] = value
    }

    function setResizeState(key: keyof ResizeStates, value: number) {
        resizeStates[key] = value
    }

    function setScrollState(key: keyof ScrollStates, value: number) {
        scrollStates[key] = value
    }

    function reset() {
        Object.assign(panelStates, {
            leftPanelOpen: true,
            rightPanelOpen: true,
            showSplitView: true,
            viewsLinked: false,
            activeBottomPanel: 'properties',
            groupExpansions: {},
            folderExpansions: {},
            sourceExpansions: {},
            propertySelectionExpansions: {}
        })
        Object.assign(resizeStates, {
            splitRowSecondaryHeight: 200,
            splitColumnSecondaryWidth: 300,
            leftSidebarWidth: 280,
            foldersHeight: 0.4,
            propertiesHeight: 250,
        })
        Object.assign(scrollStates, {
            leftPanelScrollX: 0,
            leftPanelScrollY: 0,
            rightPanelScrollX: 0,
            rightPanelScrollY: 0
        })
        loaded.value = false
    }

    return {
        // State
        loaded,
        panelStates,
        resizeStates,
        scrollStates,
        // Functions
        init,
        setPanelState,
        setResizeState,
        setScrollState,
        reset
    }
})
