<script setup lang="ts">
// The confirmation dialog card itself, without the overlay. ConfirmHost wraps it in a
// backdrop and drives it from the confirm store; the UI showcase embeds it directly.
import { computed, ref } from 'vue'
import type { ConfirmCheckboxOption, ConfirmInputOption, ConfirmTagHighlight, ConfirmVariant } from '@/data/stores/confirmStore'
import TagBadge from '@/components/tagtree/TagBadge.vue'

const props = withDefaults(defineProps<{
    message?: string
    subject?: string
    subjectIcon?: string
    details?: string | string[]
    variant?: ConfirmVariant
    icon?: string
    confirmLabel?: string
    cancelLabel?: string
    checkbox?: ConfirmCheckboxOption
    input?: ConfirmInputOption
    highlight?: string
    highlightTag?: ConfirmTagHighlight
    /** A substring of the message to render in the danger/accent colour. */
    emphasis?: string
    loading?: boolean
}>(), {
    variant: 'default'
})

const emits = defineEmits<{
    (e: 'confirm', payload: { checked: boolean; value: string }): void
    (e: 'cancel', payload: { checked: boolean; value: string }): void
}>()

const checked = ref(props.checkbox?.checked ?? false)
const value = ref(props.input?.value ?? '')
const cancelBtn = ref<HTMLButtonElement | null>(null)
const confirmBtn = ref<HTMLButtonElement | null>(null)
const inputElem = ref<HTMLInputElement | HTMLTextAreaElement | null>(null)

const variant = computed<ConfirmVariant>(() => props.variant ?? 'default')
const defaultIcon = computed(() => {
    if (variant.value === 'danger') return 'bi-trash3'
    if (variant.value === 'warning') return 'bi-exclamation-triangle'
    return 'bi-question-circle'
})
const explanation = computed(() => {
    const lines = [
        props.message,
        ...(Array.isArray(props.details) ? props.details : [props.details]),
    ].filter(Boolean)
    return lines.join('\n')
})
type PartKind = 'plain' | 'tag' | 'inline' | 'emphasis'
interface MessagePart {
    text: string
    kind: PartKind
}

function splitParts(parts: MessagePart[], mark: string | undefined, kind: PartKind): MessagePart[] {
    if (!mark) return parts
    return parts.flatMap(part => {
        if (part.kind !== 'plain' || !part.text.includes(mark)) return [part]
        const chunks = part.text.split(mark)
        const next: MessagePart[] = []
        chunks.forEach((chunk, index) => {
            if (chunk) next.push({ text: chunk, kind: 'plain' })
            if (index < chunks.length - 1) next.push({ text: mark, kind })
        })
        return next
    })
}

const explanationParts = computed<MessagePart[]>(() => {
    let parts: MessagePart[] = [{ text: explanation.value, kind: 'plain' }]
    const mark = props.highlight ?? props.highlightTag?.name
    parts = splitParts(parts, mark, props.highlightTag ? 'tag' : 'inline')
    parts = splitParts(parts, props.emphasis, 'emphasis')
    return parts
})
const confirmDisabled = computed(() => {
    if (props.loading) return true
    if (props.input?.required && !value.value.trim()) return true
    return false
})
const titleId = `confirm-title-${Math.random().toString(36).slice(2, 8)}`

function getValue() {
    return { checked: checked.value, value: value.value }
}

function onConfirm() {
    if (confirmDisabled.value) return
    emits('confirm', getValue())
}

function onCancel() {
    emits('cancel', getValue())
}

// Called by ConfirmHost once the dialog is on screen. Destructive dialogs focus
// Cancel first; a dialog asking for details focuses its field.
function focusInitial() {
    if (props.input && !props.input.multiline) {
        inputElem.value?.focus()
        ;(inputElem.value as HTMLInputElement | null)?.select?.()
        return
    }
    if (props.input?.multiline) {
        inputElem.value?.focus()
        return
    }
    if (variant.value === 'default' && confirmBtn.value && !confirmDisabled.value) {
        confirmBtn.value.focus()
    } else {
        cancelBtn.value?.focus()
    }
}

defineExpose({ focusInitial, getValue })
</script>

