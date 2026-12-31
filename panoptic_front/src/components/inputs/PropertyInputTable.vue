<script setup lang="ts">
import { isReadonly, Property, PropertyMode, PropertyType } from '@/data/models';
import { InstanceEntry } from '@/data/stores/instanceStore';
import wTT from '../tooltips/withToolTip.vue'
import PropertyIcon from '../properties/PropertyIcon.vue';
import TagBadge from '../tagtree/TagBadge.vue';
import { useDataStore } from '@/data/stores/dataStore';
import GridPropInput from '../scrollers/grid/GridPropInput.vue';
import { nextTick, ref, shallowRef } from 'vue';

const data = useDataStore()

const props = defineProps<{
    image: InstanceEntry
    properties: Property[]
    visibleProperties: { [id: number]: boolean }
}>()

const emits = defineEmits<{
    paint: [e: { instanceId: number, propertyId: number }]
    hover
    hoverEnd
    toggleFilter: [e: number]
}>()

const inputElem = shallowRef([])

function toggleProperty(property: Property) {
    if (!props.visibleProperties) return

    if (props.visibleProperties[property.id]) {
        delete props.visibleProperties[property.id]
    } else {
        props.visibleProperties[property.id] = true
    }
}

async function paint(index: number, propertyId: number) {
    setTimeout(async () => {
        await inputElem.value[propertyId].waitForDbAction()
        emits('paint', { instanceId: props.image.id, propertyId: propertyId })
    }, 100)

}
</script>

<template>
    <div class="main">
        <table class="table table-sm" style="margin-bottom: 0;table-layout: fixed;">
            <tbody class="main">
                <tr v-for="property, index in properties" class="" style="font-size: 14px;">
                    <td class="text-nowrap overflow-hidden" style="width: 100px !important;">
                        <PropertyIcon :type="property.type" />
                        <span class="text-wrap ms-1">
                            {{ data.properties[property.id].name }}
                        </span>
                    </td>
                    <td v-if="property.id > 0 && !isReadonly(property)" class="ps-1 border-left" style="width: 100%;">
                        <GridPropInput :property="data.properties[property.id]" :instance="image"
                            :width="-1" :min-height="property.type == PropertyType.color ? 24 : 20"
                            :ref="e => inputElem[property.id] = e" />
                    </td>
                    <td v-else class="border-left" colspan="2" style="">
                        <p v-if="property.type != PropertyType._folders" class="m-0 p-0">{{
                            image.properties[property.id] }}</p>
                        <span v-else>
                            <TagBadge v-if="data.folders[image.properties[property.id]]" :name="data.folders[image.properties[property.id]].name" :color="-1" />
                        </span>
                    </td>

                    <td v-if="!isReadonly(property)" class="border-left"
                        style="padding: 2px 3px; width: 44px;">
                        <div class="d-flex flex-row justify-content-center align-items-center gap-1">
                            <span class="btn-icon" @mouseup="paint(index, property.id)"
                                @mouseenter="emits('hover')" @mouseleave="emits('hoverEnd')">
                                <wTT message="modals.image.fill_property_tooltip">
                                    <i class="bi bi-paint-bucket"></i>
                                </wTT>
                            </span>
                            <span v-if="property.mode == PropertyMode.content"
                                class="btn-icon" @click="toggleProperty(property)">
                                <wTT message="modals.image.toggle_property_tooltip">
                                    <i class="bi bi-eye" :class="props.visibleProperties[property.id] ? 'text-primary' : ''" />
                                </wTT>
                            </span>
                        </div>
                    </td>
                </tr>
            </tbody>
        </table>
    </div>
</template>

<style scoped>
.main {
    padding: 0px 0px;
    margin: 0;
}

td p {
    word-break: break-all;
}

.border-left {
    border-left: 1px solid var(--border-color);
}
</style>