// Progress of one dendro tree load: the front's own steps (sending the list, receiving and
// reading the tree) around those of the backend's job, with a cancel.

import { reactive } from 'vue'
import { apiStopJob } from '@/data/api/projectApi'
import type { Job } from '@/data/models'

export type StepStatus = 'pending' | 'running' | 'done' | 'skipped' | 'failed'

export interface JobStep {
    key: string
    status: StepStatus
    ms: number | null
    fraction: number | null
    detail: string | null
    /** performance.now() when it started running (front clock) */
    startedAt?: number
}

// the server's steps, until its first answer (same order as core_actions.py DENDRO_STEPS)
const SERVER_STEPS = ['vectors', 'cache', 'load', 'pca', 'kmeans', 'tree', 'order', 'coords', 'save']

export interface DendroJob {
    /** The job of the backend, once started. */
    serverId: string | null
    count: number
    startedAt: number
    status: 'running' | 'done' | 'failed' | 'cancelled'
    steps: JobStep[]
    controller: AbortController
}

function step(key: string): JobStep {
    return { key, status: 'pending', ms: null, fraction: null, detail: null }
}

export function newJob(count: number): DendroJob {
    return reactive({
        serverId: null,
        count,
        startedAt: performance.now(),
        status: 'running',
        steps: [step('send'), ...SERVER_STEPS.map(step), step('receive'), step('display')],
        controller: new AbortController(),
    }) as DendroJob
}

/** Start `key`: the running step before it finishes, pending ones before it are skipped. */
export function startStep(job: DendroJob, key: string) {
    const now = performance.now()
    const at = job.steps.findIndex(s => s.key === key)
    job.steps.forEach((s, i) => {
        if (i >= at) return
        if (s.status === 'running') finish(s, now)
        else if (s.status === 'pending') s.status = 'skipped'
    })
    const s = job.steps[at]
    if (s && s.status !== 'running') Object.assign(s, { status: 'running', startedAt: now, fraction: null })
}

export function setFraction(job: DendroJob, key: string, fraction: number | null) {
    const s = job.steps.find(x => x.key === key)
    if (s && s.status === 'running') s.fraction = fraction
}

function finish(s: JobStep, now: number) {
    s.status = 'done'
    s.ms = s.startedAt != null ? now - s.startedAt : s.ms
    s.fraction = null
}

/** End the job: the running step finishes (or fails), pending ones are skipped. */
export function endJob(job: DendroJob, status: DendroJob['status']) {
    const now = performance.now()
    for (const s of job.steps) {
        if (s.status === 'running') {
            if (status === 'done') finish(s, now)
            else s.status = 'failed'
        } else if (s.status === 'pending' && status === 'done') s.status = 'skipped'
    }
    job.status = status
}

/** Copy the server's steps in (their own times, not ours: the server clock runs them). */
export function applyServer(job: DendroJob, server: Job) {
    job.serverId = server.id
    if (job.status !== 'running') return
    const now = performance.now()
    for (const ss of server.steps) {
        const s = job.steps.find(x => x.key === ss.key)
        if (!s) continue
        if (ss.status === 'running') {
            if (s.status !== 'running') startStep(job, ss.key)
            s.fraction = ss.fraction ?? null
            s.detail = ss.detail ?? null
            s.startedAt = now - (ss.ms ?? 0)
        } else if (ss.status === 'done' || ss.status === 'skipped') {
            s.status = ss.status
            s.ms = ss.ms ?? null
            s.fraction = null
            s.detail = ss.detail ?? s.detail
        }
    }
}

/** Stop the job: the request is aborted and the server stops at its next batch. */
export function cancelJob(job: DendroJob) {
    if (job.status !== 'running') return
    endJob(job, 'cancelled')
    job.controller.abort()
    if (job.serverId) apiStopJob(job.serverId).catch(() => { /* already ended */ })
}

/** Rough time left of a running step from its fraction, null when too early to tell. */
export function remainingMs(s: JobStep, now: number): number | null {
    if (s.status !== 'running' || s.fraction == null || s.startedAt == null) return null
    const elapsed = now - s.startedAt
    if (s.fraction < 0.03 || elapsed < 1000) return null
    return elapsed * (1 - s.fraction) / s.fraction
}
