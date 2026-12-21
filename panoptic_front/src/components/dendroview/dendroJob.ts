// Progress of one dendro tree load: the front's own steps (sending the list, receiving and
// reading the tree) around the server's (polled from /dendro/progress), with a cancel.

import { reactive } from 'vue'
import { apiCancelDendro, apiGetDendroProgress } from '@/data/api/projectApi'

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

// the server's steps, until its first answer (same order as dendro/jobs.py STEPS)
const SERVER_STEPS = ['vectors', 'cache', 'load', 'pca', 'kmeans', 'tree', 'order', 'coords', 'save']
const POLL_MS = 250

export interface DendroJob {
    id: string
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
        id: Math.random().toString(36).slice(2) + Date.now().toString(36),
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
function applyServer(job: DendroJob, snap: any) {
    if (!snap?.steps) return
    const now = performance.now()
    for (const ss of snap.steps) {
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

/** Poll the server's steps while `job` runs; returns the stop function. */
export function pollJob(job: DendroJob): () => void {
    let stopped = false
    const tick = async () => {
        if (stopped || job.status !== 'running') return
        try {
            const snap = await apiGetDendroProgress(job.id)
            if (!stopped && job.status === 'running') applyServer(job, snap)
        } catch { /* the next tick tries again */ }
    }
    const timer = setInterval(tick, POLL_MS)
    return () => { stopped = true; clearInterval(timer) }
}

/** Stop the job: the request is aborted and the server stops at its next batch. */
export function cancelJob(job: DendroJob) {
    if (job.status !== 'running') return
    endJob(job, 'cancelled')
    job.controller.abort()
    apiCancelDendro(job.id).catch(() => { /* already ended */ })
}

/** Rough time left of a running step from its fraction, null when too early to tell. */
export function remainingMs(s: JobStep, now: number): number | null {
    if (s.status !== 'running' || s.fraction == null || s.startedAt == null) return null
    const elapsed = now - s.startedAt
    if (s.fraction < 0.03 || elapsed < 1000) return null
    return elapsed * (1 - s.fraction) / s.fraction
}
