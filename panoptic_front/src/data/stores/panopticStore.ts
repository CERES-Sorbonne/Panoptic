import { defineStore } from "pinia"
import { computed, ref } from "vue"
import {
    apiAddPlugin,
    apiCloseProject,
    apiConnectUser,
    apiCreateProject,
    apiCreateUser,
    apiDelPlugin,
    apiDeleteProject,
    apiConvertProject,
    apiDeleteUser,
    apiDisconnectUser,
    apiGetPlugins,
    apiGetProjects,
    apiGetUsers,
    apiGetVersion,
    apiImportProject,
    apiUpdatePlugin,
    apiGetPackagesInfo,
    apiUpdateProject,
    apiGetLegacyProjects,
    apiMigrateLegacyProject,
    apiDismissLegacy,
    apiGetLegacyReport,
    SERVER_PREFIX
} from "../api/panopticApi"
import router from "@/router"
import { useProjectStore } from "./projectStore"
import { ConnectionState, LegacyMigrationRun, LegacyScan, ModalId, Notif, NotifType, PluginAddPayload, PluginKey, PluginType, ProjectRef, User } from "../models"
import { i18n } from "@/locales/i18n"
import { useModalStore } from "./modalStore"
import { useSocketStore } from "./socketStore"
import { useProjectLoadStore } from "./projectLoadStore"


const LAST_USER_KEY = 'panoptic_last_user_id'
const DEFAULT_USER_ID = 'default'

let idCounter = 0

export interface Project {
    path: string
    name: string
}


