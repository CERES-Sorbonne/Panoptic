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
    apiLoadProject
} from "../api/panopticApi"
import router from "@/router"
import { useProjectStore } from "./projectStore"
import { ConnectionState, ModalId, Notif, NotifType, PluginAddPayload, PluginKey, ProjectRef, User } from "../models"
import { i18n } from "@/locales/i18n"
import { useModalStore } from "./modalStore"
import { useSocketStore } from "./socketStore"
import { useProjectLoadStore } from "./projectLoadStore"
import { askConfirm, confirmDialog } from "./confirmStore"


const LAST_USER_KEY = 'panoptic_last_user_id'
const DEFAULT_USER_ID = 'default'

let idCounter = 0

export const usePanopticStore = defineStore('panopticStore', () => {
    const project = useProjectStore()

    const projects = ref<ProjectRef[]>([])
    const plugins = ref<PluginKey[]>([])
    const users = ref<User[]>([])
    const version = ref<string>('')

    const connectionState = ref<ConnectionState>()
    const projectsLoaded = ref(false)

    // The intro shows once per session: HomeView is mounted again each time a project closes.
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

    function init() {
        const socket = useSocketStore()
        socket.init()
    }

    // ---------------------------------------------------------------
    // Data fetches — called when connected, when told of a change and after mutations
    // ---------------------------------------------------------------

    async function fetchProjects() {
        projects.value = await apiGetProjects()
        projectsLoaded.value = true
    }

    async function fetchPlugins() {
        plugins.value = await apiGetPlugins()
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

    async function fetchVersion() {
        const res = await apiGetVersion()
        if (res?.version) version.value = res.version
    }

    // ---------------------------------------------------------------
    // Connection state — pushed directly by socket connection_state event
    // ---------------------------------------------------------------

    function updateConnectionState(state: ConnectionState | undefined) {
        const projectLoad = useProjectLoadStore()
        const projectId = state?.connectedProject ?? state?.loadingProject
        if (state && !projectId && projectLoad.active && projectLoad.awaitingServer) {
            // sent before the backend got our load request: keep the loading screen
            connectionState.value = { ...state, loadingProject: projectLoad.projectId }
            return
        }
        connectionState.value = state
        if (state) fetchVersion()
        // Standalone pages (e.g. the UI showcase) do not follow the open project automatically.
        // Also resolve the hash: a socket event can arrive before the router's first navigation.
        const hashPath = window.location.hash.startsWith('#/') ? window.location.hash.slice(1) : '/'
        const keepRoute = !!router.currentRoute.value.meta.keepOnConnection
            || !!router.resolve(hashPath).meta.keepOnConnection
        const pendingReconnect = !hasAttemptedUserReconnect.value && !!localStorage.getItem(LAST_USER_KEY)
        if (projectId) {
            projectLoad.serverAcknowledged(projectId)
            // opened by the backend on its own (last project of the user): show its loading too
            if (!state.connectedProject && projectLoad.projectId !== projectId) {
                projectLoad.begin(projectId, projects.value.find(p => p.id === projectId)?.name)
            }
            if (!keepRoute) router.push('/view')
        } else if (state && projectLoad.error) {
            // the open failed: the loading screen shows why until the user goes back
        } else if (state && !pendingReconnect) {
            projectLoad.reset()
            if (!keepRoute) router.push('/')
        }
    }

    // ---------------------------------------------------------------
    // Project management
    // ---------------------------------------------------------------

    // Switches to the project view at once; the backend's steps fill its loading screen
    function loadProject(id: string) {
        project.clear()
        const progress = useProjectLoadStore()
        progress.begin(id, projects.value.find(p => p.id === id)?.name, true)
        router.push('/view')
        apiLoadProject(id).catch(e => progress.fail(e?.response?.data?.message || String(e)))
    }

    // Back to the home page at once (also from the loading screen); the backend closes the
    // project in the background and the home page shows its progress
    function closeProject(projectId: string) {
        notifs.value = []
        project.clear()
        useProjectLoadStore().reset()
        if (connectionState.value) {
            connectionState.value = { ...connectionState.value, connectedProject: undefined, loadingProject: undefined }
        }
        router.push('/')
        apiCloseProject(projectId).catch(() => { /* the api interceptor already notified */ })
    }

    async function deleteProject(projectId: string) {
        const ref = projects.value.find(p => p.id === projectId)
        const name = ref?.name ?? projectId
        const res = await askConfirm({
            message: i18n.global.t('modals.confirm.delete_project.message', { name }),
            confirmLabel: i18n.global.t('modals.settings.delete'),
            variant: 'danger',
            icon: 'bi-trash3',
            checkbox: {
                label: i18n.global.t('modals.confirm.delete_project.delete_files'),
            },
        })
        if (!res.confirmed) return
        await apiDeleteProject(projectId, res.checked)
        await fetchProjects()
    }

    /** Create a project in a new folder of `parent`, named after it, and open it. */
    async function createProject(parent: string, name: string) {
        const separator = parent.includes('\\') ? '\\' : '/'
        const folder = parent.endsWith(separator) ? parent + name : parent + separator + name
        await apiCreateProject(name, folder)
    }

    async function importProject(folder: string) {
        if (await apiImportProject(folder)) return
        const ok = await confirmDialog({
            details: i18n.global.t('modals.project.moved', { folder }),
            confirmLabel: i18n.global.t('modals.confirm.import_moved.confirm'),
            variant: 'warning',
            icon: 'bi-folder-symlink',
        })
        if (ok) await apiImportProject(folder, true)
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

    /** The backend answers, for the first time or again: changes told meanwhile were missed. */
    function setConnect() {
        failedConnected.value = false
        fetchProjects()
        fetchPlugins()
        fetchUsers()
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
        fetchProjects, fetchPlugins, fetchUsers, createUser, deleteUser, connectUser, disconnectUser, tryReconnectUser,
        addPlugin, delPlugin, updatePlugin,
        notifs, clearNotif, notify, delNotif,
        getPackagesInfo,
        introShown,
        updateConnectionState, setConnect, setFailedConnect
    }
})
