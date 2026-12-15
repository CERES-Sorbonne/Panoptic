<script setup lang="ts">
// Renders its slot as rows of the given level: components below read that level's row and
// entry stores (useRows). Used where one place shows rows of another level (the image modal's
// file panel lists instances). Key the scope by `kind` when it can change.
import { provide } from 'vue'
import { rowKindKey } from '@/data/composables/useRows'
import { RowKind } from '@/data/stores/columnStore'

const props = defineProps<{ kind: RowKind }>()
provide(rowKindKey, () => props.kind)
</script>

<template>
    <slot />
</template>
