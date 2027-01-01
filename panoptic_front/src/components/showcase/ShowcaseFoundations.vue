<script setup lang="ts">
const colors = [
    { name: 'Primary', token: '--primary', value: '#1678c2' },
    { name: 'Primary light', token: '--primary-light', value: '#e8f4fd' },
    { name: 'Primary dark', token: '--primary-dark', value: '#0d4a8f' },
    { name: 'Success', token: '--success', value: '#2b8c3f' },
    { name: 'Warning', token: '--warning', value: '#d4b000' },
    { name: 'Error', token: '--error', value: '#c7222d' },
    { name: 'Orange', token: '--accent-orange', value: '#e67e22' },
    { name: 'Purple', token: '--accent-purple', value: '#8e44ad' },
    { name: 'Canvas', token: '--island-canvas', value: '#ebecf0' },
    { name: 'Surface', token: '--island-surface', value: '#ffffff' },
    { name: 'Border', token: '--island-border', value: '#dcdee2' },
    { name: 'Subtle fill', token: '--bg-secondary', value: '#f5f5f5' },
]

const radii = [
    { label: 'sm', value: '4px' },
    { label: 'md', value: '8px' },
    { label: 'island', value: '10px' },
    { label: 'lg', value: '12px' },
]

const icons = [
    'bi-folder2-open', 'bi-sliders', 'bi-grid-3x3-gap', 'bi-table', 'bi-graph-up',
    'bi-geo-alt', 'bi-images', 'bi-tags-fill', 'bi-paint-bucket', 'bi-calendar3',
    'bi-database-fill-gear', 'bi-gear', 'bi-bell', 'bi-cpu', 'bi-trash3', 'bi-check-circle-fill',
]
</script>

<template>
    <div class="sc-stack">
        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Color tokens</h3>
                <p class="sc-card-hint">Semantic values from <span class="sc-code">theme.css</span>. Surfaces are flat white islands over a cool grey canvas.</p>
            </div>
            <div class="swatches">
                <div v-for="c in colors" :key="c.token" class="swatch">
                    <div class="swatch-color" :class="{ bordered: ['#ffffff', '#f5f5f5', '#ebecf0'].includes(c.value) }"
                        :style="{ background: c.value }" />
                    <div class="swatch-name">{{ c.name }}</div>
                    <div class="swatch-token sc-code">{{ c.token }}</div>
                    <div class="swatch-hex sc-num">{{ c.value }}</div>
                </div>
            </div>
        </div>

        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Typography</h3>
                    <p class="sc-card-hint">Inter for the interface, JetBrains Mono for every number and path.</p>
                </div>
                <div class="type-samples">
                    <div class="type-row">
                        <span class="sc-label">Heading</span>
                        <span class="type-h1">Explore image collections</span>
                    </div>
                    <div class="type-row">
                        <span class="sc-label">Subheading</span>
                        <span class="type-h2">Botanical Archive · 12,480 images</span>
                    </div>
                    <div class="type-row">
                        <span class="sc-label">Body</span>
                        <span class="type-body">Images are grouped by visual similarity and by the tags you assign.</span>
                    </div>
                    <div class="type-row">
                        <span class="sc-label">Secondary</span>
                        <span class="type-small">Last synced 2 minutes ago · 4 workers · 2 missing files</span>
                    </div>
                    <div class="type-row">
                        <span class="sc-label">Numbers</span>
                        <span class="type-num sc-num">12,480 / 20,000 · 62% · 3,204 instances</span>
                    </div>
                    <div class="type-row">
                        <span class="sc-label">Section label</span>
                        <span class="type-caps">Thumbnail storage</span>
                    </div>
                </div>
            </div>

            <div class="sc-stack">
                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Radius & elevation</h3>
                        <p class="sc-card-hint">Containers use the 10px island radius; controls stay compact at 4–6px.</p>
                    </div>
                    <div class="radii">
                        <div v-for="r in radii" :key="r.label" class="radius-item">
                            <div class="radius-box" :style="{ borderRadius: r.value }" />
                            <span class="sc-code">{{ r.label }}</span>
                            <span class="sc-muted sc-num">{{ r.value }}</span>
                        </div>
                    </div>
                    <div class="elevations">
                        <div class="elevation elevation-sm">shadow-sm</div>
                        <div class="elevation elevation-md">shadow-md</div>
                        <div class="elevation elevation-island">island</div>
                    </div>
                </div>

                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Iconography</h3>
                        <p class="sc-card-hint">Bootstrap Icons, 1px outline style, paired with short labels or tooltips.</p>
                    </div>
                    <div class="icons">
                        <span v-for="icon in icons" :key="icon" class="icon-cell" :title="icon">
                            <i class="bi" :class="icon" />
                        </span>
                    </div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.swatches {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(128px, 1fr));
    gap: 10px;
}

.swatch {
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-width: 0;
}

.swatch-color {
    height: 42px;
    border-radius: 7px;
    margin-bottom: 3px;
    box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.05);
}

.swatch-color.bordered {
    box-shadow: inset 0 0 0 1px var(--island-border);
}

.swatch-name {
    font-size: 12px;
    font-weight: var(--font-weight-medium);
}

.swatch-token {
    align-self: flex-start;
    font-size: 10.5px;
}

.swatch-hex {
    font-size: 10.5px;
    color: var(--text-tertiary);
}

.type-samples {
    display: flex;
    flex-direction: column;
    gap: 9px;
}

.type-row {
    display: grid;
    grid-template-columns: 90px minmax(0, 1fr);
    gap: 10px;
    align-items: baseline;
}

.type-h1 {
    font-size: 20px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: -0.015em;
}

.type-h2 {
    font-size: 15px;
    font-weight: var(--font-weight-medium);
}

.type-body {
    font-size: 13px;
    line-height: 1.45;
}

.type-small {
    font-size: 11.5px;
    color: var(--text-secondary);
}

.type-num {
    font-size: 13px;
}

.type-caps {
    font-size: 11.5px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.03em;
    text-transform: uppercase;
    color: var(--text-secondary);
}

.radii {
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    align-items: flex-end;
}

.radius-item {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 3px;
    font-size: 11px;
}

.radius-box {
    width: 54px;
    height: 40px;
    margin-bottom: 2px;
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
}

.elevations {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    margin-top: 14px;
}

.elevation {
    flex: 1 1 90px;
    padding: 10px;
    border-radius: 8px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    font-size: 11px;
    text-align: center;
    color: var(--text-secondary);
}

.elevation-sm {
    box-shadow: var(--shadow-sm);
}

.elevation-md {
    box-shadow: var(--shadow-md);
}

.elevation-island {
    box-shadow: var(--island-shadow);
}

.icons {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(34px, 1fr));
    gap: 6px;
}

.icon-cell {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 32px;
    border-radius: 6px;
    background: var(--bg-secondary);
    color: var(--text-secondary);
    font-size: 15px;
}

.icon-cell:hover {
    background: var(--primary-light);
    color: var(--primary);
}
</style>
