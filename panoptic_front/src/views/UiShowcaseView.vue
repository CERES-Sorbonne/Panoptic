<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import '@/assets/showcase.css'
import ShowcaseSection from '@/components/showcase/ShowcaseSection.vue'
import ShowcaseFoundations from '@/components/showcase/ShowcaseFoundations.vue'
import ShowcaseShell from '@/components/showcase/ShowcaseShell.vue'
import ShowcaseControls from '@/components/showcase/ShowcaseControls.vue'
import ShowcaseFeedback from '@/components/showcase/ShowcaseFeedback.vue'
import ShowcaseData from '@/components/showcase/ShowcaseData.vue'
import ShowcaseDialogs from '@/components/showcase/ShowcaseDialogs.vue'

const router = useRouter()

const sections = [
    { id: 'foundations', label: 'Foundations', icon: 'bi-palette', eyebrow: '01', hint: 'Color tokens, typography, radii, elevation and the icon set behind the light island theme.' },
    { id: 'shell', label: 'Layout & panels', icon: 'bi-layout-window', eyebrow: '02', hint: 'The application shell, tool windows, trees, settings cards, tabs and dropdown menus.' },
    { id: 'controls', label: 'Controls', icon: 'bi-sliders', eyebrow: '03', hint: 'Buttons, fields, choices, toggles, sliders and tag inputs.' },
    { id: 'feedback', label: 'Feedback', icon: 'bi-activity', eyebrow: '04', hint: 'Progress bars, task lists, notifications, banners, loading steps and tooltips.' },
    { id: 'data', label: 'Data display', icon: 'bi-table', eyebrow: '05', hint: 'Stats, image table, property cells and the property type icon vocabulary.' },
    { id: 'dialogs', label: 'Modals & dialogs', icon: 'bi-window-stack', eyebrow: '06', hint: 'The reusable confirmation dialog, its extra-details variants and the modal shell style.' },
]

const page = ref<HTMLElement | null>(null)
const active = ref('foundations')

function scrollTo(id: string) {
    const el = document.getElementById(id)
    if (!el) return
    active.value = id
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function onScroll() {
    const root = page.value
    if (!root) return
    let current = sections[0].id
    for (const section of sections) {
        const el = document.getElementById(section.id)
        if (el && el.offsetTop - root.offsetTop <= root.scrollTop + 130) current = section.id
    }
    active.value = current
}

onMounted(() => {
    page.value?.addEventListener('scroll', onScroll, { passive: true })
    onScroll()
})

onBeforeUnmount(() => {
    page.value?.removeEventListener('scroll', onScroll)
})

function goHome() {
    router.push('/')
}
</script>

<template>
    <div ref="page" class="showcase-page">
        <header class="showcase-topbar">
            <div class="showcase-brand">
                <span class="showcase-brand-icon"><i class="bi bi-grid-1x2" /></span>
                <div>
                    <h1 class="showcase-brand-title">Panoptic UI showcase</h1>
                    <p class="showcase-brand-sub">Synthetic data · light island theme · standalone parts</p>
                </div>
            </div>
            <div class="showcase-top-actions">
                <span class="sc-chip sc-chip--primary"><span class="sc-dot" /> Style inventory</span>
                <button type="button" class="sc-btn sc-btn--sm" @click="scrollTo('dialogs')">
                    <i class="bi bi-window-stack" /> Confirm dialog
                </button>
                <button type="button" class="sc-btn sc-btn--sm" @click="goHome">
                    <i class="bi bi-arrow-left" /> Home
                </button>
            </div>
        </header>

        <div class="showcase-layout">
            <nav class="showcase-nav" aria-label="Showcase sections">
                <div class="showcase-nav-label">Sections</div>
                <button v-for="section in sections" :key="section.id" type="button" class="showcase-nav-item"
                    :class="{ active: active === section.id }" @click="scrollTo(section.id)">
                    <i class="bi" :class="section.icon" />
                    <span>{{ section.label }}</span>
                </button>
                <div class="sc-divider" />
                <button type="button" class="showcase-nav-item" @click="goHome">
                    <i class="bi bi-arrow-left" />
                    <span>Back to home</span>
                </button>
            </nav>

            <main class="showcase-main">
                <ShowcaseSection id="foundations" :eyebrow="sections[0].eyebrow" :title="sections[0].label"
                    :hint="sections[0].hint">
                    <ShowcaseFoundations />
                </ShowcaseSection>

                <ShowcaseSection id="shell" :eyebrow="sections[1].eyebrow" :title="sections[1].label"
                    :hint="sections[1].hint">
                    <ShowcaseShell />
                </ShowcaseSection>

                <ShowcaseSection id="controls" :eyebrow="sections[2].eyebrow" :title="sections[2].label"
                    :hint="sections[2].hint">
                    <ShowcaseControls />
                </ShowcaseSection>

                <ShowcaseSection id="feedback" :eyebrow="sections[3].eyebrow" :title="sections[3].label"
                    :hint="sections[3].hint">
                    <ShowcaseFeedback />
                </ShowcaseSection>

                <ShowcaseSection id="data" :eyebrow="sections[4].eyebrow" :title="sections[4].label"
                    :hint="sections[4].hint">
                    <ShowcaseData />
                </ShowcaseSection>

                <ShowcaseSection id="dialogs" :eyebrow="sections[5].eyebrow" :title="sections[5].label"
                    :hint="sections[5].hint">
                    <ShowcaseDialogs />
                </ShowcaseSection>
            </main>
        </div>
    </div>
</template>
