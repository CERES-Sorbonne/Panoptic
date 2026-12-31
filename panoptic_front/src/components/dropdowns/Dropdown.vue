<script setup lang="ts">
import { computed, inject, InjectionKey, nextTick, onUnmounted, provide, ref } from 'vue';
import { Dropdown } from 'floating-vue'
import 'floating-vue/dist/style.css'
import { useProjectStore } from '@/data/stores/projectStore';
import { useModalStore } from '@/data/stores/modalStore';

const props = withDefaults(defineProps<{
    offset?: number
    noShadow?: boolean
    autoFocus?: boolean
    teleport?: boolean
    placement?: string
    skidding?: number
    // when true the popup keeps its own width instead of growing to the trigger's width
    fitContent?: boolean
}>(), {
    placement: 'bottom',
    autoFocus: true,
    offset: 0,
    skidding: 0
})
const emits = defineEmits(['show', 'hide', 'esc', 'enter'])
defineExpose({ hide, show, focus })

const project = useProjectStore()
const popperElem = ref(null)
const popupElem = ref(null)
const buttonElem = ref(null)
const globalElem = ref(null)

const boudaryElem = ref(document.getElementsByTagName('body')[0])

const visible = ref(false)

// A modal opened from this dropdown (e.g. the file explorer of a path input) sits on a higher
// modal layer than the dropdown did when it opened. While such a modal is open the dropdown is
// suspended: its popup is hidden so it cannot cover the modal, and clicks do not close it.
// It comes back unchanged when the modal closes.
const modal = useModalStore()
// An open view modal counts as a layer above every regular modal.
const VIEW_MODAL_LAYER = 1_000_000
const topModalLayer = computed(() => Math.max(-1, modal.viewModalsOpen > 0 ? VIEW_MODAL_LAYER : -1, ...Object.keys(modal.layerOpen).map(Number)))
const layerAtShow = ref(-1)
const suspended = computed(() => visible.value && topModalLayer.value > layerAtShow.value)

// Nested dropdowns may render their popup elsewhere (teleport). Each one registers its popup
// with every ancestor dropdown, so a click inside it does not count as an outside click.
type PopupGetter = () => HTMLElement | null
const nestedPopups = new Set<PopupGetter>()
const parentRegistry = inject(dropdownRegistryKey, null)
const getPopup: PopupGetter = () => popupElem.value
provide(dropdownRegistryKey, {
    hide: () => { hide() },
    add(fn: PopupGetter) { nestedPopups.add(fn); parentRegistry?.add(fn) },
    remove(fn: PopupGetter) { nestedPopups.delete(fn); parentRegistry?.remove(fn) }
})
parentRegistry?.add(getPopup)
// 1. New reactive variable for width
const popupWidth = ref('auto')

async function hide() {
    // null once unmounted: an action can replace the group its menu belongs to
    popperElem.value?.hide()
}

function show() {
    popperElem.value.show()
}

async function focus() {
    if (popupElem.value) popupElem.value.focus()
}

async function onShow() {
    // 2. Calculate width before showing
    if (buttonElem.value && !props.fitContent) {
        // floor: a fractional trigger width rounds the popup up to the next pixel, which shows
        // as the popup sticking out 1px past the cell it belongs to
        const width = Math.floor(buttonElem.value.getBoundingClientRect().width)
        popupWidth.value = `${width}px`
    }

    layerAtShow.value = topModalLayer.value
    visible.value = true
    if (props.autoFocus) {
        await nextTick()
        focus()
    }
    // await sleep(100)
    emits('show')
    document.addEventListener('click', clickHandler, true)
}

function onHide() {
    if (project.loaded && visible.value) {
        visible.value = false
        emits('hide')
    }
    document.removeEventListener('click', clickHandler, true)
}

function clickHandler(e: Event) {
    if (suspended.value) return
    const target = e.target as Node
    if (popupElem.value?.contains(target) || buttonElem.value?.contains(target)) return
    for (const getNested of nestedPopups) {
        if (getNested()?.contains(target)) return
    }
    hide()
}

function onEscape() {
    emits('esc')
}

function onEnter(hide) {
    emits('enter', hide)
}

onUnmounted(() => {
    parentRegistry?.remove(getPopup)
    document.removeEventListener('click', clickHandler, true)
})

</script>

<script lang="ts">
export const dropdownRegistryKey: InjectionKey<{
    hide(): void
    add(fn: () => HTMLElement | null): void
    remove(fn: () => HTMLElement | null): void
}> = Symbol('dropdownRegistry')
</script>

<template>
    <div class="p-0 m-0" ref="globalElem">
        <Dropdown @apply-show="onShow" @hide="onHide" ref="popperElem" :distance="props.offset" :skidding="props.skidding" no-auto-focus
            :boundary="boudaryElem" :auto-hide="false" :prevent-overflow="true" :placement="props.placement"
            :container="props.teleport ? '#popup' : globalElem" :popper-class="suspended ? 'dropdown-suspended' : ''">
            <div class="m-0 p-0" ref="buttonElem">
                <slot name="button"></slot>
            </div>
            <template #popper="{ hide }">
                <div v-if="visible" 
                    class="popup bg-white m-0 p-0 rounded" 
                    :class="props.noShadow ? '' : 'dropdown-input'"
                    :style="{ 'min-width': popupWidth, 'z-index': 999 }"
                    @keydown.escape.stop="onEscape(); hide()" 
                    @keydown.enter.stop="onEnter(hide)" 
                    tabindex="0" 
                    ref="popupElem">
                    <slot name="popup" :hide="hide" :focus="focus"></slot>
                </div>
                </template>
        </Dropdown>
    </div>
</template>

<style scoped>
.popup {
    min-width: 0px; /* This is now overridden by the inline style when visible */
    font-size: 14px;
    border: none;
    /* full-bleed content (tinted headers, hovered list rows) must stop at the rounded edge
       instead of painting over the popup's own outline */
    overflow: hidden;
    box-sizing: border-box;

    /* box-shadow: 2px 2px 4px 0px rgba(195,202,217,1);
-webkit-box-shadow: 2px 2px 4px 0px rgba(195,202,217,1);
-moz-box-shadow: 2px 2px 4px 0px rgba(195,202,217,1); */
}

.popup:focus {
    outline-width: 0;
}

.shadow2 {
    border: 2px solid var(--border-color);
    box-shadow: 0px 0px 2px 2px rgba(0, 0, 0, 0.35) !important;
    -webkit-box-shadow: 0px 0px 3px 2px rgba(0, 0, 0, 0.185) !important;
    -moz-box-shadow: 0px 0px 2px 2px rgba(0, 0, 0, 0.35) !important;
}
</style>