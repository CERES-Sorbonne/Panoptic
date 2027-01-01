<!-- Controls for the cluster map view. Sits in one row above the grid; mutates the shared
     (per-view, persisted) DendroOptions object directly, like ChartToolbar does. -->
<script setup lang="ts">
import { computed } from 'vue'
import { DendroOptions, SelectOption, VectorType } from '@/data/models'
import wTT from '@/components/tooltips/withToolTip.vue'
import NumText from '@/components/utils/NumText.vue'
import SelectDropdown from '@/components/dropdowns/SelectDropdown.vue'
import Dropdown from '@/components/dropdowns/Dropdown.vue'
import RangeInput from '@/components/inputs/RangeInput.vue'
import { SIMILAR_COUNT } from './dendroFlat'

const props = defineProps<{
    options: DendroOptions
    vectorTypes: VectorType[]
    total: number
    /** Images of the collection without a vector of the chosen type. */
    missing: number
    selected: number
    /** A tree is being computed. */
    busy: boolean
    /** The current map is flattened into all its images. */
    flat: boolean
    /** Example counts of the concept arrangement (A left, B right); null: tree layout. */
    concept: { a: number; b: number } | null
    /** Examples B waiting for examples A. */
    pendingB: number
    conceptError: boolean
    /** A similarity plugin function is there. */
    canSimilar?: boolean
    similarError?: boolean
}>()

const emits = defineEmits<{
    (e: 'recompute'): void
    (e: 'clear-selection'): void
    (e: 'flatten'): void
    (e: 'top'): void
    (e: 'similar'): void
    (e: 'concept', side: 'pos' | 'neg'): void
    (e: 'clear-concept'): void
    (e: 'grow'): void
}>()

const aCount = computed(() => props.concept?.a ?? 0)
const bCount = computed(() => props.concept ? props.concept.b : props.pendingB)

// Same label as VectorTypeDropdown.
function vectorName(v: VectorType) {
    return '' + v.id + ' ' + v.source + '.' + Object.keys(v.params).filter(k => v.params[k]).map(k => k + '_' + v.params[k]).join('_')
}

const vectorOptions = computed<SelectOption[]>(() => props.vectorTypes.map(v => ({ value: v.id, label: vectorName(v) })))

// null means the first vector type.
const vectorTypeId = computed(() => props.options.vectorTypeId ?? props.vectorTypes[0]?.id ?? null)

function setVectorType(value: string | number) {
    props.options.vectorTypeId = Number(value)
}

const fills: { value: DendroOptions['fill']; label: string }[] = [
    { value: 'screen', label: 'main.dendro.fill_screen' },
    { value: 'images', label: 'main.dendro.fill_images' },
    { value: 'groups', label: 'main.dendro.fill_groups' },
]

const splits: { value: DendroOptions['split']; label: string }[] = [
    { value: 'largest', label: 'main.dendro.split_largest' },
    { value: 'spread', label: 'main.dendro.split_spread' },
]
</script>

