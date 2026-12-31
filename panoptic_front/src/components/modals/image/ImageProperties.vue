<script setup lang="ts">
import PropertyInputTable from '@/components/inputs/PropertyInputTable.vue';
import { useDataStore } from '@/data/stores/dataStore';
import { useModalStore } from '@/data/stores/modalStore';
import { deletedID, isReadonly, ModalId, PropertyMode } from '@/data/models';
import { InstanceEntry } from '@/data/stores/instanceStore';
import { computed, reactive } from 'vue';
import { useRowSource } from '@/data/composables/useRows';

const data = useDataStore()
const modals = useModalStore()

const props = defineProps<{
    instance: InstanceEntry
    visibleProperties: { [id: number]: boolean }
}>()

const emits = defineEmits<{
    paint: [e: { instanceId: number, propertyId: number }]
    hover
    hoverEnd
}>()

const closed = reactive({})
// The modal's row level: file rows have no instance property, subcontent rows only the user
// file properties (their own values).
const source = useRowSource()
const isInstance = source.kind === 'instance'

const imageProperties = computed(() => data.propertyList.filter(p => p.mode == PropertyMode.content && !isReadonly(p) && p.id != deletedID && source.applies(p)))
const instanceProperties = computed(() => data.propertyList.filter(p => p.mode == PropertyMode.instance && !isReadonly(p) && p.id != deletedID))
const metaProperties = computed(() => data.propertyList.filter(p => (p.id < 0 || isReadonly(p)) && p.id != deletedID && source.applies(p)))

function toggleClosed(index: number) {
    if (closed[index]) {
        delete closed[index]
        return
    }
    closed[index] = true
}
</script>

<template>
    <div class="h-100" style="overflow-y: auto;">
        <div class="option" @click="toggleClosed(0)">
            <span>
                <i v-if="closed[0]" class="bi bi-caret-right-fill" />
                <i v-else class="bi bi-caret-down-fill"></i>
            </span>
            {{ $t('common.properties.image') }}
        </div>
        <template v-if="!closed[0]">
            <PropertyInputTable :image="props.instance" :properties="imageProperties"
                :visible-properties="visibleProperties" @paint="e => emits('paint', e)" @hover="emits('hover')"
                @hoverEnd="emits('hoverEnd')" />
            <div @click="modals.openModal(ModalId.PROPERTY, { mode: PropertyMode.content })"
                class="btn-icon base-hover text-secondary" style="line-height: 25px;">
                <i class="bi bi-plus btn-icon" style="font-size: 25px;"></i>
                <span>{{ $t('main.nav.properties.add_property') }}</span>
            </div>
        </template>
        <template v-if="isInstance">
        <div class="option" @click="toggleClosed(1)">
            <span>
                <i v-if="closed[1]" class="bi bi-caret-right-fill" />
                <i v-else class="bi bi-caret-down-fill"></i>
            </span>
            {{ $t('common.properties.instance') }}
        </div>
        <template v-if="!closed[1]">
            <PropertyInputTable :image="props.instance" :properties="instanceProperties"
                :visible-properties="visibleProperties" @paint="e => emits('paint', e)" @hover="emits('hover')"
                @hoverEnd="emits('hoverEnd')" />
            <div @click="modals.openModal(ModalId.PROPERTY, { mode: PropertyMode.instance })"
                class="btn-icon base-hover text-secondary" style="line-height: 25px;">
                <i class="bi bi-plus btn-icon" style="font-size: 25px;"></i>
                <span>{{ $t('main.nav.properties.add_property') }}</span>
            </div>
        </template>
        </template>
        <div class="option" @click="toggleClosed(2)">
            <span>
                <i v-if="closed[2]" class="bi bi-caret-right-fill" />
                <i v-else class="bi bi-caret-down-fill"></i>
            </span>
            {{ $t('common.properties.metadata') }}
        </div>
        <PropertyInputTable v-if="!closed[2]" :image="props.instance" :properties="metaProperties"
            :visible-properties="visibleProperties" @paint="e => emits('paint', e)" @hover="emits('hover')"
            @hoverEnd="emits('hoverEnd')" />
    </div>
</template>

<style scoped>
.option {
    font-size: 14px;
    line-height: 26px;
    background-color: var(--tab-grey);
    border-bottom: 1px solid var(--border-color);
    cursor: pointer;
}
</style>
