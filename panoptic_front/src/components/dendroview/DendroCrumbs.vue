<script setup lang="ts">
import { computed } from 'vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import { CrumbInfo, DendroNav } from './dendroNav'

const props = defineProps<{
    nav: DendroNav
    version: number
    thumbUrl: (leaf: number, px: number) => string
}>()

const emit = defineEmits<{ (e: 'changed'): void }>()

// one crumb per level, from the top down to the current map (version forces the refresh)
const crumbs = computed<CrumbInfo[]>(() => (props.version, props.nav.crumbs()))

// the row stops pointerdown: the grid below would capture the pointer and swallow the click
function open(c: CrumbInfo) {
    if (c.here) return
    if (props.nav.goTo(c.level)) emit('changed')
}
</script>

<template>
    <div class="crumbs-row" @pointerdown.stop>
        <wTT v-for="c in crumbs" :key="c.level" message="main.dendro.crumb" :click="false">
            <div class="crumb" :class="{ here: c.here, many: c.roots > 1 }" @click="open(c)">
                <div class="thumb">
                    <img :src="thumbUrl(c.leaf, 64)" />
                    <span v-if="c.roots > 1" class="num roots">{{ c.roots.toLocaleString() }}</span>
                </div>
                <span class="num size">{{ c.size.toLocaleString() }}</span>
            </div>
        </wTT>
    </div>
</template>

<style scoped>
/* sized for the 40px header: 32px thumbnails, the size label beside each */
.crumbs-row { display: flex; gap: 8px; align-items: center; height: 40px; }
.crumb {
    display: flex; align-items: center; gap: 4px; cursor: pointer; opacity: .8;
}
.crumb:hover { opacity: 1; }
.crumb .thumb {
    width: 32px; height: 32px; position: relative; flex: none;
    background: var(--bg-tertiary); outline: 1px solid var(--border-color);
}
.crumb:hover .thumb { outline-color: var(--text-primary); }
.crumb.here { opacity: 1; cursor: default; }
.crumb.here .thumb { outline: 2px solid var(--primary); }
.crumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.crumb .size { font-size: 10px; color: var(--text-primary); white-space: nowrap; }
/* a level opened from several selected groups: stacked cards, the group count on top */
.crumb.many .thumb { box-shadow: 2px -2px 0 -1px var(--border-dark), 4px -4px 0 -2px var(--border-color); }
.crumb .roots {
    position: absolute; right: 1px; top: 1px; padding: 0 2px; font-size: 9px; line-height: 12px;
    background: var(--primary); color: #fff; border-radius: 2px;
}
</style>