<template>
    <div class="dendro-toolbar">
        <wTT message="main.dendro.vector_type" :click="false">
            <div class="vector-select">
                <SelectDropdown :options="vectorOptions" :model-value="vectorTypeId" :size="11"
                    :placeholder="$t('main.dendro.no_vector_type')" @update:model-value="setVectorType" />
            </div>
        </wTT>

        <Dropdown placement="bottom-start">
            <template #button>
                <wTT message="main.dendro.settings" :click="false">
                    <button class="tool-btn"><i class="bi bi-gear"></i></button>
                </wTT>
            </template>
            <template #popup>
                <div class="settings">
                    <wTT message="main.dendro.fill_tooltip" :click="false">
                        <div class="segmented">
                            <button v-for="f in fills" :key="f.value" class="seg-btn text"
                                :class="{ active: props.options.fill === f.value }"
                                @click="props.options.fill = f.value">{{ $t(f.label) }}</button>
                        </div>
                    </wTT>

                    <div v-if="props.options.fill !== 'screen'" class="row-setting">
                        <span class="label">{{ $t(props.options.fill === 'images' ? 'main.dendro.images_per_map' : 'main.dendro.groups_per_map') }}</span>
                        <RangeInput :min="2" :max="600" :step="1" v-model="props.options.groups" />
                        <span class="num value">{{ props.options.groups }}</span>
                    </div>

                    <wTT message="main.dendro.split_tooltip" :click="false">
                        <div class="segmented">
                            <button v-for="s in splits" :key="s.value" class="seg-btn text"
                                :class="{ active: props.options.split === s.value }"
                                @click="props.options.split = s.value">{{ $t(s.label) }}</button>
                        </div>
                    </wTT>

                    <label class="row-setting check">
                        <input type="checkbox" v-model="props.options.showCount" />
                        <span>{{ $t('main.dendro.show_count') }}</span>
                    </label>

                    <wTT message="main.dendro.boxes_tooltip" :click="false">
                        <div class="row-setting">
                            <span class="label">{{ $t('main.dendro.boxes') }}</span>
                            <RangeInput :min="0" :max="60" :step="1" :model-value="props.options.boxes ?? 0" @update:model-value="v => props.options.boxes = v" />
                            <span class="num value">{{ props.options.boxes ?? 0 }}</span>
                        </div>
                    </wTT>
                    <div class="row-setting">
                        <span class="label">{{ $t('main.dendro.gap') }}</span>
                        <RangeInput :min="0" :max="30" :step="1" v-model="props.options.gap" />
                        <span class="num value">{{ props.options.gap }}</span>
                    </div>
                    <div class="row-setting">
                        <span class="label">{{ $t('main.dendro.minimap') }}</span>
                        <RangeInput :min="0" :max="400" :step="10" v-model="props.options.minimap" />
                        <span class="num value">{{ props.options.minimap }}</span>
                    </div>

                    <button class="text-btn" :disabled="props.busy" @click="emits('recompute')">
                        <i class="bi bi-arrow-clockwise"></i> {{ $t('main.dendro.recompute') }}
                    </button>
                </div>
            </template>
        </Dropdown>

        <wTT :message="props.options.cover ? 'main.dendro.cover_on' : 'main.dendro.cover_off'" :click="false">
            <button class="tool-btn" :class="{ active: props.options.cover }" @click="props.options.cover = !props.options.cover">
                <i class="bi" :class="props.options.cover ? 'bi-arrows-fullscreen' : 'bi-fullscreen-exit'"></i>
            </button>
        </wTT>
        <wTT message="main.dendro.flatten" :click="false">
            <button class="tool-btn" :class="{ active: props.flat }" @click="emits('flatten')">
                <i class="bi bi-grid-3x3"></i>
            </button>
        </wTT>
        <wTT v-if="props.canSimilar" :message="props.similarError ? 'main.dendro.similar_error' : 'main.dendro.similar'" :click="false">
            <button class="tool-btn" :class="{ 'text-danger': props.similarError }" @click="emits('similar')">
                <i class="bi bi-bullseye"></i>
            </button>
        </wTT>
        <wTT v-if="props.canSimilar" message="main.dendro.similar_count" :click="false">
            <div class="similar-count">
                <RangeInput :min="10" :max="20000" :step="10" :model-value="props.options.similarCount ?? SIMILAR_COUNT"
                    @update:model-value="v => props.options.similarCount = v" />
                <span class="num">{{ props.options.similarCount ?? SIMILAR_COUNT }}</span>
            </div>
        </wTT>
        <wTT message="main.dendro.top" :click="false">
            <button class="tool-btn" @click="emits('top')">
                <i class="bi bi-house"></i>
            </button>
        </wTT>

        <div class="concept" :class="{ on: props.concept }">
            <wTT message="main.dendro.concept_a" :click="false">
                <button class="seg-btn text side-a" :class="{ active: aCount > 0 }" :disabled="props.selected === 0 || props.busy"
                    @click="emits('concept', 'pos')">
                    A<span v-if="aCount > 0" class="num"> {{ aCount.toLocaleString() }}</span>
                </button>
            </wTT>
            <i class="bi bi-arrow-left-right arrow"></i>
            <wTT message="main.dendro.concept_b" :click="false">
                <button class="seg-btn text side-b" :class="{ active: bCount > 0 }" :disabled="props.selected === 0 || props.busy"
                    @click="emits('concept', 'neg')">
                    B<span v-if="bCount > 0" class="num"> {{ bCount.toLocaleString() }}</span>
                </button>
            </wTT>
            <wTT message="main.dendro.grow" :click="false">
                <button class="seg-btn" :disabled="(!props.concept && props.selected === 0) || props.busy || props.flat"
                    @click="emits('grow')">
                    <i class="bi bi-plus-square-dotted"></i>
                </button>
            </wTT>
            <wTT v-if="props.concept || props.pendingB" message="main.dendro.concept_clear" :click="false">
                <button class="seg-btn" @click="emits('clear-concept')"><i class="bi bi-x"></i></button>
            </wTT>
        </div>
        <wTT v-if="props.conceptError" message="main.dendro.concept_error" :click="false">
            <i class="bi bi-exclamation-triangle concept-error"></i>
        </wTT>

        <i v-if="props.busy" class="bi bi-hourglass-split busy"></i>

        <div class="flex-grow-1"></div>

        <span v-if="props.missing > 0" class="count missing">
            <i class="bi bi-exclamation-triangle"></i>
            <NumText keypath="main.dendro.missing" :values="{ count: props.missing.toLocaleString() }" />
        </span>
        <span class="count"><NumText keypath="main.dendro.images" :values="{ count: props.total.toLocaleString() }" /></span>

        <wTT v-if="props.selected > 0" message="main.dendro.clear_selection" :click="false">
            <button class="sel-chip" @click="emits('clear-selection')">
                <NumText keypath="main.dendro.selected" :values="{ count: props.selected.toLocaleString() }" />
                <i class="bi bi-x"></i>
            </button>
        </wTT>
    </div>
