<script setup lang="ts">
const props = defineProps<{
    icon?: string
    loading?: boolean
    disabled?: boolean
    variant?: 'primary' | 'danger' | 'ghost'
}>()
</script>

<template>
    <button type="button" class="settings-btn" :class="props.variant" :disabled="props.disabled || props.loading">
        <span v-if="props.loading" class="spinner-border" role="status" aria-hidden="true" />
        <i v-else-if="props.icon" class="bi" :class="props.icon" />
        <slot />
    </button>
</template>

<style scoped>
.settings-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    padding: 3px 10px;
    font-size: 13px;
    line-height: 1.3;
    white-space: nowrap;
    color: var(--text-color);
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: 6px;
    transition: background-color var(--transition-fast), border-color var(--transition-fast);
}

.settings-btn:hover:not(:disabled) {
    background: var(--hover-bg);
    border-color: var(--border-dark);
}

.settings-btn:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 1px;
}

.settings-btn:disabled {
    opacity: 0.5;
}

.primary {
    color: var(--text-inverse);
    background: var(--primary);
    border-color: var(--primary);
}

.primary:hover:not(:disabled) {
    background: var(--primary-dark);
    border-color: var(--primary-dark);
}

.danger {
    color: var(--error);
}

.ghost {
    padding: 3px 7px;
    color: var(--text-secondary);
    background: none;
    border-color: transparent;
}

.spinner-border {
    width: 12px;
    height: 12px;
    border-width: 2px;
}
</style>
