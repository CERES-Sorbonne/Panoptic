<script setup lang="ts">
import { ref } from 'vue'
import ConfirmDialog from '@/components/modals/ConfirmDialog.vue'
import { askConfirm, type ConfirmResult } from '@/data/stores/confirmStore'

const dangerKey = ref(0)
const optionsKey = ref(0)
const dangerResult = ref('')
const optionsResult = ref('')
const liveResult = ref('')
const liveBusy = ref(false)

function describe(label: string, result: ConfirmResult) {
    const parts = [result.confirmed ? 'confirmed' : 'cancelled']
    if (result.checked) parts.push('checkbox on')
    if (result.value) parts.push(`value “${result.value}”`)
    return `${label}: ${parts.join(' · ')}`
}

function onDangerConfirm(payload: { checked: boolean; value: string }) {
    dangerResult.value = describe('Remove source', { confirmed: true, ...payload })
}

function onDangerCancel(payload: { checked: boolean; value: string }) {
    dangerResult.value = describe('Remove source', { confirmed: false, ...payload })
}

function onOptionsConfirm(payload: { checked: boolean; value: string }) {
    optionsResult.value = describe('Delete project', { confirmed: true, ...payload })
}

function onOptionsCancel(payload: { checked: boolean; value: string }) {
    optionsResult.value = describe('Delete project', { confirmed: false, ...payload })
}

async function openLive(kind: 'danger' | 'options' | 'warning' | 'simple') {
    liveBusy.value = true
    try {
        let result: ConfirmResult
        if (kind === 'danger') {
            result = await askConfirm({
                subject: '/Volumes/Archive/herbarium/angiosperms',
                subjectIcon: 'bi-hdd',
                message: 'Removing this file source will delete every image that only comes from this source.',
                details: 'This removes the source and its folders from Panoptic. Files on disk are left untouched.',
                confirmLabel: 'Remove',
                cancelLabel: 'Cancel',
                variant: 'danger',
                icon: 'bi-trash3',
            })
        } else if (kind === 'options') {
            result = await askConfirm({
                message: '“Botanical Archive” will be removed from the project list.',
                confirmLabel: 'Delete',
                cancelLabel: 'Cancel',
                variant: 'danger',
                icon: 'bi-trash3',
                checkbox: {
                    label: 'Also delete the project files from disk',
                    checked: false,
                },
            })
        } else if (kind === 'warning') {
            result = await askConfirm({
                details: 'This project is already known in another folder:\n/data/projects/botanical-archive\n\nDid it move?',
                confirmLabel: 'Yes, it moved',
                cancelLabel: 'Cancel',
                variant: 'warning',
                icon: 'bi-folder-symlink',
            })
        } else {
            result = await askConfirm({
                message: 'The action will be applied to 3 selected images.',
                confirmLabel: 'Run action',
                cancelLabel: 'Cancel',
            })
        }
        liveResult.value = describe(kind, result)
    } finally {
        liveBusy.value = false
    }
}
</script>

