<script setup lang="ts">
// Global overlay for the confirm store: mounted once in App.vue, so any view or
// store can call askConfirm() / confirmDialog() without owning a modal component.
import { nextTick, ref, watch } from 'vue'
import { useConfirmStore } from '@/data/stores/confirmStore'
import ConfirmDialog from './ConfirmDialog.vue'

const confirm = useConfirmStore()
const dialog = ref<InstanceType<typeof ConfirmDialog> | null>(null)
const panelWrap = ref<HTMLElement | null>(null)
let lastFocus: HTMLElement | null = null

watch(() => confirm.current?.id, async (id) => {
    if (id) {
        if (!lastFocus && document.activeElement instanceof HTMLElement) lastFocus = document.activeElement
        await nextTick()
        dialog.value?.focusInitial()
    } else if (lastFocus) {
        lastFocus.focus()
        lastFocus = null
    }
}, { immediate: true })

function onConfirm(payload: { checked: boolean; value: string }) {
    confirm.settle({ confirmed: true, ...payload })
}

function onCancel(payload?: { checked: boolean; value: string }) {
    const values = payload ?? dialog.value?.getValue() ?? { checked: false, value: '' }
    confirm.settle({ confirmed: false, ...values })
}

function onBackdropClick() {
    onCancel()
}

function focusableElements(): HTMLElement[] {
    if (!panelWrap.value) return []
    return Array.from(panelWrap.value.querySelectorAll<HTMLElement>(
        'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])'
    )).filter(el => el.offsetParent !== null)
}

function onKeydown(e: KeyboardEvent) {
    // The dialog owns the keyboard while it is open: do not let app shortcuts fire.
    e.stopPropagation()
    if (e.key === 'Escape') {
        e.preventDefault()
        onCancel()
        return
    }
    if (e.key === 'Enter') {
        const target = e.target as HTMLElement | null
        if (target?.tagName === 'BUTTON') return
        if (target?.tagName === 'TEXTAREA' && !(e.metaKey || e.ctrlKey)) return
        e.preventDefault()
        const button = panelWrap.value?.querySelector<HTMLButtonElement>('.cd-confirm')
        if (button && !button.disabled) button.click()
        return
    }
    if (e.key === 'Tab') {
        const items = focusableElements()
        if (!items.length) return
        const first = items[0]
        const last = items[items.length - 1]
        const active = document.activeElement as HTMLElement | null
        if (e.shiftKey && (active === first || !panelWrap.value?.contains(active))) {
            e.preventDefault()
            last.focus()
        } else if (!e.shiftKey && (active === last || !panelWrap.value?.contains(active))) {
            e.preventDefault()
            first.focus()
        }
    }
}
</script>

<template>
    <Teleport to="body">
        <Transition name="confirm-overlay">
            <div v-if="confirm.current" class="confirm-overlay" @mousedown.self="onBackdropClick"
                @keydown="onKeydown">
                <div ref="panelWrap" class="confirm-panel">
                    <ConfirmDialog ref="dialog" :key="confirm.current.id"
                        :message="confirm.current.message" :subject="confirm.current.subject"
                        :subject-icon="confirm.current.subjectIcon"
                        :details="confirm.current.details" :variant="confirm.current.variant"
                        :icon="confirm.current.icon" :confirm-label="confirm.current.confirmLabel"
                        :cancel-label="confirm.current.cancelLabel" :checkbox="confirm.current.checkbox"
                        :input="confirm.current.input" :highlight="confirm.current.highlight"
                        :highlight-tag="confirm.current.highlightTag"
                        :emphasis="confirm.current.emphasis"
                        @confirm="onConfirm" @cancel="onCancel" />
                </div>
            </div>
        </Transition>
    </Teleport>
</template>

<style scoped>
.confirm-overlay {
    position: fixed;
    inset: 0;
    z-index: 11000;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 24px;
    box-sizing: border-box;
    background: rgba(0, 0, 0, 0.48);
    backdrop-filter: blur(2px);
}

.confirm-panel {
    display: flex;
    max-width: 100%;
    max-height: 100%;
    overflow: auto;
    border-radius: var(--island-radius);
}

.confirm-overlay-enter-active,
.confirm-overlay-leave-active {
    transition: opacity 120ms ease-out;
}

.confirm-overlay-enter-active .confirm-panel,
.confirm-overlay-leave-active .confirm-panel {
    transition: transform 140ms ease-out, opacity 120ms ease-out;
}

.confirm-overlay-enter-from,
.confirm-overlay-leave-to {
    opacity: 0;
}

.confirm-overlay-enter-from .confirm-panel,
.confirm-overlay-leave-to .confirm-panel {
    opacity: 0;
    transform: translateY(6px) scale(0.98);
}

@media (prefers-reduced-motion: reduce) {
    .confirm-overlay-enter-active,
    .confirm-overlay-leave-active,
    .confirm-overlay-enter-active .confirm-panel,
    .confirm-overlay-leave-active .confirm-panel {
        transition: none;
    }
}
</style>
