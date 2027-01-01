<script setup lang="ts">
import wTT from '@/components/tooltips/withToolTip.vue'
import NotifPreview from '@/components/notif/NotifPreview.vue'
import NotifIcon from '@/components/notif/NotifIcon.vue'
import { NotifType, type Notif } from '@/data/models'

const notifs: Notif[] = [
    { id: 1, type: NotifType.INFO, name: 'Import finished', read: false },
    { id: 2, type: NotifType.WARNING, name: '4 files are missing', read: false },
    { id: 3, type: NotifType.ERROR, name: 'Delete failed', read: true },
    { id: 4, type: NotifType.DEBUG, name: 'Plugin reloaded', read: true },
]

const banners = [
    { kind: 'info', icon: 'bi-info-circle-fill', title: 'Import queued', text: 'The source will be read after the current task ends.' },
    { kind: 'success', icon: 'bi-check-circle-fill', title: 'Import finished', text: '8,240 images were added to the archive.' },
    { kind: 'warning', icon: 'bi-exclamation-triangle-fill', title: '4 files are missing', text: 'They stay in Panoptic and can be found again on the next sync.' },
    { kind: 'danger', icon: 'bi-x-circle-fill', title: 'Delete failed', text: 'The backend could not remove /Volumes/Archive/herbarium.' },
]

const loadSteps = [
    { key: 'check', label: 'Checking the project', state: 'done', ms: '42 ms' },
    { key: 'data', label: 'Folders, properties and tags', state: 'done', ms: '310 ms' },
    { key: 'load', label: 'Loading the images', state: 'running', detail: 'Importing files', pct: 64, ms: '820 ms' },
    { key: 'values', label: 'Loading the values of the properties', state: 'pending', ms: '—' },
]
</script>

