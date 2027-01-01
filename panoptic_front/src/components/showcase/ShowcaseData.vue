<script setup lang="ts">
import { Colors, PropertyType } from '@/data/models'
import { tagChipStyle } from '@/components/tagtree/tagColors'
import PropertyIcon from '@/components/properties/PropertyIcon.vue'

const stats = [
    { label: 'Images', value: '12,480', hint: '+240 this week', icon: 'bi-images' },
    { label: 'Instances', value: '3,204', hint: '1.3 per image', icon: 'bi-collection' },
    { label: 'Properties', value: '8', hint: '5 image · 3 instance', icon: 'bi-sliders' },
    { label: 'Tags', value: '142', hint: '12 colors used', icon: 'bi-tags-fill' },
]

const rows = [
    {
        id: 1, name: 'herbarium_0421.jpg', folder: 'Angiosperms', date: '2026-05-14',
        tags: [{ label: 'Quercus ilex', color: 8 }, { label: 'Pressed', color: 5 }],
        score: 0.94, flag: '#69db7c', reviewed: true, selected: true,
    },
    {
        id: 2, name: 'herbarium_0422.jpg', folder: 'Angiosperms', date: '2026-05-14',
        tags: [{ label: 'Quercus ilex', color: 8 }],
        score: 0.91, flag: '#69db7c', reviewed: true, selected: false,
    },
    {
        id: 3, name: 'herbarium_0423.jpg', folder: 'Ferns', date: '2026-05-15',
        tags: [{ label: 'Dry meadow', color: 11 }],
        score: 0.87, flag: '#ffd43b', reviewed: false, selected: false,
    },
    {
        id: 4, name: 'herbarium_0424.jpg', folder: 'Lichens', date: '2026-05-15',
        tags: [{ label: 'Pressed', color: 5 }, { label: '2026', color: 11 }],
        score: 0.79, flag: '#ffa94d', reviewed: false, selected: false,
    },
    {
        id: 5, name: 'herbarium_0425.jpg', folder: 'Ferns', date: '2026-05-16',
        tags: [],
        score: 0.52, flag: '#ff8787', reviewed: false, selected: false,
    },
]

const propertyTypes = [
    { type: PropertyType.string, label: 'Text' },
    { type: PropertyType.number, label: 'Number' },
    { type: PropertyType.date, label: 'Date' },
    { type: PropertyType.url, label: 'URL' },
    { type: PropertyType.tag, label: 'Tag' },
    { type: PropertyType.multi_tags, label: 'Multi-tags' },
    { type: PropertyType.color, label: 'Color' },
    { type: PropertyType.checkbox, label: 'Checkbox' },
    { type: PropertyType.path, label: 'Path' },
    { type: PropertyType._folders, label: 'Folder' },
]

function chipStyle(colorIndex: number) {
    return tagChipStyle(Colors[colorIndex]?.color ?? '#808080')
}
</script>