<template>
    <div class="sc-stack">
        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Confirmation dialog</h3>
                <p class="sc-card-hint">
                    Live <span class="sc-code">ConfirmDialog</span> component. Supports a context block, details,
                    and an optional checkbox — all returned to the caller with the answer.
                </p>
            </div>
            <div class="dialog-grid">
                <div class="dialog-column">
                    <div class="dialog-stage">
                        <ConfirmDialog :key="dangerKey"
                            subject="/Volumes/Archive/herbarium/angiosperms" subject-icon="bi-hdd"
                            message="Removing this file source will delete every image that only comes from this source."
                            details="This removes the source and its folders from Panoptic. Files on disk are left untouched."
                            confirm-label="Remove" cancel-label="Cancel" variant="danger" icon="bi-trash3"
                            @confirm="onDangerConfirm" @cancel="onDangerCancel" />
                    </div>
                    <div class="dialog-note">
                        <span class="sc-label">Danger · plain confirmation</span>
                        <span v-if="dangerResult" class="dialog-result sc-code">{{ dangerResult }}</span>
                        <span v-else class="sc-hint">Click a button in the dialog to see the returned result.</span>
                    </div>
                </div>

                <div class="dialog-column">
                    <div class="dialog-stage dialog-stage--tall">
                        <ConfirmDialog :key="optionsKey"
                            message="“Botanical Archive” will be removed from the project list."
                            confirm-label="Delete" cancel-label="Cancel" variant="danger" icon="bi-trash3"
                            :checkbox="{
                                label: 'Also delete the project files from disk'
                            }"
                            @confirm="onOptionsConfirm" @cancel="onOptionsCancel" />
                    </div>
                    <div class="dialog-note">
                        <span class="sc-label">Danger · checkbox</span>
                        <span v-if="optionsResult" class="dialog-result sc-code">{{ optionsResult }}</span>
                        <span v-else class="sc-hint">Toggle the box, then confirm or cancel.</span>
                    </div>
                </div>
            </div>
        </div>

        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Global overlay API</h3>
                <p class="sc-card-hint">
                    <span class="sc-code">ConfirmHost</span> is mounted once in <span class="sc-code">App.vue</span>.
                    Any view or store can ask a question with a promise:
                    <span class="sc-code">const res = await askConfirm({ ... })</span>.
                    Esc cancels, Enter confirms, focus is trapped and restored.
                </p>
            </div>
            <div class="live-actions">
                <button type="button" class="sc-btn sc-btn--danger-solid" :disabled="liveBusy"
                    @click="openLive('danger')">
                    <i class="bi bi-trash3" /> Open destructive confirm
                </button>
                <button type="button" class="sc-btn" :disabled="liveBusy" @click="openLive('options')">
                    <i class="bi bi-ui-checks" /> Open confirm with details
                </button>
                <button type="button" class="sc-btn" :disabled="liveBusy" @click="openLive('warning')">
                    <i class="bi bi-exclamation-triangle" /> Warning confirm
                </button>
                <button type="button" class="sc-btn" :disabled="liveBusy" @click="openLive('simple')">
                    <i class="bi bi-question-circle" /> Simple confirm
                </button>
                <span class="sc-spacer" />
                <span v-if="liveResult" class="dialog-result sc-code">{{ liveResult }}</span>
            </div>
        </div>

        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Modal shells</h3>
                <p class="sc-card-hint">
                    Island modal surfaces: 10px radius, 1px border, soft depth and a quiet header. Same vocabulary as
                    <span class="sc-code">Modal2</span> / <span class="sc-code">ActionForm</span>.
                </p>
            </div>
            <div class="modal-grid">
                <div class="modal-stage">
                    <div class="mock-modal">
                        <div class="mock-modal-head">
                            <span class="mock-modal-title">Add image type</span>
                            <span class="mock-close"><i class="bi bi-x-lg" /></span>
                        </div>
                        <div class="mock-modal-body">
                            <div class="modal-fields">
                                <div class="fields-row">
                                    <label class="sc-field">
                                        <span class="sc-field-label">Name</span>
                                        <input class="sc-input" type="text" value="Large preview" />
                                    </label>
                                    <label class="sc-field">
                                        <span class="sc-field-label">Format</span>
                                        <select class="sc-select">
                                            <option>webp</option>
                                            <option>jpeg</option>
                                            <option>png</option>
                                        </select>
                                    </label>
                                </div>
                                <div class="fields-row">
                                    <label class="sc-field">
                                        <span class="sc-field-label">Max width (px)</span>
                                        <input class="sc-input sc-num" type="number" value="512" />
                                    </label>
                                    <label class="sc-field">
                                        <span class="sc-field-label">Max height (px)</span>
                                        <input class="sc-input sc-num" type="number" value="512" />
                                    </label>
                                </div>
                                <label class="sc-switch">
                                    <input type="checkbox" checked />
                                    <span>Generate on import</span>
                                </label>
                            </div>
                        </div>
                        <div class="mock-modal-foot">
                            <button type="button" class="sc-btn">Cancel <kbd class="sc-key">Esc</kbd></button>
                            <button type="button" class="sc-btn sc-btn--primary">Create <kbd class="sc-key">↵</kbd></button>
                        </div>
                    </div>
                </div>

                <div class="modal-stage">
                    <div class="mock-modal">
                        <div class="mock-modal-head">
                            <span class="mock-modal-title">Add an image source</span>
                            <span class="mock-close"><i class="bi bi-x-lg" /></span>
                        </div>
                        <div class="mock-modal-body source-choice">
                            <div class="source-card">
                                <i class="bi bi-folder source-card-icon" />
                                <span>Local folder</span>
                                <small>Pick a folder on this computer</small>
                            </div>
                            <div class="source-card selected">
                                <i class="bi bi-globe2 source-card-icon" />
                                <span>IIIF</span>
                                <small>Manifest or collection URL</small>
                            </div>
                        </div>
                        <div class="mock-modal-foot mock-modal-foot--between">
                            <span class="source-path sc-code">/Volumes/Archive/herbarium</span>
                            <button type="button" class="sc-btn sc-btn--primary">Choose folder</button>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Dialog variants</h3>
                <p class="sc-card-hint">Default (question), warning (attention) and danger (destructive) icon treatments.</p>
            </div>
            <div class="variant-row">
                <div class="variant-item">
                    <span class="variant-icon variant-default"><i class="bi bi-question-circle" /></span>
                    <div><strong>Default</strong><span>Neutral confirmation, asks before continuing.</span></div>
                </div>
                <div class="variant-item">
                    <span class="variant-icon variant-warning"><i class="bi bi-exclamation-triangle" /></span>
                    <div><strong>Warning</strong><span>Irreversible or surprising outcome; confirm button is orange.</span></div>
                </div>
                <div class="variant-item">
                    <span class="variant-icon variant-danger"><i class="bi bi-trash3" /></span>
                    <div><strong>Danger</strong><span>Deletes data; focus starts on Cancel, confirm button is red.</span></div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.dialog-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
}

