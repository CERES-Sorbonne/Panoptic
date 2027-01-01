<script setup lang="ts">
import IslandPanel from '@/layouts/IslandPanel.vue'
import SettingsButton from '@/components/settings/SettingsButton.vue'
import PropertyIcon from '@/components/properties/PropertyIcon.vue'
import { PropertyType } from '@/data/models'

const tiles = [
    { icon: 'bi-flower1', bg: 'linear-gradient(135deg, #e7f0fb, #d6ead8)', color: '#4d7c62' },
    { icon: 'bi-tree', bg: 'linear-gradient(135deg, #f4ecd8, #dce8cf)', color: '#5f7d45' },
    { icon: 'bi-flower2', bg: 'linear-gradient(135deg, #f6e8ea, #e9e2f4)', color: '#9a5b72' },
    { icon: 'bi-flower3', bg: 'linear-gradient(135deg, #eef4dc, #dbe9d0)', color: '#67824a' },
    { icon: 'bi-egg-fried', bg: 'linear-gradient(135deg, #f7eedf, #e8e2d4)', color: '#9b7b4a' },
    { icon: 'bi-flower1', bg: 'linear-gradient(135deg, #e4f0f2, #d5e3ee)', color: '#4b7a86' },
]

const properties = [
    { name: 'Species', type: PropertyType.multi_tags, pinned: ['bi-funnel', 'bi-sort-down', 'bi-collection'], selected: true, count: 3 },
    { name: 'Collection date', type: PropertyType.date, pinned: ['bi-sort-down'], count: 1 },
    { name: 'Herbarium', type: PropertyType.string, pinned: [], count: 0 },
    { name: 'Confidence', type: PropertyType.number, pinned: ['bi-funnel'], count: 1 },
    { name: 'Reviewed', type: PropertyType.checkbox, pinned: [], count: 0 },
]

const treeRows = [
    { label: 'Angiosperms', count: '3,412', depth: 0, state: 'selected' },
    { label: 'Ferns', count: '1,204', depth: 0, state: 'normal' },
    { label: 'Lichens', count: '842', depth: 0, state: 'partial' },
    { label: 'Mosses & liverworts', count: '318', depth: 0, state: 'normal' },
]
</script>

