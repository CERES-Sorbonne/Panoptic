// Labels of the project open/close steps (main.loading.*) and their durations.

import { i18n } from '@/locales/i18n'

const { t, te } = i18n.global

export function stepLabel(key: string): string {
    const path = 'main.loading.step.' + key
    return te(path) ? t(path) : key
}

// a detail is a key of main.loading.detail (e.g. "backup", "build.structure") or plain text
export function detailLabel(detail?: string | null): string {
    if (!detail) return ''
    const path = 'main.loading.detail.' + detail
    return te(path) ? t(path) : detail
}

export function formatMs(ms?: number | null): string {
    if (ms == null) return ''
    if (ms < 1000) return `${Math.round(ms)} ms`
    if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`
    const m = Math.floor(ms / 60000)
    const s = Math.floor((ms % 60000) / 1000)
    return `${m} min ${String(s).padStart(2, '0')} s`
}

export function formatPercent(fraction?: number | null): string {
    if (fraction == null) return ''
    return `${Math.floor(fraction * 100)} %`
}
