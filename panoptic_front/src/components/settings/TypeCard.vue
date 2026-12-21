<script setup lang="ts">
// Card of an image type or a vector type: name, details, how many images have it, actions.
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import NumText from '@/components/utils/NumText.vue'
import WithToolTip from '@/components/tooltips/withToolTip.vue'
import SettingsButton from './SettingsButton.vue'

const props = defineProps<{
    count: number
    total: number
    // The counts are not known yet
    loading?: boolean
    // A task is filling this type
    running?: boolean
    deleteQuestion: string
    remove: () => Promise<void>
}>()

const { locale } = useI18n({ useScope: 'global' })

const complete = computed(() => props.total > 0 && props.count >= props.total)
const missing = computed(() => Math.max(0, props.total - props.count))
const ratio = computed(() => props.total > 0 ? Math.min(1, props.count / props.total) : 0)
// Rounded down: 100% only when nothing is missing
const percent = computed(() => Math.floor(ratio.value * 100))

const confirming = ref(false)
const deleting = ref(false)

function format(n: number) {
    return n.toLocaleString(locale.value)
}

async function confirmDelete() {
    deleting.value = true
    try {
        await props.remove()
    } finally {
        deleting.value = false
        confirming.value = false
    }
}
</script>

<template>
    <article class="type-card">
        <div class="top">
            <div class="infos">
                <div class="name"><slot name="name" /></div>
                <div class="details"><slot name="details" /></div>
            </div>
            <div class="actions">
                <slot name="actions" :missing="props.loading ? 0 : missing" />
                <WithToolTip message="modals.settings.delete">
                    <SettingsButton variant="ghost" icon="bi-trash" :disabled="confirming" :aria-label="$t('modals.settings.delete')"
                        @click="confirming = true" />
                </WithToolTip>
            </div>
        </div>

        <div class="track" :class="{ loading: props.loading }">
            <div v-if="!props.loading" class="fill" :class="{ complete, running: props.running }" :style="{ width: ratio * 100 + '%' }" />
        </div>
        <div class="coverage">
            <span v-if="props.loading">{{ $t('modals.settings.counting') }}</span>
            <template v-else>
                <span><NumText keypath="modals.settings.coverage" :values="{ count: format(props.count), total: format(props.total) }" /></span>
                <span v-if="complete" class="done"><i class="bi bi-check-circle-fill" /> {{ $t('modals.settings.complete') }}</span>
                <span v-else-if="missing"><NumText keypath="modals.settings.missing" :values="{ count: format(missing) }" /></span>
                <span class="num percent">{{ percent }}%</span>
            </template>
        </div>

        <div v-if="confirming" class="confirm">
            <span>{{ props.deleteQuestion }}</span>
            <SettingsButton :disabled="deleting" @click="confirming = false">{{ $t('modals.settings.cancel') }}</SettingsButton>
            <SettingsButton variant="danger" icon="bi-trash" :loading="deleting" @click="confirmDelete">{{ $t('modals.settings.delete') }}</SettingsButton>
        </div>
    </article>
</template>

<style scoped>
.type-card {
    padding: 14px 16px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.top {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 8px 16px;
}

.infos {
    flex: 1 1 240px;
    min-width: 0;
}

.name {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 14px;
    font-weight: var(--font-weight-semibold);
}

.details {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 6px;
    margin-top: 6px;
    font-size: 12px;
}

/* Small label holding one detail */
.details :slotted(.chip) {
    padding: 1px 7px;
    color: var(--text-color);
    background: var(--bg-secondary);
    border-radius: 5px;
    overflow-wrap: anywhere;
}

.actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
}

.track {
    height: 6px;
    margin-top: 12px;
    overflow: hidden;
    background: var(--bg-tertiary);
    border-radius: 3px;
}

.fill {
    height: 100%;
    background: var(--primary);
    border-radius: 3px;
    transition: width 0.3s ease-out;
}

.fill.complete {
    background: var(--success);
}

.fill.running,
.track.loading {
    animation: pulse 1.4s ease-in-out infinite;
}

.coverage {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 14px;
    margin-top: 6px;
    font-size: 12px;
    color: var(--text-secondary);
}

.done {
    color: var(--success);
}

.percent {
    margin-left: auto;
}

.confirm {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    margin-top: 12px;
    padding-top: 12px;
    font-size: 13px;
    border-top: 1px solid var(--island-border);
}

.confirm > span {
    flex: 1 1 240px;
}

@keyframes pulse {
    50% { opacity: 0.45; }
}

@media (prefers-reduced-motion: reduce) {
    .fill.running,
    .track.loading {
        animation: none;
    }
}
</style>