.dialog-column {
    display: flex;
    flex-direction: column;
    gap: 8px;
    min-width: 0;
}

.dialog-stage {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 310px;
    padding: 18px;
    border-radius: 9px;
    background: rgba(23, 30, 38, 0.42);
    backdrop-filter: blur(2px);
}

.dialog-stage--tall {
    min-height: 390px;
}

.dialog-stage :deep(.cd-card) {
    box-shadow: 0 16px 40px rgba(0, 0, 0, 0.2);
}

.dialog-note {
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-height: 34px;
    padding: 0 2px;
}

.dialog-result {
    align-self: flex-start;
    color: var(--primary-dark);
}

.live-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
}

.modal-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
}

.modal-stage {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 270px;
    padding: 18px;
    border-radius: 9px;
    background: rgba(23, 30, 38, 0.42);
    backdrop-filter: blur(2px);
}

.mock-modal {
    width: 430px;
    max-width: 100%;
    overflow: hidden;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: 0 16px 40px rgba(0, 0, 0, 0.2);
}

.mock-modal-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 32px;
    padding: 0 6px 0 12px;
    background: var(--bg-secondary);
    border-bottom: 1px solid var(--island-border);
}

.mock-modal-title {
    font-size: 11px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.03em;
    text-transform: uppercase;
    color: var(--text-secondary);
}

.mock-close {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border-radius: 4px;
    color: var(--text-secondary);
    font-size: 11px;
}

.mock-close:hover {
    background: var(--hover-bg);
    color: var(--text-primary);
}

.mock-modal-body {
    padding: 14px 14px 12px;
}

.modal-fields {
    display: flex;
    flex-direction: column;
    gap: 10px;
}

.fields-row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
}

.mock-modal-foot {
    display: flex;
    justify-content: flex-end;
    gap: 7px;
    padding: 9px 12px;
    border-top: 1px solid var(--border-light);
}

.mock-modal-foot--between {
    align-items: center;
    justify-content: space-between;
}

.source-path {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.source-choice {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
    padding: 18px 14px;
}

.source-card {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    padding: 14px 10px;
    border: 1px solid var(--border-color);
    border-radius: 8px;
    background: var(--island-surface);
    text-align: center;
    font-size: 13px;
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: border-color var(--transition-fast), background-color var(--transition-fast);
}

.source-card small {
    font-size: 11px;
    font-weight: 400;
    color: var(--text-tertiary);
}

.source-card:hover,
.source-card.selected {
    border-color: var(--primary);
    background: var(--primary-light);
    color: var(--primary);
}

.source-card-icon {
    font-size: 28px;
    color: var(--primary);
}

.variant-row {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 10px;
}

.variant-item {
    display: flex;
    align-items: flex-start;
    gap: 9px;
    padding: 10px;
    border: 1px solid var(--border-light);
    border-radius: 8px;
    background: var(--bg-secondary);
    font-size: 12px;
    line-height: 1.4;
}

.variant-item > div {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
}

.variant-item span {
    color: var(--text-secondary);
}

.variant-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 30px;
    height: 30px;
    flex: 0 0 auto;
    border-radius: 8px;
    font-size: 14px;
}

.variant-default {
    background: var(--primary-light);
    color: var(--primary);
}

.variant-warning {
    background: color-mix(in srgb, var(--accent-orange) 13%, white);
    color: var(--accent-orange);
}

.variant-danger {
    background: color-mix(in srgb, var(--error) 11%, white);
    color: var(--error);
}

@media (max-width: 900px) {
    .dialog-grid,
    .modal-grid {
        grid-template-columns: 1fr;
    }

    .variant-row {
        grid-template-columns: 1fr;
    }
}

@media (max-width: 480px) {
    .fields-row,
    .source-choice {
        grid-template-columns: 1fr;
    }
}
</style>