<template>
    <div class="sc-stack">
        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Progress bars</h3>
                    <p class="sc-card-hint">Rounded tracks, flat fills, mono percentages. Success, warning and danger reuse the semantic colors.</p>
                </div>
                <div class="meter-list">
                    <div class="meter-item">
                        <div class="meter-head"><span>Importing images</span><span class="sc-num">62%</span></div>
                        <div class="sc-meter"><span style="width: 62%" /></div>
                    </div>
                    <div class="meter-item">
                        <div class="meter-head"><span>Thumbnails 256 px</span><span class="sc-num">82%</span></div>
                        <div class="sc-meter sc-meter--thick"><span style="width: 82%" /></div>
                    </div>
                    <div class="meter-item">
                        <div class="meter-head"><span>Thumbnails 512 px</span><span class="type-done sc-num">100%</span></div>
                        <div class="sc-meter sc-meter--success"><span style="width: 100%" /></div>
                    </div>
                    <div class="meter-item">
                        <div class="meter-head"><span>Vectors · CLIP</span><span class="sc-num">38%</span></div>
                        <div class="sc-meter sc-meter--warning sc-meter--thin"><span style="width: 38%" /></div>
                    </div>
                    <div class="meter-item">
                        <div class="meter-head"><span>CSV import <span class="meter-failed sc-num">12 failed</span></span><span class="sc-num">76%</span></div>
                        <div class="sc-meter sc-meter--danger"><span style="width: 76%" /></div>
                    </div>
                    <div class="meter-item">
                        <div class="meter-head"><span>Scanning folders</span><span class="sc-muted">Indeterminate</span></div>
                        <div class="sc-meter sc-meter--indeterminate"><span /></div>
                    </div>
                </div>
            </div>

            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Task progress & list</h3>
                    <p class="sc-card-hint">Toolbar chip and its dropdown: running, pending and finished jobs.</p>
                </div>
                <div class="task-trigger">
                    <i class="bi bi-cpu" />
                    <span class="task-trigger-name">Importing images</span>
                    <span class="task-trigger-queue sc-num">+2</span>
                    <span class="task-trigger-track"><span style="width: 62%" /></span>
                    <span class="sc-num task-trigger-pct">62%</span>
                </div>
                <div class="task-panel">
                    <div class="task-label">Running</div>
                    <div class="task-row">
                        <div class="task-head">
                            <span class="task-name">Importing images</span>
                            <span class="sc-num task-counts">12,480/20,000</span>
                            <i class="bi bi-stop-circle task-action" />
                        </div>
                        <div class="task-sub">Importing files · 4 workers · 2m left</div>
                        <div class="task-track"><span style="width: 62%" /></div>
                    </div>

                    <div class="task-label task-label--past">Pending</div>
                    <div class="task-row task-row--pending">
                        <div class="task-head">
                            <i class="bi bi-hourglass task-pending-icon" />
                            <span class="task-name">Generating thumbnails</span>
                            <i class="bi bi-x-circle task-action" />
                        </div>
                        <div class="task-sub">Waiting to start</div>
                    </div>

                    <div class="task-label task-label--past task-label--row">
                        <span>Past</span>
                        <span class="task-clear">Clear</span>
                    </div>
                    <div class="task-row task-row--done">
                        <div class="task-head">
                            <i class="bi bi-check-circle-fill task-done-icon" />
                            <span class="task-name">Loading plugins</span>
                            <span class="sc-num task-counts">3/3</span>
                            <i class="bi bi-x task-action" />
                        </div>
                        <div class="task-sub">Done</div>
                    </div>
                    <div class="task-row task-row--done">
                        <div class="task-head">
                            <i class="bi bi-exclamation-circle-fill task-error-icon" />
                            <span class="task-name">Importing CSV</span>
                            <span class="sc-num task-counts">8/20</span>
                            <span class="task-failed">12 failed</span>
                            <i class="bi bi-x task-action" />
                        </div>
                        <div class="task-sub">12 cells could not be read</div>
                    </div>
                </div>
            </div>
        </div>

        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Notifications</h3>
                    <p class="sc-card-hint">Compact preview rows, unread marker, four severity icons.</p>
                </div>
                <div class="notif-grid">
                    <div class="notif-list">
                        <NotifPreview v-for="n in notifs" :key="n.id" :notif="n" />
                    </div>
                    <div class="notif-legend">
                        <div class="notif-legend-row"><NotifIcon :type="NotifType.INFO" /><span>Info</span></div>
                        <div class="notif-legend-row"><NotifIcon :type="NotifType.WARNING" /><span>Warning</span></div>
                        <div class="notif-legend-row"><NotifIcon :type="NotifType.ERROR" /><span>Error</span></div>
                        <div class="notif-legend-row"><NotifIcon :type="NotifType.DEBUG" /><span>Debug</span></div>
                    </div>
                </div>
            </div>

            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Inline banners</h3>
                    <p class="sc-card-hint">Soft semantic tints with a matching icon and a short title + detail.</p>
                </div>
                <div class="banner-list">
                    <div v-for="b in banners" :key="b.kind" class="banner" :class="'banner--' + b.kind">
                        <i class="bi" :class="b.icon" />
                        <div class="banner-text">
                            <strong>{{ b.title }}</strong>
                            <span>{{ b.text }}</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Loading screen</h3>
                    <p class="sc-card-hint">Synthetic project open: per-step timing, progress bar and failure block.</p>
                </div>
                <div class="loading-card">
                    <div class="loading-head">
                        <span class="spinner-border spinner-border-sm" role="status" />
                        <span class="loading-title">Opening <b>Botanical Archive</b></span>
                        <span class="sc-num sc-muted">1.4s</span>
                    </div>
                    <div class="loading-section">Server</div>
                    <div class="loading-step" :class="'step-' + s.state" v-for="s in loadSteps" :key="s.key">
                        <span class="step-icon">
                            <span v-if="s.state === 'running'" class="spinner-border spinner-border-sm" role="status" />
                            <i v-else-if="s.state === 'done'" class="bi bi-check-lg" />
                            <i v-else class="bi bi-circle" />
                        </span>
                        <span class="step-label">
                            {{ s.label }}<span v-if="s.detail" class="step-detail"> · {{ s.detail }}</span>
                        </span>
                        <span v-if="s.pct != null" class="sc-num step-pct">{{ s.pct }}%</span>
                        <span class="sc-num step-ms">{{ s.ms }}</span>
                        <div v-if="s.pct != null" class="step-bar"><span :style="{ width: s.pct + '%' }" /></div>
                    </div>
                    <div class="loading-error">
                        <strong>The project could not be opened</strong>
                        <span>Cannot reach the Panoptic backend. Retrying…</span>
                    </div>
                </div>
            </div>

            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Tooltips & loaders</h3>
                    <p class="sc-card-hint">Dark tooltip bubbles above the content; small Bootstrap spinners for busy states.</p>
                </div>
                <div class="tooltip-demo">
                    <wTT message="Images considered visually and semantically close to the current one.">
                        <button type="button" class="sc-btn sc-btn--sm">
                            <i class="bi bi-question-circle" /> Hover me
                        </button>
                    </wTT>
                    <div class="static-tooltip">Images considered visually and semantically close to the current one.</div>
                    <div class="spinners">
                        <span class="spinner-border spinner-border-sm" role="status" />
                        <span class="spinner-border text-primary" role="status" />
                        <span class="spinner-grow spinner-grow-sm text-primary" role="status" />
                        <span class="spinner-border spinner-border-sm load-amber" role="status" />
                        <span class="sc-muted">Loading / saving / syncing…</span>
                    </div>
                    <div class="divider-note" />
                    <div class="sc-row">
                        <span class="sc-chip sc-chip--success"><i class="bi bi-check-lg" /> Saved</span>
                        <span class="sc-chip sc-chip--primary"><i class="bi bi-arrow-repeat" /> Syncing</span>
                        <span class="sc-chip sc-chip--warning"><i class="bi bi-hourglass" /> Queued</span>
                        <span class="sc-chip sc-chip--danger"><i class="bi bi-exclamation-triangle" /> Failed</span>
                    </div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.meter-list {
    display: flex;
    flex-direction: column;
    gap: 12px;
}

