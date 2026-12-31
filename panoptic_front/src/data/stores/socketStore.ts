import { defineStore } from 'pinia'
import { io, Socket } from 'socket.io-client'
import { ConnectionState, Job, Notif, ProjectProgress } from '../models'
import { keysToCamel } from '@/utils/utils'
import { i18n } from '@/locales/i18n'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { useProjectStore } from './projectStore'
import { useProjectLoadStore } from './projectLoadStore'
import { useDataStore } from './dataStore'
import { useMediaStore } from './mediaStore'

const CONNECTION_ID_KEY = 'panoptic_connection_id'

// per tab of the browser: each one is a client of its own
function getConnectionId(): string | null {
    return sessionStorage.getItem(CONNECTION_ID_KEY)
}

function setConnectionId(id: string) {
    sessionStorage.setItem(CONNECTION_ID_KEY, id)
}

export const useSocketStore = defineStore('socketStore', () => {
    let socket: Socket = null

    type Changed = { project_id?: string, store: string, sequence?: number, reset?: boolean, rewritten?: boolean }

    /** Something of the backend changed: read it again. */
    function onChanged(change: Changed) {
        const panoptic = usePanopticStore()
        if (!change.project_id) {
            if (change.store === 'projects') panoptic.fetchProjects()
            if (change.store === 'plugins') panoptic.fetchPlugins()
            if (change.store === 'users') panoptic.fetchUsers()
            return
        }
        if (change.project_id !== panoptic.connectionState?.connectedProject || !useProjectStore().loaded) return
        const data = useDataStore()
        switch (change.store) {
            case 'data':
                // still opening: what changed since `/state` is read at the end of the opening
                if (!data.isLoaded) return
                if (change.reset) return location.reload()
                // the history was compacted or erased: commits cannot be switched anymore
                if (change.rewritten) data.getHistory()
                if (change.sequence === undefined || change.sequence > data.lastSequence) data.sync()
                break
            case 'vectors': useMediaStore().refresh(); break
            case 'plugins': useProjectStore().fetchPluginsInfo(); break
        }
    }

    function init() {
        const connectionId = getConnectionId()
        const url = (import.meta as any).env.VITE_API_ROUTE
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
            usePanopticStore().setConnect()
        })

        socket.on("connect_error", (err) => {
            console.error('[socketStore] Socket connection error:', err)
            usePanopticStore().setFailedConnect()
        });

        socket.on('project_progress', (data) => {
            useProjectLoadStore().applyProgress(keysToCamel(data) as ProjectProgress)
        })

        socket.on('changed', onChanged)

        socket.on('jobs', (data) => {
            const payload = keysToCamel(data) as { projectId: string, jobs: Job[] }
            if (payload.projectId !== usePanopticStore().connectionState?.connectedProject) return
            useProjectStore().importJobs(payload.jobs)
        })

        socket.on('connection_state', async (data) => {
            const state = keysToCamel(data) as ConnectionState
            const panoptic = usePanopticStore()
            panoptic.updateConnectionState(state)
            if (state.connectionId) {
                setConnectionId(state.connectionId)
            }
            // events sent while disconnected are lost: catch up
            if (state.connectedProject && useDataStore().isLoaded) useDataStore().sync()
            await panoptic.tryReconnectUser(state)
        })

        socket.on('disconnect', () => {
            usePanopticStore().updateConnectionState(undefined)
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

    }

    function close() {
        if (socket) {
            socket.disconnect()
        }
    }

    return {
        init,
        close,
    }
})