<template>
    <div class="sc-stack">
        <div class="stat-grid">
            <div v-for="s in stats" :key="s.label" class="sc-card stat-card">
                <div class="stat-top">
                    <span class="stat-icon"><i class="bi" :class="s.icon" /></span>
                    <span class="sc-label">{{ s.label }}</span>
                </div>
                <div class="stat-value sc-num">{{ s.value }}</div>
                <div class="stat-hint">{{ s.hint }}</div>
            </div>
        </div>

        <div class="sc-card table-card">
            <div class="sc-card-head sc-row-between">
                <div>
                    <h3 class="sc-card-title">Image table</h3>
                    <p class="sc-card-hint">Row hover, selection, tag chips, tabular numbers and quiet secondary metadata.</p>
                </div>
                <div class="sc-row">
                    <span class="sc-chip"><i class="bi bi-check-lg" /> Reviewed</span>
                    <span class="sc-chip"><i class="bi bi-hourglass" /> Needs review</span>
                    <span class="sc-chip sc-chip--danger"><i class="bi bi-exclamation-triangle" /> <span class="sc-num">5</span> failed cells</span>
                </div>
            </div>
            <div class="table-wrap">
                <table class="demo-table">
                    <thead>
                        <tr>
                            <th class="col-check"><span class="fake-checkbox checked"><i class="bi bi-check" /></span></th>
                            <th>Image</th>
                            <th>Species</th>
                            <th>Date</th>
                            <th class="col-num">Score</th>
                            <th class="col-flag">Flag</th>
                            <th class="col-bool">Reviewed</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="row in rows" :key="row.id" :class="{ selected: row.selected }">
                            <td class="col-check">
                                <span class="fake-checkbox" :class="{ checked: row.selected }">
                                    <i v-if="row.selected" class="bi bi-check" />
                                </span>
                            </td>
                            <td>
                                <div class="cell-image">
                                    <span class="thumb"><i class="bi bi-flower1" /></span>
                                    <span class="cell-image-text">
                                        <span class="cell-name">{{ row.name }}</span>
                                        <span class="cell-folder">{{ row.folder }}</span>
                                    </span>
                                </div>
                            </td>
                            <td>
                                <div class="cell-tags">
                                    <span v-for="tag in row.tags" :key="tag.label" class="tag-chip"
                                        :style="chipStyle(tag.color)">{{ tag.label }}</span>
                                    <span v-if="!row.tags.length" class="cell-empty">—</span>
                                </div>
                            </td>
                            <td class="sc-num cell-date">{{ row.date }}</td>
                            <td class="col-num sc-num">{{ row.score.toFixed(2) }}</td>
                            <td class="col-flag"><span class="flag-swatch" :style="{ background: row.flag }" /></td>
                            <td class="col-bool">
                                <span class="fake-checkbox" :class="{ checked: row.reviewed }">
                                    <i v-if="row.reviewed" class="bi bi-check" />
                                </span>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>
            <div class="table-foot">
                <span>Showing <span class="sc-num">5</span> of <span class="sc-num">12,480</span> images</span>
                <span class="sc-chip sc-chip--primary"><span class="sc-num">1</span> selected</span>
            </div>
        </div>

        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Property values & cell states</h3>
                    <p class="sc-card-hint">Each type has a compact icon; edited, pending and error states stay legible without heavy chrome.</p>
                </div>
                <div class="cell-states">
                    <div class="cell-state">
                        <span class="cell-state-label">Text</span>
                        <div class="cell-box">Quercus ilex <i class="bi bi-pencil cell-hover-icon" /></div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Date</span>
                        <div class="cell-box sc-num">2026-05-14</div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Number</span>
                        <div class="cell-box sc-num">0.94</div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">URL</span>
                        <div class="cell-box cell-link">iiif.kew.org/…/0421 <i class="bi bi-box-arrow-up-right cell-hover-icon" /></div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Editing</span>
                        <div class="cell-box editing">Quercus robur<span class="caret" /></div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Pending</span>
                        <div class="cell-box pending"><span class="spinner-border spinner-border-sm" role="status" /> Saving…</div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Error</span>
                        <div class="cell-box error"><i class="bi bi-exclamation-circle" /> Invalid number</div>
                    </div>
                    <div class="cell-state">
                        <span class="cell-state-label">Empty</span>
                        <div class="cell-box cell-empty"><span>—</span></div>
                    </div>
                </div>
            </div>

            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Property type icons</h3>
                    <p class="sc-card-hint">A consistent icon vocabulary for properties, filters and pickers.</p>
                </div>
                <div class="prop-type-grid">
                    <div v-for="p in propertyTypes" :key="p.type" class="prop-type">
                        <span class="prop-type-icon"><PropertyIcon :type="p.type" /></span>
                        <span>{{ p.label }}</span>
                    </div>
                </div>
                <div class="sc-divider" />
                <div class="sc-row">
                    <span class="sc-chip"><i class="bi bi-eye" /> Visible</span>
                    <span class="sc-chip"><i class="bi bi-funnel" /> Filtered</span>
                    <span class="sc-chip"><i class="bi bi-sort-down" /> Sorted</span>
                    <span class="sc-chip"><i class="bi bi-collection" /> Grouped</span>
                    <span class="sc-chip sc-chip--primary"><i class="bi bi-tag" /> Tag property</span>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.stat-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
}

.stat-card {
    padding: 12px 14px;
}

.stat-top {
    display: flex;
    align-items: center;
    gap: 7px;
    margin-bottom: 7px;
}

.stat-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border-radius: 6px;
    background: var(--primary-light);
    color: var(--primary);
    font-size: 12px;
}

.stat-value {
    font-size: 21px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: -0.02em;
    line-height: 1.2;
}

.stat-hint {
    margin-top: 2px;
    font-size: 11.5px;
    color: var(--text-tertiary);
}

.table-card {
    padding-bottom: 10px;
}

.table-wrap {
    overflow-x: auto;
    border: 1px solid var(--border-light);
    border-radius: 8px;
}

.demo-table {
    width: 100%;
    min-width: 680px;
    border-collapse: collapse;
    font-size: 12px;
}

