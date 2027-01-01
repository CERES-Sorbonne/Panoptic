<script setup lang="ts">
defineProps<{ keypath?: string, values?: Record<string, any>, plural?: number }>()
</script>
<template><span>{{ Object.values(values ?? {}).join(' ') }}</span></template>