<template>
    <div class="sc-stack">
        <!-- Mini shell preview -->
        <div class="sc-card shell-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Application shell</h3>
                <p class="sc-card-hint">A miniature of the project view: activity bar, toolbar, folder tree, filter row and image grid — all synthetic data.</p>
            </div>
            <div class="shell-preview">
                <div class="shell-activity">
                    <span class="activity-btn"><i class="bi bi-arrow-left" /></span>
                    <span class="activity-btn active"><i class="bi bi-folder2-open" /></span>
                    <span class="activity-btn"><i class="bi bi-list-ul" /></span>
                    <span class="activity-btn"><i class="bi bi-box-arrow-in-up" /></span>
                    <span class="activity-btn"><i class="bi bi-download" /></span>
                </div>
                <div class="shell-body">
                    <div class="mini-toolbar">
                        <span class="mini-project">Botanical Archive</span>
                        <span class="tool-btn"><i class="bi bi-gear" /></span>
                        <span class="mini-task">
                            <i class="bi bi-cpu" />
                            <span class="mini-task-name">Importing images</span>
                            <span class="mini-task-track"><span style="width: 62%" /></span>
                            <span class="sc-num">62%</span>
                        </span>
                        <span class="tool-btn"><i class="bi bi-clock-history" /></span>
                        <span class="sc-spacer" />
                        <span class="mini-selection">
                            <span class="mini-seg"><i class="bi bi-x" /><b class="sc-num">3</b></span>
                            <span class="mini-seg"><i class="bi bi-image" /></span>
                            <span class="mini-seg"><i class="bi bi-paint-bucket" /></span>
                            <span class="mini-seg"><i class="bi bi-terminal" /></span>
                        </span>
                        <span class="mini-profile"><i class="bi bi-person-circle" /> Camille</span>
                        <span class="tool-btn"><i class="bi bi-bell" /></span>
                        <span class="mini-lang"><i class="bi bi-translate" /> FR</span>
                    </div>

                    <div class="mini-content">
                        <IslandPanel class="preview-folder">
                            <template #header>
                                <div class="mini-tw-header">
                                    <span class="mini-tw-title">Folders</span>
                                    <span class="mini-tw-actions">
                                        <i class="bi bi-arrows-expand" /><i class="bi bi-dash" />
                                    </span>
                                </div>
                                <div class="mini-search"><i class="bi bi-search" /><span>Search a folder</span></div>
                            </template>
                            <div class="mini-tree">
                                <div class="mini-source">
                                    <i class="bi bi-square source-check" />
                                    <i class="bi bi-chevron-down caret" />
                                    <i class="bi bi-hdd source-icon" />
                                    <div class="mini-source-text">
                                        <div class="mini-source-top">
                                            <span>Herbarium scans</span>
                                            <span class="sc-num">8,240</span>
                                        </div>
                                        <div class="mini-source-sub">/Volumes/Archive/herbarium</div>
                                    </div>
                                </div>
                                <div v-for="row in treeRows" :key="row.label" class="mini-row"
                                    :class="row.state">
                                    <i class="bi indent-spacer" />
                                    <i class="bi" :class="row.state === 'selected' ? 'bi-check-square-fill check' : row.state === 'partial' ? 'bi-dash-square-fill check' : 'bi-square check'" />
                                    <span class="caret-spacer" />
                                    <span class="mini-row-label">{{ row.label }}</span>
                                    <span class="sc-num mini-row-count">{{ row.count }}</span>
                                    <i class="bi bi-three-dots mini-row-menu" />
                                </div>
                                <div class="mini-source second">
                                    <i class="bi bi-square source-check" />
                                    <i class="bi bi-chevron-right caret" />
                                    <i class="bi bi-globe2 source-icon" />
                                    <div class="mini-source-text">
                                        <div class="mini-source-top">
                                            <span>Kew IIIF</span>
                                            <span class="sc-num">4,240</span>
                                        </div>
                                        <div class="mini-source-sub">iiif.kew.org/herbarium</div>
                                    </div>
                                </div>
                                <div class="mini-import">
                                    <i class="bi bi-hourglass" />
                                    <div class="mini-source-text">
                                        <div class="mini-source-top">
                                            <span class="sc-muted">Ferns collection</span>
                                            <span class="sc-num">318 / 900</span>
                                        </div>
                                        <div class="mini-import-track"><span style="width: 35%" /></div>
                                    </div>
                                </div>
                            </div>
                            <div class="mini-selection-bar">
                                <span>3 folders selected</span>
                                <span class="mini-link">Show all</span>
                            </div>
                            <div class="mini-add"><i class="bi bi-folder-plus" /> Add an image source</div>
                        </IslandPanel>

                        <div class="preview-main">
                            <div class="mini-filter">
                                <span class="mini-chip"><i class="bi bi-grid-3x3-gap" /> Images</span>
                                <span class="mini-chip primary"><i class="bi bi-funnel" /> Filter <span class="mini-count">1</span></span>
                                <span class="mini-chip"><i class="bi bi-collection" /> Group</span>
                                <span class="mini-chip"><i class="bi bi-sort-down" /> Sort</span>
                                <span class="mini-search-table"><i class="bi bi-search" /> Search by text</span>
                            </div>
                            <IslandPanel class="preview-view">
                                <div class="mini-grid">
                                    <div v-for="n in 12" :key="n" class="mini-tile"
                                        :style="{ background: tiles[(n - 1) % tiles.length].bg }">
                                        <i class="bi" :class="tiles[(n - 1) % tiles.length].icon"
                                            :style="{ color: tiles[(n - 1) % tiles.length].color }" />
                                        <span v-if="n === 2 || n === 7" class="mini-tile-tag">Angiosperms</span>
                                    </div>
                                </div>
                            </IslandPanel>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Panels row -->
        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Tool window panel</h3>
                    <p class="sc-card-hint">Header in small caps, quiet actions, flat list rows with pinned state chips.</p>
                </div>
                <IslandPanel>
                    <template #header>
                        <div class="tw-header">
                            <span class="tw-title">Properties</span>
                            <div class="tw-actions">
                                <button class="tw-action"><i class="bi bi-plus-lg" /></button>
                                <button class="tw-action"><i class="bi bi-folder-plus" /></button>
                                <button class="tw-action"><i class="bi bi-dash" /></button>
                            </div>
                        </div>
                    </template>
                    <div class="prop-list">
                        <div v-for="prop in properties" :key="prop.name" class="prop-row"
                            :class="{ selected: prop.selected }">
                            <i class="bi bi-circle-fill prop-dot" />
                            <PropertyIcon :type="prop.type" class="prop-icon" />
                            <span class="prop-name">{{ prop.name }}</span>
                            <span class="prop-count sc-num">{{ prop.count ? '2.4k' : '—' }}</span>
                            <span class="prop-pins">
                                <i v-for="p in prop.pinned" :key="p" class="bi" :class="p" />
                            </span>
                        </div>
                        <div class="prop-row dragged">
                            <i class="bi bi-circle-fill prop-dot" />
                            <PropertyIcon :type="PropertyType.url" class="prop-icon" />
                            <span class="prop-name">Source URL</span>
                            <span class="sc-chip sc-chip--primary">dragging</span>
                        </div>
                    </div>
                </IslandPanel>
            </div>

            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Tree rows & empty states</h3>
                    <p class="sc-card-hint">Selection mirrors the folder panel; empty states always offer the next action.</p>
                </div>
                <div class="tree-demo">
                    <div class="tree-head"><span class="sc-label">Selection states</span></div>
                    <div class="demo-tree">
                        <div class="demo-tree-row selected">
                            <i class="bi bi-check-square-fill tree-check" /><i class="bi bi-chevron-down tree-caret" />
                            <span class="tree-label">Angiosperms</span><span class="sc-num tree-count">3,412</span>
                        </div>
                        <div class="demo-tree-row partial">
                            <i class="bi bi-dash-square-fill tree-check" /><i class="bi bi-chevron-right tree-caret" />
                            <span class="tree-label">Lichens</span><span class="sc-num tree-count">842</span>
                        </div>
                        <div class="demo-tree-row hovered">
                            <i class="bi bi-square tree-check" /><i class="bi bi-chevron-right tree-caret" />
                            <span class="tree-label">Ferns</span><span class="sc-num tree-count">1,204</span>
                            <i class="bi bi-three-dots tree-menu" />
                        </div>
                        <div class="demo-tree-row disabled">
                            <i class="bi bi-square tree-check" /><span class="tree-caret-spacer" />
                            <span class="tree-label">Archived scans</span><span class="sc-num tree-count">—</span>
                        </div>
                    </div>
                    <div class="empty-demo">
                        <i class="bi bi-images" />
                        <span>No folders yet</span>
                        <SettingsButton variant="primary" icon="bi-folder-plus">Add an image source</SettingsButton>
                    </div>
                </div>
            </div>
        </div>

        <!-- Settings cards + tabs/menu -->
        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Settings cards</h3>
                    <p class="sc-card-hint">Coverage card with progress, metadata chips and inline actions.</p>
                </div>
                <div class="demo-settings">
                    <article class="type-card">
                        <div class="type-top">
                            <div class="type-infos">
                                <div class="type-name">Thumbnails <span class="sc-chip">256 px</span></div>
                                <div class="type-details">
                                    <span class="sc-chip">webp</span>
                                    <span class="sc-chip">auto on import</span>
                                </div>
                            </div>
                            <div class="sc-row">
                                <SettingsButton icon="bi-arrow-clockwise">Generate missing</SettingsButton>
                                <SettingsButton variant="ghost" icon="bi-trash" />
                            </div>
                        </div>
                        <div class="sc-meter type-track"><span style="width: 82%" /></div>
                        <div class="type-coverage">
                            <span><span class="sc-num">8,240</span> of <span class="sc-num">10,000</span> images</span>
                            <span><span class="sc-num">1,760</span> missing</span>
                            <span class="type-percent sc-num">82%</span>
                        </div>
                    </article>
                    <article class="type-card">
                        <div class="type-top">
                            <div class="type-infos">
                                <div class="type-name">Full image <span class="sc-chip">original</span></div>
                                <div class="type-details">
                                    <span class="sc-chip">jpeg</span>
                                    <span class="sc-chip">auto on import</span>
                                </div>
                            </div>
                            <div class="sc-row">
                                <i class="bi bi-check-circle-fill type-done" />
                                <SettingsButton variant="ghost" icon="bi-trash" />
                            </div>
                        </div>
                        <div class="sc-meter sc-meter--success type-track"><span style="width: 100%" /></div>
                        <div class="type-coverage">
                            <span><span class="sc-num">10,000</span> of <span class="sc-num">10,000</span> images</span>
                            <span class="type-done"><i class="bi bi-check-circle-fill" /> Complete</span>
                            <span class="type-percent sc-num">100%</span>
                        </div>
                    </article>
                </div>
            </div>

            <div class="sc-stack">
                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Tabs & segmented control</h3>
                        <p class="sc-card-hint">Soft pill tabs and quiet segmented switches.</p>
                    </div>
                    <div class="demo-tabbar">
                        <span class="demo-tab active">Overview</span>
                        <span class="demo-tab">Field notes</span>
                        <span class="demo-tab">Duplicates</span>
                        <span class="demo-tab-add"><i class="bi bi-plus" /></span>
                        <span class="sc-spacer" />
                        <span class="demo-segmented">
                            <span class="seg-item selected">Mine</span>
                            <span class="seg-item">All</span>
                        </span>
                    </div>
                </div>

                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Dropdown menu</h3>
                        <p class="sc-card-hint">Popup attached to a row's ⋮ button: context first, actions below.</p>
                    </div>
                    <div class="demo-popup">
                        <div class="popup-info">
                            <div class="popup-path">/Volumes/Archive/herbarium/angiosperms</div>
                            <div>3 subfolders</div>
                        </div>
                        <div class="popup-item"><i class="bi bi-funnel" /><span>Show only this folder</span></div>
                        <div class="popup-item"><i class="bi bi-arrow-clockwise" /><span>Re-import</span></div>
                        <div class="popup-item danger"><i class="bi bi-trash" /><span>Remove</span></div>
                    </div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