.meter-item {
    display: flex;
    flex-direction: column;
    gap: 5px;
    font-size: 12.5px;
}

.meter-head {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    color: var(--text-secondary);
}

.meter-head .sc-num {
    color: var(--text-primary);
    font-size: 11.5px;
}

.meter-failed {
    margin-left: 4px;
    color: var(--error);
    font-size: 10.5px;
}

.type-done {
    color: var(--success);
}

/* Task trigger + panel */
.task-trigger {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 8px;
    border-radius: 5px;
    color: var(--primary);
    font-size: 12px;
    background: var(--bg-secondary);
}

.task-trigger-name {
    max-width: 110px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 11px;
    font-weight: var(--font-weight-medium);
}

.task-trigger-queue {
    width: 24px;
    font-size: 10px;
    text-align: right;
    color: var(--text-tertiary);
}

.task-trigger-track {
    position: relative;
    width: 60px;
    height: 5px;
    overflow: hidden;
    border-radius: 3px;
    background: #e3edf7;
}

.task-trigger-track span {
    position: absolute;
    inset: 0 auto 0 0;
    border-radius: 3px;
    background: var(--primary);
}

.task-trigger-pct {
    width: 30px;
    font-size: 10px;
    text-align: right;
    color: var(--text-secondary);
}

.task-panel {
    margin-top: 10px;
    padding: 5px;
    border: 1px solid var(--border-light);
    border-radius: 8px;
    background: var(--island-surface);
    box-shadow: 0 3px 10px rgba(0, 0, 0, 0.06);
}

.task-label {
    padding: 4px 4px 2px;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--text-tertiary);
}

.task-label--past {
    margin-top: 4px;
    padding-top: 7px;
    border-top: 1px solid var(--border-light);
}

.task-label--row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
}

.task-clear {
    text-transform: none;
    font-weight: 400;
    letter-spacing: 0;
    color: var(--text-tertiary);
    cursor: pointer;
}

.task-clear:hover {
    color: var(--text-primary);
}

.task-row {
    padding: 4px;
    border-radius: 4px;
}

.task-row--pending {
    opacity: 0.75;
}

.task-row--done {
    opacity: 0.62;
}

.task-head {
    display: flex;
    align-items: center;
    gap: 5px;
    margin-bottom: 3px;
}

.task-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 12px;
}

.task-counts {
    font-size: 11px;
    color: var(--text-secondary);
    white-space: nowrap;
}

.task-failed {
    font-size: 11px;
    color: var(--error);
    white-space: nowrap;
}

.task-sub {
    margin: -2px 0 3px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 10px;
    color: var(--text-tertiary);
}

.task-action {
    flex-shrink: 0;
    font-size: 12px;
    color: var(--text-tertiary);
    cursor: pointer;
}

.task-action:hover {
    color: var(--error);
}

.task-pending-icon {
    font-size: 11px;
    color: var(--text-tertiary);
}

.task-done-icon {
    font-size: 11px;
    color: var(--text-primary);
}

.task-error-icon {
    font-size: 11px;
    color: var(--error);
}

.task-track {
    height: 4px;
    overflow: hidden;
    border-radius: 3px;
    background: var(--bg-tertiary);
}

.task-track span {
    display: block;
    height: 100%;
    border-radius: 3px;
    background: var(--primary);
}

/* Notifications */
.notif-grid {
    display: grid;
    grid-template-columns: minmax(0, 1.4fr) minmax(110px, 0.6fr);
    gap: 10px;
}