</template>

<style scoped>
.dendro-toolbar {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 2px 4px 4px 0;
    height: 28px;
}

.vector-select {
    min-width: 140px;
    max-width: 260px;
}

.segmented {
    display: inline-flex;
    border: 1px solid var(--border-color);
    border-radius: 4px;
    overflow: hidden;
}

.seg-btn,
.tool-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 22px;
    border: none;
    background: none;
    color: var(--grey-text);
    font-size: 12px;
    line-height: 1;
    cursor: pointer;
}

.seg-btn.text {
    width: auto;
    padding: 0 8px;
    font-size: 11px;
    white-space: nowrap;
}

.tool-btn {
    border: 1px solid var(--border-color);
    border-radius: 4px;
}

.seg-btn:hover,
.tool-btn:hover {
    background: var(--border-alpha-40);
}

.seg-btn.active,
.tool-btn.active {
    background: var(--primary-light);
    color: var(--primary);
}

.settings {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 8px;
    min-width: 240px;
    font-size: 12px;
}

.row-setting {
    display: flex;
    align-items: center;
    gap: 6px;
}

.row-setting .label {
    flex-shrink: 0;
    width: 100px;
}

.row-setting .value {
    width: 32px;
    text-align: right;
}

.row-setting.check {
    cursor: pointer;
    margin: 0;
}

.text-btn {
    border: 1px solid var(--border-color);
    border-radius: 4px;
    background: none;
    padding: 2px 8px;
    font-size: 12px;
    cursor: pointer;
}

.text-btn:hover {
    background: var(--border-alpha-40);
}

.text-btn:disabled {
    opacity: 0.4;
    cursor: default;
}

.concept {
    display: inline-flex;
    align-items: center;
    border: 1px solid var(--border-color);
    border-radius: 4px;
    overflow: hidden;
}

.concept .arrow {
    font-size: 10px;
    color: var(--grey-text);
    padding: 0 1px;
}

.seg-btn:disabled {
    opacity: 0.4;
    cursor: default;
}

.side-a.active {
    background: rgba(255, 140, 40, .18);
    color: #c45f00;
}

.side-b.active {
    background: rgba(60, 130, 230, .18);
    color: #1f63c4;
}

.concept-error {
    font-size: 12px;
    color: var(--danger, #d33);
}

.busy {
    font-size: 12px;
    color: var(--grey-text);
}

.count {
    font-size: 11px;
    color: var(--grey-text);
}

.missing {
    display: inline-flex;
    align-items: center;
    gap: 4px;
}

.sel-chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    padding: 0 4px 0 8px;
    border: 1px solid var(--primary);
    border-radius: 11px;
    background: var(--primary-light);
    color: var(--primary);
    font-size: 11px;
    cursor: pointer;
}

.sel-chip:hover {
    background: var(--primary);
    color: #fff;
}
.similar-count { display: flex; align-items: center; gap: 4px; width: 130px; font-size: 11px; }
.similar-count .num { min-width: 30px; }
</style>