/* ── Mini shell preview ─────────────────────────────────────────────── */
.shell-card {
    padding: 14px 14px 14px;
}

.shell-preview {
    display: flex;
    height: 320px;
    overflow: hidden;
    border-radius: 9px;
    background: var(--island-canvas);
    border: 1px solid var(--island-border);
}

.shell-activity {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 3px;
    width: 36px;
    flex-shrink: 0;
    padding: 8px 2px 0 4px;
}

.activity-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 27px;
    height: 27px;
    border-radius: 7px;
    color: var(--text-secondary);
    font-size: 15px;
}

.activity-btn.active {
    background: var(--primary);
    color: #fff;
}

.shell-body {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-width: 0;
}

.mini-toolbar {
    display: flex;
    align-items: center;
    gap: 4px;
    height: 34px;
    padding: 0 8px 0 4px;
    min-width: 0;
}

.mini-project {
    max-width: 150px;
    padding: 0 6px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 11.5px;
    font-weight: var(--font-weight-bold);
}

.tool-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border-radius: 5px;
    color: var(--text-primary);
    font-size: 12px;
}

.mini-task {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    padding: 0 6px;
    border-radius: 5px;
    color: var(--primary);
    font-size: 10px;
    white-space: nowrap;
}

.mini-task-name {
    max-width: 92px;
    overflow: hidden;
    text-overflow: ellipsis;
    font-weight: var(--font-weight-medium);
}

