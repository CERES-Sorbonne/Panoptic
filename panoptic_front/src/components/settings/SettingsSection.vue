<script setup lang="ts">
const props = defineProps<{
    title: string
    hint?: string
}>()
</script>

<template>
    <section class="settings-section">
        <header>
            <div class="heading">
                <h2>{{ props.title }}</h2>
                <p v-if="props.hint">{{ props.hint }}</p>
            </div>
            <div class="actions">
                <slot name="actions" />
            </div>
        </header>
        <div class="items">
            <slot />
        </div>
    </section>
</template>

<style scoped>
.settings-section {
    max-width: 860px;
    margin: 0 auto;
    padding: 20px 24px;
}

header {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 8px 16px;
    margin-bottom: 16px;
}

.heading {
    flex: 1 1 260px;
}

h2 {
    margin: 0;
    font-size: 16px;
    font-weight: var(--font-weight-semibold);
}

p {
    margin: 2px 0 0;
    font-size: 13px;
    color: var(--text-secondary);
}

.actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
}

.items {
    display: flex;
    flex-direction: column;
    gap: 10px;
}
</style>
