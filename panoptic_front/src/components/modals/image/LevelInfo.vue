<script setup lang="ts">
// Image modal panel of a file or subimage row (opti/sql-changes.md §7 step 4).
// File: its paths and the instances using it. Subimage: the crop over its parent file, and a
// link to open that file.
import { computed, ref, watch } from 'vue'
import CenteredImage from '@/components/images/CenteredImage.vue'
import InstanceData from '@/components/data/InstanceData.vue'
import LevelScope from '@/components/data/LevelScope.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import NumText from '@/components/utils/NumText.vue'
import { apiGetRows } from '@/data/api/projectApi'
import { RowKind, rowStore } from '@/data/stores/columnStore'
import { InstanceEntry } from '@/data/stores/instanceStore'
import { useDataStore } from '@/data/stores/dataStore'

const props = defineProps<{
    kind: 'file' | 'subimage'
    image: InstanceEntry
    width: number
    height: number
}>()

const emits = defineEmits<{ open: [target: { slot: number, rowKind: RowKind }] }>()

const data = useDataStore()
const paths = ref<string[]>([])
const parentId = ref<number | null>(null)

watch(() => [props.kind, props.image.id], async () => {
    paths.value = []
    parentId.value = null
    const id = props.image.id
    const rows = await apiGetRows(props.kind, [id]).catch(() => null)
    if (!rows || props.image.id !== id || !rows.ids?.length) return
    if (props.kind === 'file') paths.value = ((rows.paths?.[0] ?? []) as (string | null)[]).filter(Boolean) as string[]
    else parentId.value = (rows.parents?.[0] ?? null) as number | null
}, { immediate: true })

// File: the instances whose cover is this file.
const instanceIds = computed(() => {
    if (props.kind !== 'file') return []
    const inst = rowStore('instance')
    const ids = inst.instanceIds()
    return inst.slotsOfFile(props.image.id).map(s => ids[s])
})

const THUMB = 90

function openInstance(id: number) {
    const slot = rowStore('instance').slotMap.get(id)
    if (slot !== undefined) emits('open', { slot, rowKind: 'instance' })
}

function openParent() {
    if (parentId.value == null) return
    const slot = rowStore('file').slotMap.get(parentId.value)
    if (slot !== undefined) emits('open', { slot, rowKind: 'file' })
}

// Subimage: the parent picture with the crop drawn over it, fitted in the panel.
const crop = computed(() => props.image.crop)
const parentUrl = computed(() => props.image.sha1 ? data.baseImgUrl + 'by_size/' + props.image.sha1 + '?size=512' : '')
const parentBox = ref({ w: 0, h: 0 })
function onParentLoad(e: Event) {
    const img = e.target as HTMLImageElement
    const maxW = Math.max(props.width - 40, 60), maxH = Math.max(props.height - 70, 60)
    const scale = Math.min(maxW / img.naturalWidth, maxH / img.naturalHeight)
    parentBox.value = { w: Math.round(img.naturalWidth * scale), h: Math.round(img.naturalHeight * scale) }
}
</script>

<template>
    <div class="level-info h-100">
        <template v-if="props.kind === 'file'">
            <div class="section-title">{{ $t('main.rows.file_paths') }} <span class="num">({{ paths.length }})</span></div>
            <div v-for="p in paths" :key="p" class="path text-truncate">{{ p }}</div>
            <div class="section-title mt-2">{{ $t('main.rows.instances_of_file') }}
                <span class="num">({{ instanceIds.length }})</span></div>
            <div v-if="!instanceIds.length" class="text-secondary">{{ $t('main.rows.no_instance_of_file') }}</div>
            <LevelScope kind="instance">
                <InstanceData :instance-ids="instanceIds" :prop-ids="[]">
                    <div class="d-flex flex-wrap gap-2">
                        <div v-for="id in instanceIds" :key="id" class="thumb" @click="openInstance(id)">
                            <CenteredImage :instance-id="id" :width="THUMB" :height="THUMB" no-click />
                            <div class="thumb-id num">{{ id }}</div>
                        </div>
                    </div>
                </InstanceData>
            </LevelScope>
        </template>
        <template v-else>
            <div class="d-flex align-items-center mb-2">
                <span class="section-title me-2">{{ $t('main.rows.parent_file') }}</span>
                <wTT message="main.rows.open_parent_file">
                    <span class="parent-link" @click="openParent">
                        <i class="bi bi-box-arrow-up-right me-1" /><NumText keypath="main.rows.file_title" :values="{ id: parentId ?? '' }" />
                    </span>
                </wTT>
            </div>
            <div class="parent" :style="{ width: parentBox.w + 'px', height: parentBox.h + 'px' }">
                <img v-if="parentUrl" :src="parentUrl" @load="onParentLoad"
                    :style="{ width: parentBox.w + 'px', height: parentBox.h + 'px' }" />
                <div v-if="crop && parentBox.w" class="crop" :style="{
                    left: crop.x0 * parentBox.w + 'px', top: crop.y0 * parentBox.h + 'px',
                    width: (crop.x1 - crop.x0) * parentBox.w + 'px', height: (crop.y1 - crop.y0) * parentBox.h + 'px' }" />
            </div>
        </template>
    </div>
</template>

<style scoped>
.level-info {
    overflow-y: auto;
    padding: 8px 12px;
    font-size: 13px;
}

.section-title {
    font-size: 11px;
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-secondary);
    margin-bottom: 4px;
}

.path {
    font-family: var(--font-mono, monospace);
    font-size: 12px;
}

.thumb {
    cursor: pointer;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    text-align: center;
}

.thumb-id {
    font-size: 11px;
    color: var(--text-secondary);
}

.parent-link {
    cursor: pointer;
    color: var(--primary);
}

.parent {
    position: relative;
}

.crop {
    position: absolute;
    border: 2px solid var(--primary, #2b7de9);
    box-shadow: 0 0 0 9999px rgba(0, 0, 0, 0.35);
}

.parent {
    overflow: hidden;
}
</style>