.mini-task-track {
    position: relative;
    width: 46px;
    height: 4px;
    overflow: hidden;
    border-radius: 3px;
    background: #e3edf7;
}

.mini-task-track span {
    position: absolute;
    inset: 0 auto 0 0;
    border-radius: 3px;
    background: var(--primary);
}

.mini-selection {
    display: inline-flex;
    align-items: center;
    height: 24px;
    overflow: hidden;
    border: 2px solid var(--primary);
    border-radius: 6px;
    background: #f7f8fa;
    color: var(--text-secondary);
    font-size: 11px;
}

.mini-seg {
    display: inline-flex;
    align-items: center;
    gap: 2px;
    height: 100%;
    padding: 0 5px;
    border-left: 1px solid var(--border-color);
}

.mini-seg:first-child {
    border-left: none;
}

.mini-seg b {
    color: var(--text-primary);
}

.mini-profile {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    padding: 0 5px;
    border-radius: 5px;
    font-size: 10.5px;
    color: var(--text-primary);
    white-space: nowrap;
}

.mini-profile .bi {
    font-size: 13px;
}

.mini-lang {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 0 4px;
    font-size: 11px;
    white-space: nowrap;
}

.mini-content {
    display: flex;
    flex: 1;
    gap: 6px;
    min-height: 0;
    padding: 0 6px 6px 0;
}

