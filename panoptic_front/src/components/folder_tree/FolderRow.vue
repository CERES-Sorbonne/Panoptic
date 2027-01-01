<script setup lang="ts">
// One row of the folder tree. The tree itself is flattened and virtualized by FolderPanel,
// so this renders a single folder at the given depth and never recurses. FolderPanel owns the
// selection and the expansion: the row only says what was clicked.
import { computed, ref } from 'vue'
import { Folder } from '@/data/models'
import { useDataStore } from '@/data/stores/dataStore'
import FolderOptionDropdown from '../dropdowns/FolderOptionDropdown.vue'

const data = useDataStore()
const props = defineProps<{
    folder: Folder
    depth: number
    selected: boolean
    /** not selected, but one of its subfolders is */
    partial: boolean
    expanded: boolean
}>()
const emit = defineEmits<{ toggle: [], expand: [], only: [] }>()

const menuOpen = ref(false)

// Read through the store: the count is derived from the rows and kept apart from the folder index.
const count = computed(() => data.folderCounts[props.folder.id] ?? 0)
const hasChildren = computed(() => (data.folders[props.folder.id]?.children?.length ?? 0) > 0)
</script>

<template>
    <div class="tree-node" :class="{ selected, partial, 'menu-open': menuOpen }" :title="folder.path || folder.name"
        role="treeitem" tabindex="0"
        :aria-expanded="hasChildren ? (expanded ? 'true' : 'false') : undefined"
        @click="emit('expand')"
        @keydown.enter.prevent="emit('expand')"
        @keydown.space.prevent="emit('expand')">
        <!-- Explicit selection control, always at the row's left edge. The rest of the row opens / closes. -->
        <button type="button" class="tree-select" :class="{ checked: selected, mixed: partial }"
            role="checkbox" :aria-checked="partial ? 'mixed' : (selected ? 'true' : 'false')"
            :aria-label="folder.name" :title="$t(selected ? 'main.nav.folders.unselect' : 'main.nav.folders.select')"
            @click.stop="emit('toggle')" @keydown.stop>
            <i class="bi" aria-hidden="true"
                :class="partial ? 'bi-dash-square-fill' : selected ? 'bi-check-square-fill' : 'bi-square'" />
        </button>
        <span v-for="i in depth" :key="i" class="tree-indent" aria-hidden="true" />
        <span v-if="hasChildren" class="tree-caret" aria-hidden="true">
            <i class="bi" :class="expanded ? 'bi-chevron-down' : 'bi-chevron-right'" />
        </span>
        <span v-else class="tree-caret-spacer" aria-hidden="true" />
        <span class="tree-label">{{ folder.name }}</span>
        <span class="tree-end">
            <span class="tree-count num">{{ count.toLocaleString() }}</span>
            <span class="folder-option" @click.stop>
                <FolderOptionDropdown :folder="folder" @only="emit('only')" @show="menuOpen = true"
                    @hide="menuOpen = false" />
            </span>
        </span>
    </div>
</template>

<style scoped>
.tree-node {
    display: flex;
    align-items: center;
    height: 26px;
    margin: 0;
    padding: 0 6px;
    border-radius: 0;
    cursor: pointer;
    white-space: nowrap;
    user-select: none;
    overflow: hidden;
}

.tree-node:hover,
.tree-node.menu-open {
    background-color: var(--hover-bg);
}

.tree-node.selected {
    background-color: var(--primary-light);
}

.tree-node.selected:hover,
.tree-node.selected.menu-open {
    background-color: color-mix(in srgb, var(--primary) 16%, white);
}



.tree-indent {
    flex-shrink: 0;
    width: 8px;
}

.tree-select {
    display: inline-flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: center;
    align-self: stretch;
    width: 20px;
    padding: 0;
    border: none;
    border-radius: 0;
    background: none;
    font-size: 14px;
    color: var(--text-tertiary);
    cursor: pointer;
}

.tree-select:hover {
    color: var(--text-secondary);
}

.tree-select.checked,
.tree-select.mixed {
    color: var(--primary);
}

.tree-select:focus-visible,
.tree-node:focus-visible {
    outline: 2px solid var(--primary);
    outline-offset: -2px;
}

.tree-caret,
.tree-caret-spacer {
    flex-shrink: 0;
    width: 14px;
}

.tree-caret {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    border-radius: var(--radius-sm);
    font-size: 10px;
    color: var(--text-tertiary);
}

.tree-label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 13px;
    color: var(--text-primary);
}

.selected .tree-label {
    font-weight: var(--font-weight-medium);
}

/* The count gives its place to the menu button on hover */
.tree-end {
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    min-width: 20px;
    margin-left: 8px;
}

.tree-count {
    display: inline-block;
    min-width: 7ch;
    font-family: var(--font-mono);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    text-align: right;
    color: var(--text-tertiary);
}

.selected .tree-count {
    color: var(--primary);
}

.folder-option {
    display: none;
}

.tree-node:hover .folder-option,
.tree-node.menu-open .folder-option {
    display: inline-flex;
    margin-left: 4px;
}
</style>