.demo-table th {
    padding: 6px 10px;
    background: var(--bg-secondary);
    border-bottom: 1px solid var(--border-light);
    font-size: 10.5px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.03em;
    text-transform: uppercase;
    text-align: left;
    color: var(--text-tertiary);
    white-space: nowrap;
}

.demo-table td {
    padding: 6px 10px;
    border-bottom: 1px solid var(--border-light);
    vertical-align: middle;
}

.demo-table tr:last-child td {
    border-bottom: none;
}

.demo-table tbody tr:hover {
    background: var(--hover-bg);
}

.demo-table tbody tr.selected {
    background: var(--primary-light);
}

.col-check {
    width: 32px;
    text-align: center !important;
}

.col-num {
    width: 66px;
    text-align: right !important;
}

.col-flag {
    width: 58px;
    text-align: center !important;
}

.col-bool {
    width: 66px;
    text-align: center !important;
}

.fake-checkbox {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 14px;
    height: 14px;
    border: 1px solid var(--border-color);
    border-radius: 3px;
    background: var(--bg-primary);
    color: #fff;
    font-size: 9px;
}

.fake-checkbox.checked {
    border-color: var(--primary);
    background: var(--primary);
}

.cell-image {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 170px;
}

.thumb {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    height: 28px;
    flex-shrink: 0;
    border-radius: 5px;
    background: linear-gradient(135deg, #e7f0fb, #d6ead8);
    color: #4d7c62;
    font-size: 13px;
}

.cell-image-text {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
}

.cell-name {
    font-size: 12.5px;
    font-weight: var(--font-weight-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.cell-folder {
    font-size: 10.5px;
    color: var(--text-tertiary);
}

.cell-tags {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
}

.tag-chip {
    display: inline-flex;
    align-items: center;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 11px;
    line-height: 1.35;
    white-space: nowrap;
}

.cell-date {
    font-size: 11px;
    color: var(--text-secondary);
    white-space: nowrap;
}

.flag-swatch {
    display: inline-block;
    width: 14px;
    height: 14px;
    border-radius: 4px;
    box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.08);
}

.cell-empty {
    color: var(--text-tertiary);
}

.table-foot {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-top: 8px;
    padding: 0 2px;
    font-size: 11.5px;
    color: var(--text-secondary);
}

/* Property cell states */
.cell-states {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px 12px;
}

.cell-state {
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-width: 0;
}

.cell-state-label {
    font-size: 10.5px;
    color: var(--text-tertiary);
}

.cell-box {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 5px;
    height: 28px;
    padding: 0 7px;
    overflow: hidden;
    border: 1px solid var(--border-light);
    border-radius: 5px;
    background: var(--bg-primary);
    font-size: 12px;
    white-space: nowrap;
}

.cell-hover-icon {
    font-size: 10px;
    color: var(--text-tertiary);
}

.cell-link {
    color: var(--primary);
    font-size: 11px;
}

.cell-box.editing {
    border-color: var(--cell-blue);
    box-shadow: 0 0 0 1px var(--cell-blue);
    justify-content: flex-start;
}

.cell-box.editing .caret {
    width: 1px;
    height: 14px;
    background: var(--primary);
    animation: blink 1s steps(2) infinite;
}

@keyframes blink {
    50% { opacity: 0; }
}

.cell-box.pending {
    justify-content: flex-start;
    gap: 6px;
    color: var(--text-secondary);
}

.cell-box.pending .spinner-border {
    width: 10px;
    height: 10px;
    border-width: 1.5px;
    color: var(--primary);
}

.cell-box.error {
    justify-content: flex-start;
    gap: 5px;
    border-color: color-mix(in srgb, var(--error) 40%, white);
    background: color-mix(in srgb, var(--error) 6%, white);
    color: var(--error);
}

.cell-box.cell-empty {
    justify-content: flex-start;
    background: var(--bg-secondary);
}

/* Property type grid */
.prop-type-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
    gap: 7px;
}

.prop-type {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 6px 8px;
    border: 1px solid var(--border-light);
    border-radius: 6px;
    background: var(--bg-secondary);
    font-size: 12px;
    color: var(--text-primary);
}

.prop-type-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 20px;
    height: 20px;
    border-radius: 4px;
    background: var(--island-surface);
    color: var(--text-secondary);
    font-size: 11px;
}

@media (max-width: 900px) {
    .stat-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}

@media (max-width: 560px) {
    .cell-states {
        grid-template-columns: 1fr;
    }
}
</style>
