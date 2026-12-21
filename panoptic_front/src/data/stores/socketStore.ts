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
import { apiGetDelta, mapVectorType } from '../api/projectApi'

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

    let isSyncing = false
    let pendingUpdate = false

    async function processDelta() {
        const dataStore = useDataStore()
        if (!dataStore.isLoaded || isSyncing) return
        isSyncing = true
        pendingUpdate = false
        try {
            const fullPropIds = [...new Set([
                ...useColumnStore().getFullyLoadedPropIds(),
                ...useFileColumnStore().getFullyLoadedPropIds(),
            ])]
            console.log('[delta] processDelta fetch', { since: dataStore.lastSequence, fullPropIds })
            const delta = await apiGetDelta(dataStore.lastSequence, { fullPropIds, pointPropIds: [], instanceIds: [], levels: ['instance', 'file', 'subimage'] })
            await dataStore.applyDelta(delta)
        } finally {
            isSyncing = false
            if (pendingUpdate) processDelta()
        }
    }

    // Flush any update that arrived while the initial stream load was still in progress
    watch(() => useDataStore().isLoaded, (isLoaded) => {
        if (isLoaded && pendingUpdate) processDelta()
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

        socket.on('connect', () => {
            console.log('[socketStore] Socket connected')
            usePanopticStore().setConnect()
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

        socket.on('db_update', () => {
            console.log('[delta] socket db_update received')
            pendingUpdate = true
            processDelta()
        })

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