<template>
    <div class="cd-card" :class="'cd-' + variant" role="alertdialog" aria-modal="true"
        :aria-labelledby="titleId" tabindex="-1">
        <div class="cd-bar">
            <h2 :id="titleId" class="cd-title">{{ $t('modals.confirm.header') }}</h2>
            <button type="button" class="cd-close" :aria-label="$t('close')" @click="onCancel">
                <i class="bi bi-x-lg" aria-hidden="true" />
            </button>
        </div>

        <div class="cd-body">
            <p v-if="explanation" class="cd-message"><template v-for="(part, index) in explanationParts"
                    :key="index"><TagBadge v-if="part.kind === 'tag'" class="cd-inline-tag"
                        :id="highlightTag?.id" :name="highlightTag?.name" :color="highlightTag?.color" /><span
                        v-else-if="part.kind === 'inline'" class="cd-inline">{{ part.text }}</span><span
                        v-else-if="part.kind === 'emphasis'" class="cd-emphasis">{{ part.text }}</span><template
                        v-else>{{ part.text }}</template></template></p>

            <div v-if="subject" class="cd-context">
                <div class="cd-subject">
                    <i v-if="subjectIcon" class="bi" :class="subjectIcon" aria-hidden="true" />
                    <span>{{ subject }}</span>
                </div>
            </div>

            <label v-if="checkbox" class="cd-check" :class="{ 'cd-check--on': checked }">
                <input v-model="checked" type="checkbox" :disabled="checkbox.disabled" />
                <span class="cd-check-text">
                    <span class="cd-check-label">{{ checkbox.label }}</span>
                    <span v-if="checkbox.hint" class="cd-hint">{{ checkbox.hint }}</span>
                </span>
            </label>

            <label v-if="input" class="cd-field">
                <span v-if="input.label" class="cd-field-label">{{ input.label }}</span>
                <textarea v-if="input.multiline" ref="inputElem" v-model="value" class="cd-input cd-textarea"
                    :placeholder="input.placeholder" rows="3" />
                <input v-else ref="inputElem" v-model="value" type="text" class="cd-input"
                    :placeholder="input.placeholder" />
                <span v-if="input.hint" class="cd-hint">{{ input.hint }}</span>
            </label>
        </div>

        <div class="cd-foot">
            <button ref="cancelBtn" type="button" class="cd-btn" @click="onCancel">
                {{ cancelLabel ?? $t('cancel') }}
                <kbd class="cd-key">Esc</kbd>
            </button>
            <button ref="confirmBtn" type="button" class="cd-btn cd-confirm" :disabled="confirmDisabled"
                @click="onConfirm">
                <span v-if="loading" class="spinner-border" role="status" aria-hidden="true" />
                {{ confirmLabel ?? $t('confirm') }}
                <kbd v-if="!loading" class="cd-key">↵</kbd>
            </button>
        </div>
    </div>
</template>

<style scoped>
.cd-card {
    display: flex;
    flex-direction: column;
    width: 430px;
    max-width: 100%;
    box-sizing: border-box;
    overflow: hidden;
    color: var(--text-primary);
    font-family: var(--font-family);
    font-size: 13px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.2), 0 2px 6px rgba(0, 0, 0, 0.08);
}

/* Quiet tool-window title bar, same vocabulary as Modal2 / the showcase shells. */
.cd-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    height: 32px;
    flex: 0 0 auto;
    padding: 0 5px 0 11px;
    box-sizing: border-box;
    background: var(--bg-secondary);
    border-bottom: 1px solid var(--island-border);
}

.cd-title {
    flex: 1;
    min-width: 0;
    margin: 0;
    overflow: hidden;
    font-size: 11px;
    font-weight: var(--font-weight-semibold);
    line-height: 1.2;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    color: var(--text-secondary);
    text-overflow: ellipsis;
    white-space: nowrap;
}

.cd-close {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    width: 22px;
    height: 22px;
    flex: 0 0 auto;
    padding: 0;
    border: none !important;
    border-radius: 4px !important;
    background: none;
    color: var(--text-secondary);
    font-size: 10px !important;
    cursor: pointer;
    transition: background-color var(--transition-fast), color var(--transition-fast);
}

.cd-close:hover {
    background: var(--hover-bg);
    color: var(--text-primary);
}

.cd-close:focus-visible {
    outline: 1px solid var(--focus-ring);
    outline-offset: -1px;
}

.cd-body {
    display: flex;
    flex-direction: column;
    padding: 13px 14px 12px;
}

.cd-message {
    margin: 0;
    font-size: 13px;
    line-height: 1.45;
    color: var(--text-primary);
    white-space: pre-line;
}

.cd-inline {
    font-family: var(--font-mono);
    font-size: 12px;
}

.cd-emphasis {
    color: var(--error);
}

.cd-inline-tag {
    display: inline-block;
    vertical-align: baseline;
    margin: 0 1px;
}

.cd-message + .cd-context {
    margin-top: 10px;
}

.cd-context {
    margin-top: 10px;
}

.cd-subject {
    display: flex;
    align-items: flex-start;
    gap: 7px;
    min-width: 0;
    font-family: var(--font-mono);
    font-size: 11.5px;
    line-height: 1.4;
    color: var(--text-primary);
    overflow-wrap: anywhere;
}

.cd-subject .bi {
    flex: 0 0 auto;
    margin-top: 1px;
    font-size: 11px;
    color: var(--text-tertiary);
}