.preview-folder {
    width: 214px;
    flex-shrink: 0;
}

.mini-tw-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 27px;
    padding: 0 3px 0 8px;
}

.mini-tw-title {
    font-size: 10px;
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: var(--text-secondary);
}

.mini-tw-actions {
    display: flex;
    gap: 4px;
    font-size: 10px;
    color: var(--text-tertiary);
}

.mini-search {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 24px;
    margin: 1px 5px 4px;
    padding: 0 7px;
    border-radius: 6px;
    background: var(--bg-secondary);
    color: var(--text-tertiary);
    font-size: 10px;
}

.mini-tree {
    flex: 1;
    min-height: 0;
    overflow: hidden;
    padding: 0 0 2px;
}

.mini-source {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 40px;
    padding: 0 6px;
    background: var(--bg-secondary);
}

.mini-source.second {
    border-top: 1px solid var(--border-light);
}

.source-check {
    width: 15px;
    color: var(--text-tertiary);
    font-size: 11px;
}

.caret {
    width: 10px;
    font-size: 8px;
    color: var(--text-tertiary);
}

.source-icon {
    font-size: 13px;
    color: var(--text-secondary);
}

.mini-source-text {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
}

.mini-source-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
    font-size: 11px;
    font-weight: var(--font-weight-semibold);
}

.mini-source-top span:first-child {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.mini-source-top .sc-num {
    font-size: 9.5px;
    font-weight: 400;
    color: var(--text-tertiary);
}

.mini-source-sub {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 9.5px;
    color: var(--text-tertiary);
}

.mini-row {
    display: flex;
    align-items: center;
    gap: 4px;
    height: 23px;
    padding: 0 6px;
    font-size: 11px;
    color: var(--text-primary);
}

.mini-row.selected {
    background: var(--primary-light);
}

.mini-row.partial {
    background: rgba(232, 244, 253, 0.5);
}

.indent-spacer {
    width: 8px;
}

.caret-spacer {
    width: 8px;
}

.mini-row .check {
    color: var(--text-tertiary);
    font-size: 11px;
}

.mini-row.selected .check,
.mini-row.partial .check {
    color: var(--primary);
}

.mini-row-label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.mini-row.selected .mini-row-label {
    font-weight: var(--font-weight-medium);
}

.mini-row-count {
    font-size: 9.5px;
    color: var(--text-tertiary);
}

.mini-row.selected .mini-row-count {
    color: var(--primary);
}

.mini-row-menu {
    display: none;
    font-size: 10px;
    color: var(--text-tertiary);
}

.mini-row:hover .mini-row-count {
    display: none;
}

.mini-row:hover .mini-row-menu {
    display: inline;
}

.mini-import {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 38px;
    padding: 0 6px 0 21px;
    border-top: 1px solid var(--border-light);
    color: var(--text-secondary);
    font-size: 10px;
}

.mini-import .bi {
    font-size: 10px;
    color: var(--text-tertiary);
}

.mini-import-track {
    height: 3px;
    margin-top: 4px;
    overflow: hidden;
    border-radius: 2px;
    background: var(--bg-tertiary);
}

.mini-import-track span {
    display: block;
    height: 100%;
    background: var(--primary);
}

.mini-selection-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 24px;
    padding: 0 8px;
    border-top: 1px solid var(--border-light);
    font-size: 9.5px;
    color: var(--text-secondary);
}

.mini-link {
    color: var(--primary);
}

.mini-add {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 26px;
    padding: 0 8px;
    border-top: 1px solid var(--border-light);
    font-size: 10px;
    color: var(--text-tertiary);
}

