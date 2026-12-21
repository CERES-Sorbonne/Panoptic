/**
 * Main Store for Panoptic
 * Keeps all the raw data loaded from the Backend as a global truth
 * Main interface to modify data
 */

import { defineStore } from "pinia";
import { computed, nextTick, reactive, ref } from "vue";
import { ExecuteActionPayload, PluginDescription, ProjectSettings, ScoreInterval, StatusUpdate, UIDataKeys, UiState, ProjectState, TaskState } from "../models";
import { apiUploadPropFile, apiGetPluginsInfo, apiSetPluginParams, apiStartPlugin, apiStopPlugin, apiStopTask, apiDismissTask, apiDismissFinishedTasks, apiGetActions, apiCallActions, apiSetSettings, apiGetUIData, apiSetUIData, apiGetProjectState } from "../api/projectApi";
import { deepCopy } from "@/utils/utils";
import { useDataStore } from "./dataStore";
import { useMediaStore } from "./mediaStore";
import { usePanopticStore } from "./panopticStore";
import { useTabStore } from "./tabStore";
import { useI18n } from 'vue-i18n';
import { useActionStore } from "./actionStore";
import { useUiStore } from "./uiStore";
import { useProjectLoadStore } from "./projectLoadStore";

console.log('[projectStore] Module loaded')

export const softwareUiVersion = 2

export const useProjectStore = defineStore('projectStore', () => {
    const dataStore = useDataStore()
    const mediaStore = useMediaStore()
    const tabStore = useTabStore()
    const actionStore = useActionStore()
    const { locale } = useI18n();

    const loaded = ref(false)
    const showTutorial = ref(false)
    const state = ref<ProjectState>()
    const uiState = ref<UiState>()

    const isImportingImages = computed(() => {
        if (!state.value.tasks) return false
        return state.value.tasks.some(t => t.id.includes('ImportImageTask'))
    })

    // =======================
    // =======Functions=======
    // =======================

    async function init() {
        if (loaded.value) {
            console.log('[projectStore] Already loaded, skipping init')
            return
        }
        console.log('[projectStore] init starting')

        const panoptic = usePanopticStore()
        if (!panoptic.isProjectLoaded) {
            console.log('[projectStore] Project not loaded, skipping init')
            return
        }
        const projectId = panoptic.connectionState?.connectedProject
        if (!projectId) {
            console.log('[projectStore] No projectId, skipping init')
            return
        }
        console.log('[projectStore] projectId:', projectId)
        // each step shows on the loading screen; a failure is shown there too
        const progress = useProjectLoadStore()
        progress.planFront('state', 'ui_state', 'data', 'vectors', 'interface', 'tabs', 'tree', 'history', 'actions')
        try {
            state.value = await progress.track('state', () => apiGetProjectState())
            await progress.track('ui_state', () => loadUiState())

            if (localStorage.getItem('tutorialFinished') != 'true') {
                showTutorial.value = true
            }

            loaded.value = true
            const uiStore = useUiStore()
            await Promise.all([
                dataStore.init(),
                progress.track('vectors', () => mediaStore.init()),
                progress.track('interface', () => uiStore.init()),
            ])
            await progress.track('actions', () => actionStore.init())
        } catch (e: any) {
            console.error('[projectStore] Error during store init:', e)
            progress.fail(e?.response?.data?.message || e?.message || String(e))
            return
        }
        progress.reset()

        // usePanopticStore().showModal(ModalId.TAG, {})
    }

    function importState(st: ProjectState) {
        state.value = st
        console.log('import state', st)
        if (state.value) {
            actionStore.init()
        }

    }

    function clear() {
        loaded.value = false
        state.value = undefined
        uiState.value = undefined


        dataStore.clear()
        mediaStore.clear()
        tabStore.clear()
        actionStore.clear()

    }

    async function reload() {
        await nextTick()
        init()
    }

    async function uploadPropFile(file: any) {
        const res = await apiUploadPropFile(file)
        init()
        return res
    }

    async function setPluginParams(plugin: string, params: any) {
        state.value.plugins = await apiSetPluginParams(plugin, params)
    }

    async function call(req: ExecuteActionPayload) {
        const res = await apiCallActions(req)
        if (!res) return
        if (res.notifs) {
            const panoptic = usePanopticStore()
            panoptic.notify(res.notifs)
        }
        if (res.commit) {
            dataStore.applyCommit(res.commit)
            if (res.commit.properties) {
                // TODO: see if need fix
                // res.commit.properties.forEach(p => getTab().visibleProperties[p.id] = true)
            }
        }
        return res
    }

    async function updateSettings(settings: ProjectSettings) {
        const res = await apiSetSettings(settings)
    }

    async function loadUiState() {
        const res = await apiGetUIData(UIDataKeys.STATE)
        if (res) {
            uiState.value = res

            if (uiState.value.lang) {
                locale.value = uiState.value.lang
            }
        }

        correctUiState()
    }

    function correctUiState() {
        if (!uiState.value) {
            uiState.value = { similarityIntervals: {}, similarityImageSize: 0 }
        }
        if (!uiState.value.similarityIntervals) {
            uiState.value.similarityIntervals = {}
        }
        if (!uiState.value.similarityImageSize) {
            uiState.value.similarityImageSize = 70
        }
    }

    async function setLang(lang: string) {
        uiState.value.lang = lang
        await saveUiState()
    }

    async function saveUiState() {
        await apiSetUIData(UIDataKeys.STATE, uiState.value)
    }

    async function updateScoreInterval(funcId: string, interval: ScoreInterval) {
        uiState.value.similarityIntervals[funcId] = deepCopy(interval)
        await saveUiState()
    }

    function getTask(id: string): TaskState | null {
        return state.value?.tasks?.find(t => t.id === id) ?? null
    }

    let _wasImporting = false
    function importTasks(tasks: TaskState[]) {
        if (!state.value) return
        state.value.tasks = tasks

        // Folders are structural (not delta-synced). Refresh the folder tree + counts on
        // both edges of an import: at the start to surface the newly created folders, and
        // at the end to update their (now complete) instance counts.
        const importing = tasks.some(t => t.id.includes('Import') && t.running)
        if (importing !== _wasImporting) {
            _wasImporting = importing
            dataStore.reloadFolders()
        }
    }

    function importSettings(settings: ProjectSettings) {
        state.value.settings = settings
    }

    async function fetchPluginsInfo() {
        if (!state.value) return
        state.value.plugins = await apiGetPluginsInfo()
        await actionStore.reload()
    }

    // The backend sends `plugins_info` once the plugin is stopped or loaded,
    // which refetches the plugins and their actions.
    async function stopPlugin(name: string) {
        state.value.plugins = await apiStopPlugin(name)
    }

    async function startPlugin(name: string) {
        state.value.plugins = await apiStartPlugin(name)
    }

    // Task changes come back through the `tasks` socket event.
    async function stopTask(id: string) {
        await apiStopTask(id)
    }

    async function dismissTask(id: string) {
        await apiDismissTask(id)
    }

    async function dismissFinishedTasks() {
        await apiDismissFinishedTasks()
    }

    return {
        // variables
        state, uiState,
        // computed
        isImportingImages,
        // functions
        init, clear, importState, importSettings,
        updateSettings,
        uploadPropFile,
        setPluginParams, saveUiState,
        call, importTasks, getTask,
        fetchPluginsInfo, stopPlugin, startPlugin,
        stopTask, dismissTask, dismissFinishedTasks,
        updateScoreInterval,
        // setActionFunctions, hasGroupFunction, hasSimilaryFunction,
        reload,
        showTutorial, setLang, loaded
    }

})