.cd-check {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin-top: 10px;
    padding: 8px 10px;
    background: var(--island-surface);
    border: 1px solid var(--border-light);
    border-radius: 6px;
    font-size: 13px;
    line-height: 1.35;
    cursor: pointer;
    transition: background-color var(--transition-fast), border-color var(--transition-fast);
}

.cd-check:hover {
    border-color: var(--border-color);
    background: var(--bg-secondary);
}

.cd-check--on {
    border-color: color-mix(in srgb, var(--primary) 40%, var(--border-light));
    background: color-mix(in srgb, var(--primary-light) 55%, white);
}

.cd-check--on:hover {
    border-color: color-mix(in srgb, var(--primary) 55%, white);
    background: var(--primary-light);
}

.cd-check input {
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    margin: 2px 0 0;
    accent-color: var(--primary);
    cursor: pointer;
}

.cd-check-text {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
}

.cd-check-label {
    color: var(--text-primary);
    font-weight: var(--font-weight-medium);
}

.cd-hint {
    display: block;
    margin-top: 2px;
    font-size: 11.5px;
    line-height: 1.4;
    color: var(--text-tertiary);
}

.cd-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-top: 10px;
}

.cd-field-label {
    font-size: 10.5px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.03em;
    text-transform: uppercase;
    color: var(--text-secondary);
}

.cd-input {
    box-sizing: border-box;
    width: 100%;
    height: 30px;
    padding: 4px 8px;
    font-family: inherit;
    font-size: 13px !important;
    line-height: normal;
    color: var(--text-primary);
    background: var(--bg-primary);
    border: 1px solid var(--border-color);
    border-radius: 6px;
    outline: none;
    transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
}

.cd-input::placeholder {
    color: var(--text-tertiary);
}

.cd-input:hover {
    border-color: var(--border-dark);
}

.cd-input:focus {
    border-color: var(--focus-ring);
    box-shadow: 0 0 0 1px var(--focus-ring);
}

.cd-textarea {
    height: auto;
    min-height: 64px;
    padding: 6px 8px;
    resize: vertical;
    line-height: 1.45;
}

.cd-foot {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 7px;
    padding: 9px 12px;
    border-top: 1px solid var(--border-light);
}

.cd-btn {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 5px;
    height: 30px;
    padding: 0 11px;
    box-sizing: border-box;
    border: 1px solid var(--border-color);
    border-radius: 6px !important;
    background: var(--bg-primary);
    color: var(--text-primary);
    font-size: 13px !important;
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
    cursor: pointer;
    transition: background-color var(--transition-fast), border-color var(--transition-fast);
}

.cd-btn:hover:not(:disabled) {
    background: var(--hover-bg);
}

.cd-btn:focus-visible {
    border-color: var(--focus-ring);
    box-shadow: 0 0 0 1px var(--focus-ring);
    outline: none;
}

.cd-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
}

.cd-confirm {
    border-color: var(--primary);
    background: var(--primary);
    color: var(--text-inverse);
}

.cd-confirm:hover:not(:disabled) {
    border-color: var(--primary-dark);
    background: var(--primary-dark);
}

.cd-confirm:focus-visible {
    box-shadow: 0 0 0 1px var(--bg-primary), 0 0 0 2px var(--primary);
}

.cd-danger .cd-confirm {
    border-color: var(--error);
    background: var(--error);
}

.cd-danger .cd-confirm:hover:not(:disabled) {
    border-color: color-mix(in srgb, var(--error) 82%, black);
    background: color-mix(in srgb, var(--error) 82%, black);
}

.cd-danger .cd-confirm:focus-visible {
    box-shadow: 0 0 0 1px var(--bg-primary), 0 0 0 2px var(--error);
}

.cd-warning .cd-confirm {
    border-color: var(--accent-orange);
    background: var(--accent-orange);
}

.cd-warning .cd-confirm:hover:not(:disabled) {
    border-color: color-mix(in srgb, var(--accent-orange) 82%, black);
    background: color-mix(in srgb, var(--accent-orange) 82%, black);
}

.cd-warning .cd-confirm:focus-visible {
    box-shadow: 0 0 0 1px var(--bg-primary), 0 0 0 2px var(--accent-orange);
}

.cd-key {
    display: inline-block;
    min-width: 16px;
    margin: 0 -3px 0 1px;
    padding: 0 4px;
    box-sizing: border-box;
    border-radius: 3px;
    background: var(--bg-tertiary);
    color: var(--text-tertiary);
    font-family: inherit;
    font-size: 10px;
    font-weight: var(--font-weight-normal);
    line-height: 15px;
    text-align: center;
}

.cd-confirm .cd-key {
    background: rgba(255, 255, 255, 0.2);
    color: rgba(255, 255, 255, 0.9);
}

.cd-confirm .spinner-border {
    width: 11px;
    height: 11px;
    border-width: 1.5px;
}
</style>
