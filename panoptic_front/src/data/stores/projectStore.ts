import { defineStore } from "pinia";
import { ref } from "vue";
import { useI18n } from 'vue-i18n';
import { ActionResult, ExecuteActionPayload, Job, PluginDescription, ScoreInterval, UIDataKeys, UiState } from "../models";
import {
    JobError, apiDismissFinishedJobs, apiDismissJob, apiGetJobs, apiGetPluginsInfo, apiGetUIData, apiRunAction,
    apiSetPluginParams, apiSetUIData, apiStartPlugin, apiStopJob, apiStopPlugin,
} from "../api/projectApi";
import { deepCopy } from "@/utils/utils";
import { NotifType } from "../models";
import { useActionStore } from "./actionStore";
import { useDataStore } from "./dataStore";
import { useMediaStore } from "./mediaStore";
import { usePanopticStore } from "./panopticStore";
import { useProjectLoadStore } from "./projectLoadStore";
import { useTabStore } from "./tabStore";
import { useUiStore } from "./uiStore";

/** The open project: opening it, its jobs, its plugins and the preferences of the user in it. */
export const useProjectStore = defineStore('projectStore', () => {
    const dataStore = useDataStore()
    const tabStore = useTabStore()
    const actionStore = useActionStore()
    const { locale } = useI18n();

    const loaded = ref(false)
    const showTutorial = ref(false)
    const jobs = ref<Job[]>([])
    const plugins = ref<PluginDescription[]>([])
    const uiState = ref<UiState>()

    async function init() {
        if (loaded.value) return
        const panoptic = usePanopticStore()
        if (!panoptic.isProjectLoaded) return

        // each step shows on the loading screen; a failure is shown there too
        const progress = useProjectLoadStore()
        progress.planFront('state', 'ui_state', 'data', 'vectors', 'interface', 'tabs', 'tree', 'history', 'actions')
        try {
            await progress.track('state', async () => {
                [jobs.value, plugins.value] = await Promise.all([apiGetJobs(), apiGetPluginsInfo()])
            })
            await progress.track('ui_state', () => loadUiState())

            if (localStorage.getItem('tutorialFinished') != 'true') {
                showTutorial.value = true
            }

            loaded.value = true
            await Promise.all([
                dataStore.init(),
                progress.track('vectors', () => useMediaStore().init()),
                progress.track('interface', () => useUiStore().init()),
            ])
            await progress.track('actions', () => actionStore.init())
        } catch (e: any) {
            console.error('[projectStore] the project did not open', e)
            progress.fail(e?.response?.data?.message || e?.message || String(e))
            return
        }
        progress.reset()
    }

    function clear() {
        loaded.value = false
        jobs.value = []
        plugins.value = []
        uiState.value = undefined

        dataStore.clear()
        useMediaStore().clear()
        tabStore.clear()
        actionStore.clear()
        useUiStore().reset()
    }

    // ── Actions and jobs ────────────────────────────────────────────────────

    /** Run an action to its end. Undefined when it failed or was stopped: the user is told why. */
    async function call(req: ExecuteActionPayload): Promise<ActionResult | undefined> {
        const panoptic = usePanopticStore()
        try {
            const { job, result } = await apiRunAction(req)
            if (job.notifs?.length) panoptic.notify(job.notifs)
            if (result.kind === 'done' && result.message) {
                panoptic.notify({ type: NotifType.INFO, name: result.name ?? req.function, message: result.message })
            }
            // what it wrote is there once this resolves
            await dataStore.sync()
            return result
        } catch (e) {
            // a refused request was already told
            if (!(e instanceof JobError)) return undefined
            if (e.job.notifs?.length) panoptic.notify(e.job.notifs)
            else if (!e.cancelled) panoptic.notify({ type: NotifType.ERROR, name: req.function, message: e.message })
            return undefined
        }
    }

    let activeJobIds = new Set<string>()
    let catchingUp: Promise<void> | null = null
    let catchUpAgain = false

    /** Catch up on data after jobs ended, once for all of them that ended together. */
    function catchUp() {
        if (!dataStore.isLoaded) return
        if (catchingUp) {
            catchUpAgain = true
            return
        }
        catchingUp = (async () => {
            do {
                catchUpAgain = false
                await dataStore.sync()
                // A job can end before the last `changed` event is applied, and a deletion in
                // batches grows the dead mask while its job is still running. Reload only once
                // nothing runs anymore: every run would start the same deletion's reload over.
                if (!activeJobIds.size && dataStore.isLoaded) dataStore.reloadIfSparse()
            } while (catchUpAgain)
        })().catch(() => {}).finally(() => {
            catchingUp = null
            if (catchUpAgain) catchUp()
        })
    }

    /** Every listed job of the project, pushed by the backend. */
    function importJobs(list: Job[]) {
        const active = new Set(list.filter(j => j.status === 'queued' || j.status === 'running' || j.status === 'stopping').map(j => j.id))
        // A job can end after the last `changed` event we saw (or while the socket was quiet):
        // catching up on data once it is over closes that gap.
        const ended = [...activeJobIds].filter(id => !active.has(id))
        activeJobIds = active
        if (ended.length) catchUp()
        jobs.value = list
    }

    function getJob(id: string): Job | null {
        return jobs.value.find(j => j.id === id) ?? null
    }

    // What these change comes back in `importJobs`.
    async function stopJob(id: string) {
        await apiStopJob(id)
    }

    async function dismissJob(id: string) {
        await apiDismissJob(id)
    }

    async function dismissFinishedJobs() {
        await apiDismissFinishedJobs()
    }

    // ── Plugins ─────────────────────────────────────────────────────────────

    async function setPluginParams(plugin: string, params: any) {
        plugins.value = await apiSetPluginParams(plugin, params)
    }

    /** The plugins changed: they and their actions are read again. */
    async function fetchPluginsInfo() {
        if (!loaded.value) return
        plugins.value = await apiGetPluginsInfo()
        await actionStore.reload()
    }

    async function stopPlugin(name: string) {
        plugins.value = await apiStopPlugin(name)
    }

    async function startPlugin(name: string) {
        plugins.value = await apiStartPlugin(name)
    }

    // ── Preferences ─────────────────────────────────────────────────────────

    async function loadUiState() {
        const saved: Partial<UiState> = (await apiGetUIData())[UIDataKeys.STATE] ?? {}
        if (saved.lang) locale.value = saved.lang
        uiState.value = { ...saved, similarityIntervals: saved.similarityIntervals ?? {}, similarityImageSize: saved.similarityImageSize || 70 }
    }

    async function setLang(lang: string) {
        uiState.value.lang = lang
        await saveUiState()
    }

    async function saveUiState() {
        await apiSetUIData({ [UIDataKeys.STATE]: uiState.value })
    }

    async function updateScoreInterval(funcId: string, interval: ScoreInterval) {
        uiState.value.similarityIntervals[funcId] = deepCopy(interval)
        await saveUiState()
    }

    return {
        loaded, jobs, plugins, uiState, showTutorial,
        init, clear,
        call, importJobs, getJob, stopJob, dismissJob, dismissFinishedJobs,
        setPluginParams, fetchPluginsInfo, stopPlugin, startPlugin,
        saveUiState, setLang, updateScoreInterval,
    }
})
