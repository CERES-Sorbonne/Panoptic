// What the loading screen shows while a project opens: the backend's steps (pushed by the
// socket as project_progress) then the front's own steps (project.init). Also keeps the
// progress of projects closing in the background, for the home page.

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { ProgressStep, ProjectProgress } from '../models'

interface FrontStep extends ProgressStep {
    startedAt?: number
}

export const useProjectLoadStore = defineStore('projectLoadStore', () => {
    const projectId = ref<string | null>(null)
    const name = ref<string>('')
    const startedAt = ref(0)
    // true from the click until the backend says it is loading (or connected to) the project:
    // a "no project" connection state sent before then is stale
    const awaitingServer = ref(false)

    const backend = ref<ProjectProgress | null>(null)
    // performance.now() when `backend` arrived: a running step's time keeps counting from it
    const backendAt = ref(0)
    const front = ref<FrontStep[]>([])
    const error = ref<string | null>(null)

    // project id -> its close, while it runs (or failed)
    const closing = ref<Record<string, ProjectProgress>>({})

    const active = computed(() => projectId.value !== null)

    function begin(id: string, projectName?: string, fromClick = false) {
        projectId.value = id
        name.value = projectName ?? ''
        startedAt.value = performance.now()
        awaitingServer.value = fromClick
        backend.value = null
        front.value = []
        error.value = null
    }

    function reset() {
        projectId.value = null
        awaitingServer.value = false
        backend.value = null
        front.value = []
        error.value = null
    }

    function serverAcknowledged(id: string) {
        if (projectId.value === id) awaitingServer.value = false
    }

    function applyProgress(p: ProjectProgress) {
        if (p.kind === 'close') {
            const next = { ...closing.value }
            if (p.status === 'done') delete next[p.projectId]
            else next[p.projectId] = p
            closing.value = next
            return
        }
        if (p.projectId !== projectId.value) return
        backend.value = p
        backendAt.value = performance.now()
        if (p.name) name.value = p.name
        if (p.status === 'failed') error.value = p.error || 'failed'
    }

    function dismissClose(id: string) {
        const next = { ...closing.value }
        delete next[id]
        closing.value = next
    }

    // --- front steps (they may run side by side) ---

    function planFront(...keys: string[]) {
        const known = new Set(front.value.map(s => s.key))
        front.value = [...front.value, ...keys.filter(k => !known.has(k)).map(key => ({ key, status: 'pending' as const }))]
    }

    function startFront(key: string) {
        if (!active.value) return
        planFront(key)
        front.value = front.value.map(s => s.key === key ? { ...s, status: 'running', startedAt: performance.now(), ms: null } : s)
    }

    function endFront(key: string, failed = false) {
        if (!active.value) return
        const now = performance.now()
        front.value = front.value.map(s => s.key === key && s.status === 'running'
            ? { ...s, status: failed ? 'failed' : 'done', ms: Math.round(now - (s.startedAt ?? now)) }
            : s)
    }

    // runs `work` as front step `key`
    async function track<T>(key: string, work: () => Promise<T>): Promise<T> {
        startFront(key)
        try {
            const res = await work()
            endFront(key)
            return res
        } catch (e) {
            endFront(key, true)
            throw e
        }
    }

    function fail(message: string) {
        error.value = message
    }

    return {
        projectId, name, startedAt, awaitingServer, backend, backendAt, front, error, closing, active,
        begin, reset, serverAcknowledged, applyProgress, dismissClose,
        planFront, startFront, endFront, track, fail,
    }
})