.preview-main {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
}

.mini-filter {
    display: flex;
    align-items: center;
    gap: 4px;
    height: 30px;
    padding: 0 2px;
    overflow: hidden;
    white-space: nowrap;
}

.mini-chip {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    height: 21px;
    padding: 0 6px;
    border-radius: 5px;
    background: var(--island-surface);
    border: 1px solid var(--border-light);
    color: var(--text-secondary);
    font-size: 9.5px;
}

.mini-chip.primary {
    background: var(--primary-light);
    border-color: transparent;
    color: var(--primary);
}

.mini-count {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 13px;
    height: 13px;
    border-radius: 50%;
    background: var(--primary);
    color: #fff;
    font-size: 8px;
}

.mini-search-table {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 21px;
    margin-left: auto;
    padding: 0 7px;
    border-radius: 5px;
    background: var(--bg-secondary);
    color: var(--text-tertiary);
    font-size: 9.5px;
}

.preview-view {
    flex: 1;
    min-height: 0;
}

.mini-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 3px;
    padding: 4px;
    overflow: hidden;
}

.mini-tile {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    aspect-ratio: 1.25;
    border-radius: 4px;
    overflow: hidden;
}

.mini-tile .bi {
    font-size: 22px;
    opacity: 0.65;
}

.mini-tile-tag {
    position: absolute;
    bottom: 3px;
    left: 3px;
    max-width: calc(100% - 6px);
    padding: 1px 4px;
    border-radius: 3px;
    background: rgba(255, 255, 255, 0.85);
    color: var(--primary-dark);
    font-size: 7.5px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

/* ── Panels ─────────────────────────────────────────────────────────── */
.tw-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 30px;
    padding: 0 2px 0 var(--spacing-sm);
}

.tw-title {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
    text-transform: uppercase;
    letter-spacing: 0.02em;
}

.tw-actions {
    display: flex;
    gap: 2px;
}

.tw-action {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    width: 22px;
    height: 22px;
    padding: 0;
    background: none;
    border: none;
    border-radius: var(--radius-sm) !important;
    color: var(--text-tertiary);
    font-size: 11px !important;
}

.tw-action:hover {
    background: var(--hover-bg);
    color: var(--text-primary);
}

.prop-list {
    padding: 2px 4px 6px;
}

.prop-row {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 26px;
    padding: 0 6px;
    border-radius: 5px;
    font-size: 12px;
    color: var(--text-primary);
}

.prop-row:hover {
    background: var(--hover-bg);
}

.prop-row.selected {
    background: var(--primary-light);
}

.prop-row.dragged {
    margin-top: 2px;
    border: 1px dashed var(--border-color);
    background: var(--bg-secondary);
}

.prop-dot {
    width: 12px;
    font-size: 3px;
    color: transparent;
}

.prop-row.selected .prop-dot {
    color: var(--primary);
}

.prop-icon {
    width: 15px;
    color: var(--text-secondary);
    font-size: 12px;
}

.prop-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.prop-row.selected .prop-name {
    font-weight: var(--font-weight-medium);
}

.prop-count {
    width: 34px;
    text-align: right;
    font-size: 10.5px;
    color: var(--text-tertiary);
}

.prop-pins {
    display: flex;
    gap: 3px;
    color: var(--primary);
    font-size: 10px;
}

/* Tree demo */
.tree-demo {
    display: flex;
    flex-direction: column;
    gap: 10px;
}

.demo-tree {
    display: flex;
    flex-direction: column;
    overflow: hidden;
    border: 1px solid var(--border-light);
    border-radius: 7px;
    background: var(--island-surface);
}

.demo-tree-row {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 27px;
    padding: 0 8px;
    font-size: 12px;
}

.demo-tree-row.selected {
    background: var(--primary-light);
}

.demo-tree-row.partial {
    background: color-mix(in srgb, var(--primary-light) 55%, white);
}

.demo-tree-row.hovered {
    background: var(--hover-bg);
}

.demo-tree-row.disabled {
    color: var(--text-tertiary);
}

.tree-check {
    width: 15px;
    font-size: 13px;
    color: var(--text-tertiary);
}