export const usePanopticStore = defineStore('panopticStore', () => {
    const project = useProjectStore()

    const projects = ref<ProjectRef[]>([])
    const plugins = ref<PluginKey[]>([])
    const users = ref<User[]>([])
    const version = ref<string>('')

    const connectionState = ref<ConnectionState>()
    const projectsLoaded = ref(false)

    // Migration des anciens projets (0.x)
    const legacyScan = ref<LegacyScan>()
    const legacyScanLoaded = ref(false)
    const legacyMigration = ref<LegacyMigrationRun>()
    // L'intro (legacy ou first) ne s'affiche qu'une fois par session: HomeView est
    // démonté/remonté à chaque fermeture de projet, donc le drapeau vit dans le store.
    const introShown = ref(false)

    // TODO: remove openModalId/modalData — use modalStore directly
    const openModalId = ref(null)
    const modalData = ref(null)
    const failedConnected = ref(false)

    const notifs = ref<Notif[]>([])
    const hasAttemptedUserReconnect = ref(false)

    const isConnected = computed(() => connectionState.value != undefined)
    const isUserValid = computed(() => isConnected.value)
    const isProjectLoaded = computed(() => isConnected.value && !!connectionState.value.connectedProject)

    // Anciens projets encore proposables: lisibles, non migrés, non ignorés
    const legacyProjects = computed(() => legacyScan.value?.projects ?? [])
    const migratableLegacyProjects = computed(() => legacyProjects.value.filter(p => p.exists && p.shape && !p.migratedTo))
    const hasLegacyProjects = computed(() => !legacyScan.value?.skipped && legacyProjects.value.length > 0)
    const isMigrationRunning = computed(() => {
        const status = legacyMigration.value?.status
        return status == 'pending' || status == 'running'
    })

    function init() {
        console.log('[panopticStore] Initializing socket connection')
        const socket = useSocketStore()
        socket.init()
        fetchLegacyProjects()
    }

    // ---------------------------------------------------------------
    // Data fetches — called on socket trigger or after mutations
    // ---------------------------------------------------------------

    async function fetchProjects() {
        projects.value = await apiGetProjects()
        projectsLoaded.value = true
    }

    async function fetchPlugins() {
        plugins.value = await apiGetPlugins()
        console.log(plugins.value)
    }

    async function fetchUsers() {
        users.value = await apiGetUsers()
    }

    async function createUser(name: string) {
        await apiCreateUser(name)
        await fetchUsers()
    }

    async function deleteUser(userId: string) {
        await apiDeleteUser(userId)
        await fetchUsers()
    }

    async function connectUser(userId: string) {
        await apiConnectUser(userId)
        localStorage.setItem(LAST_USER_KEY, userId)
    }

    async function disconnectUser() {
        await apiDisconnectUser()
        localStorage.removeItem(LAST_USER_KEY)
    }

    async function tryReconnectUser(state: ConnectionState) {
        if (hasAttemptedUserReconnect.value) return
        hasAttemptedUserReconnect.value = true

        const savedId = localStorage.getItem(LAST_USER_KEY)
        if (!savedId || savedId === DEFAULT_USER_ID) return
        if (state.user?.id && state.user.id !== DEFAULT_USER_ID) return

        try {
            await apiConnectUser(savedId)
        } catch {
            localStorage.removeItem(LAST_USER_KEY)
        }
    }

    // ---------------------------------------------------------------
    // Migration des anciens projets (0.x)
    // ---------------------------------------------------------------

    async function fetchLegacyProjects(rescan = false) {
        try {
            legacyScan.value = await apiGetLegacyProjects(rescan)
        } catch {
            // backend sans support migration: on n'affiche simplement rien
        } finally {
            legacyScanLoaded.value = true
        }
    }

    // Poussé par le socket (scan de démarrage et fin de migration)
    function importLegacyScan(scan: LegacyScan) {
        legacyScan.value = scan
        legacyScanLoaded.value = true
    }

    // Poussé par le socket à chaque étape du pipeline
    function importLegacyMigration(run: LegacyMigrationRun) {
        legacyMigration.value = run
    }

    async function migrateLegacyProject(legacyPath: string, destPath: string, name?: string, load?: boolean) {
        const run = await apiMigrateLegacyProject(legacyPath, destPath, name, load)
        legacyMigration.value = run
        return run
    }

    async function dismissLegacy(path?: string) {
        legacyScan.value = await apiDismissLegacy(path)
    }

    async function getLegacyReport(runId: string) {
        return apiGetLegacyReport(runId)
    }

    function getLegacyReportUrl(runId: string) {
        return SERVER_PREFIX + '/legacy/report/' + runId
    }

    async function fetchVersion() {
        const res = await apiGetVersion()
        if (res?.version) version.value = res.version
    }

    // ---------------------------------------------------------------
    // Connection state — pushed directly by socket connection_state event
    // ---------------------------------------------------------------

    function updateConnectionState(state: ConnectionState | undefined) {
        console.log('[panopticStore] updateConnectionState called with:', state)
        const projectLoad = useProjectLoadStore()
        const projectId = state?.connectedProject ?? state?.loadingProject
        if (state && !projectId && projectLoad.active && projectLoad.awaitingServer) {
            // sent before the backend got our load request: keep the loading screen
            connectionState.value = { ...state, loadingProject: projectLoad.projectId }
            return
        }
        connectionState.value = state
        if (state) fetchVersion()
        const pendingReconnect = !hasAttemptedUserReconnect.value && !!localStorage.getItem(LAST_USER_KEY)
        if (projectId) {
            projectLoad.serverAcknowledged(projectId)
            // opened by the backend on its own (last project of the user): show its loading too
            if (!state.connectedProject && projectLoad.projectId !== projectId) {
                projectLoad.begin(projectId, projects.value.find(p => String(p.id) === projectId)?.name)
            }
            router.push('/view')
        } else if (state && projectLoad.error) {
            // the open failed: the loading screen shows why until the user goes back
        } else if (state && !pendingReconnect) {
            projectLoad.reset()
            router.push('/')
        }
    }

    // ---------------------------------------------------------------
    // Project management
    // ---------------------------------------------------------------

    // Switches to the project view at once; the backend's steps fill its loading screen
    function loadProject(projectId: string | number) {
        const id = String(projectId)
        project.clear()
        useProjectLoadStore().begin(id, projects.value.find(p => String(p.id) === id)?.name, true)
        router.push('/view')
        useSocketStore().emit('load_project', { id })
    }

    // Back to the home page at once (also from the loading screen); the backend closes the
    // project in the background and the home page shows its progress
    function closeProject(projectId: string | number) {
        notifs.value = []
        project.clear()
        useProjectLoadStore().reset()
        if (connectionState.value) {
            connectionState.value = { ...connectionState.value, connectedProject: undefined, loadingProject: undefined }
        }
        router.push('/')
        apiCloseProject(projectId).catch(() => { /* the api interceptor already notified */ })
    }

    async function deleteProject(projectId: string | number) {
        const deleteFiles: boolean = window.confirm("Would you also like to delete the associated files?")
        await apiDeleteProject(projectId, deleteFiles)
        await fetchProjects()
    }

    async function createProject(path: string, name: string) {
        path = path.endsWith('\\') ? path : path + '/'
        const projectPath = path + name
        await apiCreateProject(projectPath, name)
    }

    // ids des projets en cours de conversion vers le format actuel
    const convertingProjects = ref<(string | number)[]>([])

    async function convertProject(projectId: string | number) {
        if (convertingProjects.value.includes(projectId)) return
        convertingProjects.value = [...convertingProjects.value, projectId]
        try {
            await apiConvertProject(projectId)
            await fetchProjects()
        } finally {
            convertingProjects.value = convertingProjects.value.filter(id => id !== projectId)
        }
    }

    async function importProject(path: string) {
        await apiImportProject(path)
    }

    async function updateProject(proj: ProjectRef) {
        await apiUpdateProject(proj)
        await fetchProjects()
    }

    // ---------------------------------------------------------------
    // Plugin management
    // ---------------------------------------------------------------

    async function addPlugin(plugin: PluginAddPayload) {
        if (!plugin) return
        await apiAddPlugin(plugin)
        await fetchPlugins()
    }

    async function delPlugin(name: string) {
        await apiDelPlugin(name)
        await fetchPlugins()
    }

    async function updatePlugin(name: string) {
        const res = await apiUpdatePlugin(name)
        await fetchPlugins()
        if (res.cudaTorchBlocked) {
            notify({
                type: NotifType.WARNING, name: name,
                message: i18n.global.t('plugin.cuda_torch_blocked', { torch: res.cudaTorchBlocked }),
            })
            return false
        }
        if (res.restartRequired) {
            notify({ type: NotifType.INFO, name: name, message: i18n.global.t('plugin.restart_required') })
        }
        return true
    }

    // ---------------------------------------------------------------
    // Modal system
    // ---------------------------------------------------------------

    function showModal(modalId: ModalId, data?: any) {
        openModalId.value = modalId
        const modal = useModalStore()
        modal.openModal(modalId, data)
    }

    function getModalData() {
        return modalData
    }

    function hideModal(id: ModalId) {
        openModalId.value = null
        modalData.value = null
        const modal = useModalStore()
        modal.closeModal(id)
    }

    // ---------------------------------------------------------------
    // Notifications
    // ---------------------------------------------------------------

    function clearNotif() {
        notifs.value = []
    }

    function notify(notifList: Notif | Notif[]) {
        if (!Array.isArray(notifList)) {
            notifList = [notifList]
        }
        for (const notif of notifList) {
            notif.id = getId()
            notif.receivedAt = new Date()
            notifs.value.push(notif)
        }
        showModal(ModalId.NOTIF, notifList[notifList.length - 1].id)
    }

    function delNotif(id: number) {
        const index = notifs.value.findIndex(n => n.id == id)
        if (index < 0) return
        notifs.value.splice(index, 1)
    }

    function getId() {
        idCounter += 1
        return idCounter
    }

    // ---------------------------------------------------------------
    // Connection helpers (called by socketStore)
    // ---------------------------------------------------------------

    function setConnect() {
        failedConnected.value = false
    }

    function setFailedConnect() {
        failedConnected.value = true
    }

    async function getPackagesInfo() {
        return apiGetPackagesInfo()
    }

    return {
        init, isConnected, connectionState, projectsLoaded, failedConnected,
        projects, plugins, users, version,
        modalData, hideModal, showModal, openModalId, isUserValid,
        isProjectLoaded,
        loadProject, closeProject, deleteProject, createProject, importProject, updateProject,
        convertingProjects, convertProject,
        fetchProjects, fetchPlugins, fetchUsers, createUser, deleteUser, connectUser, disconnectUser, tryReconnectUser,
        addPlugin, delPlugin, updatePlugin,
        notifs, clearNotif, notify, delNotif,
        getPackagesInfo,
        legacyScan, legacyScanLoaded, legacyMigration, legacyProjects, migratableLegacyProjects, introShown,
        hasLegacyProjects, isMigrationRunning,
        fetchLegacyProjects, importLegacyScan, importLegacyMigration, migrateLegacyProject,
        dismissLegacy, getLegacyReport, getLegacyReportUrl,
        updateConnectionState, setConnect, setFailedConnect
    }
})