.notif-list {
    overflow: hidden;
    border: 1px solid var(--border-light);
    border-radius: 7px;
    background: var(--bg-secondary);
}

.notif-list :deep(.notif-header) {
    background: var(--island-surface);
    padding: 4px 6px;
    font-size: 12px;
}

.notif-legend {
    display: flex;
    flex-direction: column;
    gap: 7px;
    justify-content: center;
    font-size: 12px;
    color: var(--text-secondary);
}

.notif-legend-row {
    display: flex;
    align-items: center;
    gap: 7px;
}

/* Banners */
.banner-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.banner {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    padding: 8px 10px;
    border-radius: 7px;
    border: 1px solid;
    font-size: 12px;
    line-height: 1.4;
}

.banner > .bi {
    flex: 0 0 auto;
    margin-top: 1px;
    font-size: 13px;
}

.banner-text {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
}

.banner-text strong {
    font-weight: var(--font-weight-semibold);
}

.banner--info {
    background: color-mix(in srgb, var(--info) 7%, white);
    border-color: color-mix(in srgb, var(--info) 22%, white);
    color: var(--primary-dark);
}

.banner--info .banner-text span {
    color: var(--text-secondary);
}

.banner--success {
    background: color-mix(in srgb, var(--success) 7%, white);
    border-color: color-mix(in srgb, var(--success) 22%, white);
    color: var(--success);
}

.banner--success .banner-text span {
    color: var(--text-secondary);
}

.banner--warning {
    background: color-mix(in srgb, var(--accent-orange) 8%, white);
    border-color: color-mix(in srgb, var(--accent-orange) 24%, white);
    color: #a35a12;
}

.banner--warning .banner-text span {
    color: var(--text-secondary);
}

.banner--danger {
    background: color-mix(in srgb, var(--error) 7%, white);
    border-color: color-mix(in srgb, var(--error) 22%, white);
    color: var(--error);
}

.banner--danger .banner-text span {
    color: var(--text-secondary);
}

/* Loading card */
.loading-card {
    padding: 12px 14px;
    border: 1px solid var(--border-light);
    border-radius: 8px;
    background: var(--island-surface);
    box-shadow: var(--shadow-sm);
    font-size: 12px;
}

.loading-head {
    display: flex;
    align-items: center;
    gap: 7px;
    margin-bottom: 7px;
    font-size: 13px;
}

.loading-head .spinner-border {
    width: 11px;
    height: 11px;
    border-width: 1.5px;
    color: var(--primary);
}

.loading-title {
    flex: 1;
    min-width: 0;
}

.loading-section {
    margin: 8px 0 3px;
    font-size: 10px;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--text-tertiary);
}

.loading-step {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 2px 0;
}

.step-icon {
    display: inline-flex;
    justify-content: center;
    width: 16px;
    font-size: 10px;
}

.loading-step .spinner-border {
    width: 10px;
    height: 10px;
    border-width: 1.5px;
    color: var(--primary);
}

.loading-step.step-done .step-icon {
    color: var(--success);
}

.loading-step.step-pending {
    color: var(--text-tertiary);
}

.step-label {
    flex: 1;
    min-width: 0;
}

.step-detail,
.step-ms,
.step-pct {
    color: var(--text-secondary);
    font-size: 10.5px;
}

.step-bar {
    flex-basis: 100%;
    height: 4px;
    margin-left: 22px;
    overflow: hidden;
    border-radius: 2px;
    background: var(--bg-tertiary);
}

.step-bar span {
    display: block;
    height: 100%;
    background: var(--primary);
}

.loading-error {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-top: 11px;
    padding: 7px 9px;
    border-radius: 6px;
    background: color-mix(in srgb, var(--error) 7%, white);
    color: var(--error);
    font-size: 11.5px;
}

.loading-error span {
    color: color-mix(in srgb, var(--error) 80%, #333);
}

/* Tooltips & spinners */
.tooltip-demo {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 12px;
}

.static-tooltip {
    max-width: 260px;
    padding: 7px 12px 6px;
    border-radius: 6px;
    background: rgba(0, 0, 0, 0.8);
    color: #fff;
    font-size: 12.5px;
    line-height: 1.3;
}

.spinners {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    font-size: 12px;
}

.spinners .spinner-border-sm,
.spinners .spinner-grow-sm {
    width: 14px;
    height: 14px;
}

.spinners .load-amber {
    color: #f0a500;
}

.divider-note {
    width: 100%;
    height: 1px;
    background: var(--border-light);
}

@media (max-width: 560px) {
    .notif-grid {
        grid-template-columns: 1fr;
    }
}
</style>