.selected .tree-check,
.partial .tree-check {
    color: var(--primary);
}

.tree-caret,
.tree-caret-spacer {
    width: 10px;
    font-size: 9px;
    color: var(--text-tertiary);
}

.tree-label {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.selected .tree-label {
    font-weight: var(--font-weight-medium);
}

.tree-count {
    font-size: 10.5px;
    color: var(--text-tertiary);
}

.selected .tree-count {
    color: var(--primary);
}

.tree-menu {
    font-size: 11px;
    color: var(--text-secondary);
}

.empty-demo {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 7px;
    padding: 16px 12px;
    border: 1px dashed var(--border-color);
    border-radius: 8px;
    background: var(--bg-secondary);
    color: var(--text-tertiary);
    font-size: 12.5px;
}

.empty-demo > .bi {
    font-size: 22px;
}

/* Settings demo */
.demo-settings {
    display: flex;
    flex-direction: column;
    gap: 9px;
}

.type-card {
    padding: 12px 14px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--island-shadow);
}

.type-top {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 8px 12px;
}

.type-infos {
    flex: 1 1 150px;
    min-width: 0;
}

.type-name {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    font-weight: var(--font-weight-semibold);
}

.type-details {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-top: 5px;
}

.type-details .sc-chip {
    height: 19px;
    font-size: 10.5px;
}

.type-track {
    margin-top: 11px;
}

.type-coverage {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 12px;
    margin-top: 6px;
    font-size: 11.5px;
    color: var(--text-secondary);
}

.type-done {
    color: var(--success);
    font-size: 12px;
}

.type-percent {
    margin-left: auto;
}

/* Tabs / segmented */
.demo-tabbar {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 4px 6px;
    border: 1px solid var(--border-light);
    border-radius: 8px;
    background: var(--island-surface);
}

.demo-tab {
    padding: 4px 9px;
    border-radius: 5px;
    font-size: 12.5px;
    color: var(--text-primary);
    white-space: nowrap;
}

.demo-tab:hover {
    background: var(--hover-bg);
}

.demo-tab.active {
    background: var(--primary-light);
    color: var(--text-primary);
}

.demo-tab-add {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border-radius: 5px;
    color: var(--text-secondary);
    font-size: 11px;
}

.demo-tab-add:hover {
    background: var(--hover-bg);
}

.demo-segmented {
    display: inline-flex;
    gap: 2px;
    padding: 2px;
    border-radius: var(--radius-lg);
    background: var(--bg-secondary);
    font-size: 11.5px;
}

.seg-item {
    padding: 3px 9px;
    border-radius: var(--radius-md);
    color: var(--text-secondary);
}

.seg-item.selected {
    background: var(--bg-primary);
    color: var(--text-primary);
    font-weight: var(--font-weight-medium);
    box-shadow: var(--shadow-sm);
}

/* Dropdown demo */
.demo-popup {
    width: 250px;
    max-width: 100%;
    padding: 3px;
    border: 1px solid var(--border-color);
    border-radius: 8px;
    background: var(--bg-primary);
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.12);
}

.popup-info {
    margin-bottom: 3px;
    padding: 4px 10px 6px 8px;
    border-bottom: 1px solid var(--border-light);
    color: var(--text-tertiary);
    font-size: 11px;
}

.popup-path {
    color: var(--text-secondary);
    overflow-wrap: anywhere;
}

.popup-item {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px 4px 8px;
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    font-size: 12.5px;
    cursor: pointer;
}

.popup-item:hover {
    background: var(--hover-bg);
    color: var(--text-primary);
}

.popup-item.danger:hover {
    background: color-mix(in srgb, var(--error) 8%, white);
    color: var(--error);
}

@media (max-width: 700px) {
    .shell-preview {
        height: auto;
        flex-direction: column;
    }

    .shell-activity {
        flex-direction: row;
        width: auto;
        padding: 4px;
    }

    .mini-content {
        flex-direction: column;
        padding: 0 6px 6px;
    }

    .preview-folder {
        width: auto;
        max-height: 260px;
    }

    .preview-view {
        height: 200px;
    }

    .mini-toolbar .mini-task,
    .mini-toolbar .mini-profile {
        display: none;
    }
}
</style>
