import { ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { io, Socket } from 'socket.io-client'
import {
    ConnectionState,
    DbCommit,
    Folder,
    LegacyMigrationRun,
    LegacyScan,
    PointMap,
    ProjectProgress,
    ProjectSettings,
    ProjectState,
    TaskState,
} from '../models'
import { keysToCamel } from '@/utils/utils'
import { i18n } from '@/locales/i18n'
import { Notif } from '@/data/models/notif'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { useProjectStore } from './projectStore'
import { useProjectLoadStore } from './projectLoadStore'
import { useDataStore } from './dataStore'
import { useMediaStore } from './mediaStore'
import { useColumnStore, useFileColumnStore } from './columnStore'
import { apiGetDelta, isDeltaReset, mapVectorType } from '../api/projectApi'

const CONNECTION_ID_KEY = 'panoptic_connection_id'

// per tab (sessionStorage): the backend keeps each connection's sequence for the dead-cell
// erase, so two tabs must not share one id
function getConnectionId(): string | null {
    return sessionStorage.getItem(CONNECTION_ID_KEY)
}

function setConnectionId(id: string) {
    sessionStorage.setItem(CONNECTION_ID_KEY, id)
}

export const useSocketStore = defineStore('socketStore', () => {
    let socket: Socket = null
    const loaded = ref(false)

    // Data sync follower: brings dataStore up to the backend's last sequence. requestSync is
    // the only entry; at most one fetch runs, and requests during it queue one more run.
    let isSyncing = false
    let syncQueued = false
    let retryDelay = 0
    let retryTimer: ReturnType<typeof setTimeout> | null = null
    const RETRY_MAX_MS = 10_000

    function reloadPage(reason: string) {
        console.warn('[socketStore] out of sync with the backend, reloading:', reason)
        location.reload()
    }

    function scheduleRetry() {
        if (retryTimer) return
        retryDelay = retryDelay ? Math.min(retryDelay * 2, RETRY_MAX_MS) : 1000
        retryTimer = setTimeout(() => {
            retryTimer = null
            requestSync('retry')
        }, retryDelay)
    }

    async function requestSync(reason: string) {
        const dataStore = useDataStore()
        if (!dataStore.isLoaded) {
            // the isLoaded watcher runs the queued sync once the project is loaded
            syncQueued = true
            return
        }
        if (isSyncing) {
            syncQueued = true
            return
        }
        isSyncing = true
        syncQueued = false
        let failed = false
        try {
            const fullPropIds = [...new Set([
                ...useColumnStore().getFullyLoadedPropIds(),
                ...useFileColumnStore().getFullyLoadedPropIds(),
            ])]
            const delta = await apiGetDelta(dataStore.lastSequence, { fullPropIds, pointPropIds: [], instanceIds: [], levels: ['instance', 'file', 'subimage'] })
            if (isDeltaReset(delta)) {
                reloadPage('delta reset (' + reason + ')')
                return
            }
            await dataStore.applyDelta(delta)
            retryDelay = 0
        } catch (err) {
            console.error('[socketStore] sync failed (' + reason + '):', err)
            failed = true
        } finally {
            isSyncing = false
        }
        if (failed) {
            if (useDataStore().isLoaded) scheduleRetry()
            return
        }
        if (syncQueued) requestSync('queued')
    }

    type DbUpdate = { project_id?: string, sequence?: number, reset?: boolean, rewritten?: boolean }

    function onDbUpdate(data: DbUpdate) {
        const openProject = usePanopticStore().connectionState?.connectedProject
        if (data?.project_id && openProject && data.project_id !== openProject) return
        if (data?.reset) {
            reloadPage('db_update reset')
            return
        }
        const dataStore = useDataStore()
        if (data?.rewritten && dataStore.isLoaded) dataStore.onHistoryRewritten()
        if (typeof data?.sequence === 'number' && dataStore.isLoaded && data.sequence <= dataStore.lastSequence) return
        requestSync('db_update')
    }

    watch(() => useDataStore().isLoaded, (isLoaded) => {
        if (isLoaded) {
            if (syncQueued) requestSync('loaded')
        } else {
            // no project: drop pending work and retries
            syncQueued = false
            retryDelay = 0
            if (retryTimer) clearTimeout(retryTimer)
            retryTimer = null
        }
    })

    function init() {
        const connectionId = getConnectionId()
        const url = (import.meta as any).env.VITE_API_ROUTE
        console.log('[socketStore] Initializing socket with url:', url)
        socket = io(url, {
            path: '/socket.io/',
            reconnection: true,
            reconnectionAttempts: Infinity,
            reconnectionDelay: 1000,
            timeout: 60000,
            transports: ['websocket'],
            auth: {
                connection_id: connectionId
            }
        })

        let connectedOnce = false
        socket.on('connect', () => {
            console.log('[socketStore] Socket connected')
            usePanopticStore().setConnect()
            // events sent while disconnected are lost: catch up after each reconnect
            if (connectedOnce) requestSync('reconnect')
            connectedOnce = true
        })

        socket.on("connect_error", (err) => {
            console.error('[socketStore] Socket connection error:', err)
            usePanopticStore().setFailedConnect()
        });

        socket.on('disconnect', () => {
            console.log('[socketStore] Socket disconnected')
        });

        socket.on('project_progress', (data) => {
            useProjectLoadStore().applyProgress(keysToCamel(data) as ProjectProgress)
        })

        socket.on('update_projects', () => {
            usePanopticStore().fetchProjects()
        })

        // Migration des anciens projets (0.x): payloads déjà en camelCase côté backend
        socket.on('legacy_projects', (data: LegacyScan) => {
            usePanopticStore().importLegacyScan(data)
        })

        socket.on('legacy_migration_state', (data: LegacyMigrationRun) => {
            usePanopticStore().importLegacyMigration(data)
        })

        socket.on('update_plugins', () => {
            usePanopticStore().fetchPlugins()
        })

        socket.on('update_users', () => {
            usePanopticStore().fetchUsers()
        })

        socket.on('connection_state', async (data) => {
            console.log('[socketStore] Received connection_state:', data)
            const state = keysToCamel(data) as ConnectionState
            const panoptic = usePanopticStore()
            panoptic.updateConnectionState(state)
            if (state.connectionId) {
                setConnectionId(state.connectionId)
            }
            await panoptic.tryReconnectUser(state)
        })

        socket.on('disconnect', () => {
            usePanopticStore().updateConnectionState(undefined)
        })

        socket.on('project_state', (data: ProjectState) => {
            useProjectStore().importState(keysToCamel(data))
        })

        socket.on('db_update', onDbUpdate)

        socket.on('tasks', (data) => {
            const payload = keysToCamel(data) as { projectId: string, tasks: TaskState[] }
            useProjectStore().importTasks(payload.tasks ?? [])
        })

        // server notifications; a message that is a key of main.notif is translated
        socket.on('notifs', (list: Notif[]) => {
            const { t, te } = i18n.global
            usePanopticStore().notify(list.map(n => {
                const key = 'main.notif.' + n.message
                if (!n.message || !te(key)) return n
                const problems: string[] = n.data?.problems ?? []
                return { ...n, message: t(key, { count: problems.length }) + (problems.length ? '\n' + problems.join('\n') : '') }
            }))
        })

        socket.on('project_settings', (data) => {
            const settings = keysToCamel(data) as ProjectSettings
            useProjectStore().importSettings(settings)
        })

        socket.on('folders', (data: Folder[]) => {
            const store = useDataStore()
            store.importFolders(keysToCamel(data))
            store.fetchFolderCounts()
        })

        socket.on('folders_delete', () => {
            location.reload()
        })

        socket.on('vector_types', (data: any[]) => {
            useMediaStore().importVectorTypes(data.map(mapVectorType))
        })

        socket.on('maps', (mapList: PointMap[]) => {
            useMediaStore().loadMaps(mapList)
        })

        socket.on('atlas', () => useMediaStore().loadAtlas())

        socket.on('plugins_info', () => {
            useProjectStore().fetchPluginsInfo()
        })
    }

    function close() {
        if (socket) {
            socket.disconnect()
        }
    }

    function emit(event: string, data?: any) {
        if (socket) {
            socket.emit(event, data)
        }
    }

    function on(event: string, callback: (...args: any[]) => void) {
        if (socket) {
            socket.on(event, callback)
        }
    }

    return {
        init,
        close,
        on,
        emit,
    }
})
