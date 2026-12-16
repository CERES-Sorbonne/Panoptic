<script setup lang="ts">

import { computed } from 'vue';
import PropertyDropdown from '../dropdowns/PropertyDropdown.vue';
import { GroupManager, GroupOption, GroupSortType } from '@/core/GroupManager';
import { SortDirection } from '@/core/SortManager';
import wTT from '../tooltips/withToolTip.vue';
import { PropertyType } from '@/data/models';
import GroupOptionDropdown from '../dropdowns/GroupOptionDropdown.vue';
import Dropdown from '../dropdowns/Dropdown.vue';
import { VIEW_MODES } from '@/components/scrollers/types';
import type { CardView } from '@/core/group/types';
import { useDataStore } from '@/data/stores/dataStore';

const data = useDataStore()

const props = defineProps({
    isLoading: Boolean,
    manager: GroupManager
})

function add(id: number) {
    props.manager.setGroupOption(id)
}

function del(id: number) {
    props.manager.delGroupOption(id)
}

function setDirection(propertyId: number, value: SortDirection) {
    props.manager.setGroupOption(propertyId, {direction: value})
}

function setSortType(propertyId: number, value: GroupSortType) {
    props.manager.setGroupOption(propertyId, {type: value})
}

// Only the last level can be drawn as cards: its groups become packed images in the grid of
// the level above, as a cover or a mosaic. null = headers again. The CollectionManager rebuilds
// the tree when the header levels change.
function setCardView(propertyId: number, view: CardView | null) {
    if (view) props.manager.setGroupOption(propertyId, { cardView: view })
    props.manager.setCards(propertyId, view !== null)
}

function cardIcon(option: GroupOption) {
    if (!option.cards) return 'bi-stack'
    return VIEW_MODES.find(m => m.mode === (option.cardView ?? 'single'))?.icon ?? 'bi-stack'
}

function updateGroupOption(propertyId: number, option: GroupOption) {
    props.manager.setGroupOption(propertyId, option)
}

const selectedProperties = computed(() => props.manager.state.groupBy.map(id => data.properties[id]))
const groups = computed(() => {
    const res: {option: GroupOption, property}[] = []
    props.manager.state.groupBy.forEach(pId => {
        res.push({
            option: props.manager.state.options[pId],
            property: data.properties[pId]
        })
    })
    return res
})

</script>

<template>
    <div class="d-flex flex-row group-form align-items-center ">
        <div class="form-label-tight"><i class="bi bi-collection me-1" />{{ $t('main.menu.groupby') }}:</div>
        <div class="chip-active bg d-flex flex-row m-0 p-0  align-items-center" v-if="selectedProperties.length">
            <template v-for="group, index in groups">
                <i v-if="index > 0" class="bi bi-chevron-right smaller"></i>
                <!-- The "image unique" level is pinned: not removable here (the mode menu takes it away). -->
                <div v-if="props.manager.isLockedLevel(group.property.id)" class="locked-level">
                    {{ group.property.name }}
                </div>
                <div v-else class="bbw" @click="del(group.property.id)" id="remove-group-button">
                    {{ group.property.name }}
                </div>
                <wTT v-if="group.option.type == GroupSortType.Size" message="main.menu.sort.group_order_nb_tooltip">
                    <i v-if="group.option.direction == SortDirection.Ascending" class="bi bi-sort-up-alt bbw" @click="setSortType(group.property.id, GroupSortType.Property)"></i>
                    <i v-else class="bi bi-sort-down bbw" @click="setSortType(group.property.id, GroupSortType.Property)"></i>
                </wTT>
                <wTT v-else message="main.menu.sort.group_order_az_tooltip">
                    <template v-if="group.property.type == PropertyType.number">
                        <i v-if="group.option.direction == SortDirection.Ascending" class="bi bi-sort-numeric-up bbw" @click="setSortType(group.property.id, GroupSortType.Size)"></i>
                        <i v-else class="bi bi-sort-numeric-down-alt bbw" @click="setSortType(group.property.id, GroupSortType.Size)"></i>
                    </template>
                    <template v-else>
                        <i v-if="group.option.direction == SortDirection.Ascending" class="bi bi-sort-alpha-up bbw" @click="setSortType(group.property.id, GroupSortType.Size)"></i>
                        <i v-else class="bi bi-sort-alpha-down-alt bbw" @click="setSortType(group.property.id, GroupSortType.Size)"></i>
                    </template>
                </wTT>
                <wTT v-if="group.option.direction == SortDirection.Ascending" message="main.menu.sort.order_asc">
                    <i class="bi bi-arrow-up bbw" @click="setDirection(group.property.id, SortDirection.Descending)"></i>
                </wTT>
                <wTT v-else message="main.menu.sort.order_desc">
                    <i class="bi bi-arrow-down bbw" @click="setDirection(group.property.id, SortDirection.Ascending)"></i>
                </wTT>
                <div v-if="group.property.type == PropertyType.date" class="bbw"><GroupOptionDropdown :option="group.option" @change="e => updateGroupOption(group.property.id, e)"/></div>
                <!-- Only the last level can be cards: headers, or one packed image per group. -->
                <Dropdown v-if="index == groups.length - 1" placement="bottom-start">
                    <template #button>
                        <wTT message="main.menu.sort.group_cards_tooltip">
                            <i class="bi bbw" :class="[cardIcon(group.option), { 'selected-mode': group.option.cards }]"></i>
                        </wTT>
                    </template>
                    <template #popup="{ hide }">
                        <div class="mode-menu">
                            <div v-if="!props.manager.isLockedLevel(group.property.id)" class="mode-option" :class="{ selected: !group.option.cards }"
                                @click="setCardView(group.property.id, null); hide()">
                                <i class="bi bi-list-nested"></i><span>{{ $t('main.menu.sort.group_headers_mode') }}</span>
                            </div>
                            <div v-for="m in VIEW_MODES" :key="m.mode" class="mode-option"
                                :class="{ selected: group.option.cards && (group.option.cardView ?? 'single') === m.mode }"
                                @click="setCardView(group.property.id, m.mode); hide()">
                                <i class="bi" :class="m.icon"></i><span>{{ $t('main.group.' + m.label) }}</span>
                            </div>
                        </div>
                    </template>
                </Dropdown>
            </template>
            <i v-if="props.isLoading" class="spinner-grow spinner-grow-sm loading ms-1"></i>
        </div>
        <PropertyDropdown class="tight-plus" id="add-group-button" :group-ids="props.manager.state.groupBy" @select="prop => add(prop)"/>

    </div>
</template>

<style scoped>
.locked-level {
    padding: 1px 3px;
    cursor: default;
}

/* Same horizontal footprint as the filter's + (no side padding around it) */
.tight-plus :deep(.p-1) {
    padding-left: 0 !important;
    padding-right: 0 !important;
}

.form-label-tight {
    margin-right: 1px;
}

.loading {
    background-color: rgb(171, 171, 171);
    margin-top: 7px;
    margin-right: 5px;
    margin-left: -3px;
}

.group-form {
    color: rgb(33, 37, 41);
}

.bg {
    border-radius: 2px;
    overflow: hidden;
    height: 26px;
}

.bbw {
    padding: 2px 4px;
    cursor: pointer;
}

.bbw:hover {
    background-color: rgb(240, 240, 240);
}

.selected-mode {
    color: var(--primary);
}

.mode-menu {
    padding: 3px;
}

.mode-option {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px 4px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    white-space: nowrap;
    color: var(--text-secondary);
}

.mode-option:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.mode-option.selected {
    color: var(--primary);
}
</style>