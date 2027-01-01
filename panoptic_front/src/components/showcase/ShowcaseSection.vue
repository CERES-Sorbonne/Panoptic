<script setup lang="ts">
const props = defineProps<{
    id: string
    eyebrow?: string
    title: string
    hint?: string
}>()
</script>

<template>
    <section :id="props.id" class="sc-section">
        <header class="sc-section-head">
            <div v-if="props.eyebrow" class="sc-eyebrow">{{ props.eyebrow }}</div>
            <h2>{{ props.title }}</h2>
            <p v-if="props.hint">{{ props.hint }}</p>
        </header>
        <slot />
    </section>
</template>
