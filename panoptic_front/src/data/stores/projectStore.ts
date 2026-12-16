/**
 * Main Store for Panoptic
 * Keeps all the raw data loaded from the Backend as a global truth
 * Main interface to modify data
 */

import { defineStore } from "pinia";
import { computed, nextTick, reactive, ref, watch } from "vue";
import { ExecuteActionPayload, NotifType, PluginDescription, ProjectSettings, ScoreInterval, StatusUpdate, UIDataKeys, UiState, ProjectState, TaskState } from "../models";
import { apiUploadPropFile, apiGetPluginsInfo, apiSetPluginParams, apiStartPlugin, apiStopPlugin, apiStopTask, apiDismissTask, apiDismissFinishedTasks, apiGetActions, apiCallActions, apiSetSettings, apiGetUIData, apiSetUIData, apiGetProjectState } from "../api/projectApi";
import { deepCopy } from "@/utils/utils";
import { useDataStore } from "./dataStore";
import { useMediaStore } from "./mediaStore";
import { usePanopticStore } from "./panopticStore";
import { useTabStore } from "./tabStore";
import { useI18n } from 'vue-i18n';
import { useActionStore } from "./actionStore";
import { useUiStore } from "./uiStore";
import { i18n } from "@/locales/i18n";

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

    // a load failure is notified once, until the plugin is started again
    const notifiedPluginErrors = new Set<string>()
    watch(() => state.value?.plugins, plugins => {
        const failed = (plugins ?? []).filter(p => !p.running && p.error && !notifiedPluginErrors.has(p.name))
        if (!failed.length) return
        failed.forEach(p => notifiedPluginErrors.add(p.name))
        usePanopticStore().notify(failed.map(p => ({
            type: NotifType.ERROR,
            name: i18n.global.t('plugin.load_failed', { name: p.name }),
            message: p.error,
            traceback: p.traceback,
        })))
    })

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
        state.value = await apiGetProjectState()
        await loadUiState()

        if (localStorage.getItem('tutorialFinished') != 'true') {
            showTutorial.value = true
        }

        loaded.value = true
        const uiStore = useUiStore()
        console.log('[projectStore] About to init stores including uiStore')
        try {
            await Promise.all([
                dataStore.init(),
                mediaStore.init(),
                uiStore.init()
            ])
            console.log('[projectStore] All stores initialized successfully')
        } catch (e) {
            console.error('[projectStore] Error during store init:', e)
        }
        await actionStore.init()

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
        notifiedPluginErrors.clear()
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
        notifiedPluginErrors.delete(name)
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
