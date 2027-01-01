<script setup lang="ts">
import { ref } from 'vue'
import SettingsButton from '@/components/settings/SettingsButton.vue'
import RangeInput from '@/components/inputs/RangeInput.vue'
import { Colors } from '@/data/models'
import { tagChipStyle } from '@/components/tagtree/tagColors'

const search = ref('herbarium')
const projectName = ref('Botanical Archive')
const notes = ref('Collected during the 2026 field campaign in the eastern Pyrenees.')
const selectedFormat = ref('webp')
const maxSize = ref(256)
const threshold = ref(0.72)
const autoOnImport = ref(true)
const reviewed = ref(false)

const selectedTags = ref([
    { name: 'Angiosperms', color: 8 },
    { name: 'Pressed', color: 5 },
    { name: '2026', color: 11 },
])
const tagQuery = ref('quer')
const tagOptions = [
    { name: 'Quercus', color: 8, count: 214 },
    { name: 'Quercus ilex', color: 9, count: 186 },
    { name: 'Quercus robur', color: 10, count: 72 },
    { name: 'Dry meadow', color: 11, count: 41 },
]
const activeOption = ref(1)

function removeTag(index: number) {
    selectedTags.value.splice(index, 1)
}

function chipStyle(colorIndex: number) {
    return tagChipStyle(Colors[colorIndex]?.color ?? '#808080')
}
</script>

<template>
    <div class="sc-stack">
        <div class="sc-card">
            <div class="sc-card-head">
                <h3 class="sc-card-title">Buttons</h3>
                <p class="sc-card-hint">Compact 26–30px controls, 6px radius, quiet borders; primary and danger actions carry the color.</p>
            </div>
            <div class="button-sections">
                <div class="button-section">
                    <span class="sc-label">Settings buttons</span>
                    <div class="sc-row">
                        <SettingsButton>Cancel</SettingsButton>
                        <SettingsButton variant="primary" icon="bi-plus-lg">Create project</SettingsButton>
                        <SettingsButton variant="danger" icon="bi-trash">Delete</SettingsButton>
                        <SettingsButton variant="ghost" icon="bi-three-dots" />
                        <SettingsButton icon="bi-arrow-clockwise" loading>Generating…</SettingsButton>
                        <SettingsButton disabled>Disabled</SettingsButton>
                    </div>
                </div>
                <div class="button-section">
                    <span class="sc-label">Modal footer actions</span>
                    <div class="sc-row">
                        <button type="button" class="sc-btn">Cancel <kbd class="sc-key">Esc</kbd></button>
                        <button type="button" class="sc-btn sc-btn--primary">Run action <kbd class="sc-key">↵</kbd></button>
                        <button type="button" class="sc-btn sc-btn--danger-solid">Remove</button>
                        <button type="button" class="sc-btn sc-btn--sm"><i class="bi bi-download" /> Export</button>
                        <button type="button" class="sc-btn sc-btn--icon sc-btn--ghost" aria-label="More"><i class="bi bi-three-dots" /></button>
                    </div>
                </div>
                <div class="button-section">
                    <span class="sc-label">Selection island & icon actions</span>
                    <div class="sc-row">
                        <div class="selection-island">
                            <span class="isl-seg"><i class="bi bi-x" /><b class="sc-num">3</b></span>
                            <span class="isl-seg"><i class="bi bi-image" /></span>
                            <span class="isl-seg"><i class="bi bi-paint-bucket" /></span>
                            <span class="isl-seg"><i class="bi bi-terminal" /></span>
                        </div>
                        <span class="icon-action"><i class="bi bi-gear" /></span>
                        <span class="icon-action"><i class="bi bi-bell" /></span>
                        <span class="icon-action active"><i class="bi bi-folder2-open" /></span>
                        <span class="icon-action"><i class="bi bi-clock-history" /></span>
                    </div>
                </div>
            </div>
        </div>

        <div class="sc-grid-2">
            <div class="sc-card">
                <div class="sc-card-head">
                    <h3 class="sc-card-title">Text & numeric fields</h3>
                    <p class="sc-card-hint">White fields with a 1px border, blue focus ring, mono numbers and a 26–30px height.</p>
                </div>
                <div class="fields-demo">
                    <div class="fields-two">
                        <label class="sc-field">
                            <span class="sc-field-label">Project name</span>
                            <input v-model="projectName" class="sc-input" type="text" />
                        </label>
                        <label class="sc-field">
                            <span class="sc-field-label">Thumbnail format</span>
                            <select v-model="selectedFormat" class="sc-select">
                                <option>webp</option>
                                <option>jpeg</option>
                                <option>png</option>
                            </select>
                        </label>
                    </div>

                    <label class="sc-field">
                        <span class="sc-field-label">Search</span>
                        <span class="search-input">
                            <i class="bi bi-search" />
                            <input v-model="search" type="text" placeholder="Search a folder" />
                            <i v-if="search" class="bi bi-x-circle-fill search-clear" @click="search = ''" />
                        </span>
                    </label>

                    <label class="sc-field">
                        <span class="sc-field-label">Notes</span>
                        <textarea v-model="notes" class="sc-textarea" rows="2" />
                        <span class="sc-hint">Shown in the property panel under the image metadata.</span>
                    </label>

                    <div class="fields-two">
                        <label class="sc-field">
                            <span class="sc-field-label">Max size (px)</span>
                            <input v-model.number="maxSize" class="sc-input sc-num" type="number" min="1" />
                        </label>
                        <div class="sc-field">
                            <span class="sc-field-label">Similarity threshold</span>
                            <div class="range-row">
                                <RangeInput v-model="threshold" :min="0" :max="1" :step="0.01" live />
                                <span class="range-value sc-num">{{ Math.round(threshold * 100) }}%</span>
                            </div>
                            <span class="sc-hint">Images below this score stay hidden.</span>
                        </div>
                    </div>
                </div>
            </div>

            <div class="sc-stack">
                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Choices & toggles</h3>
                        <p class="sc-card-hint">Native checkboxes and switches tinted with the primary color.</p>
                    </div>
                    <div class="choices-demo">
                        <label class="sc-switch">
                            <input v-model="autoOnImport" type="checkbox" />
                            <span>Generate on import</span>
                        </label>
                        <label class="form-check form-switch sc-switch">
                            <input class="form-check-input" v-model="reviewed" type="checkbox" role="switch" />
                            <span>Mark as reviewed</span>
                        </label>
                        <div class="choice-row">
                            <span class="sc-chip sc-chip--primary">Instance mode</span>
                            <span class="sc-chip">Image mode</span>
                            <span class="sc-chip sc-chip--success"><i class="bi bi-check-lg" /> Complete</span>
                            <span class="sc-chip sc-chip--warning"><i class="bi bi-hourglass" /> Pending</span>
                            <span class="sc-chip sc-chip--danger"><i class="bi bi-x-lg" /> Failed</span>
                        </div>
                    </div>
                </div>

                <div class="sc-card">
                    <div class="sc-card-head">
                        <h3 class="sc-card-title">Tag input & picker</h3>
                        <p class="sc-card-hint">Pastel tag chips derived from the color palette; picker rows show counts and create action.</p>
                    </div>
                    <div class="tag-demo">
                        <div class="tag-input">
                            <span v-for="(tag, index) in selectedTags" :key="tag.name" class="tag-chip"
                                :style="chipStyle(tag.color)">
                                {{ tag.name }}
                                <i class="bi bi-x tag-remove" @click="removeTag(index)" />
                            </span>
                            <input type="text" placeholder="Add a tag…" />
                        </div>
                        <div class="tag-picker">
                            <div class="tag-picker-search">
                                <i class="bi bi-search" />
                                <input v-model="tagQuery" type="text" placeholder="Search or create a tag" />
                            </div>
                            <div class="tag-picker-list">
                                <div v-for="(tag, index) in tagOptions" :key="tag.name" class="tag-option"
                                    :class="{ selected: index === activeOption }" @click="activeOption = index">
                                    <span class="tag-dot" :style="{ background: Colors[tag.color].color }" />
                                    <span class="tag-option-name">{{ tag.name }}</span>
                                    <span class="sc-num tag-option-count">{{ tag.count }}</span>
                                </div>
                                <div class="tag-option create">
                                    <i class="bi bi-plus-lg" />
                                    <span class="tag-option-name">Create “{{ tagQuery || 'New tag' }}”</span>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.button-sections {
    display: flex;
    flex-direction: column;
    gap: 13px;
}

.button-section {
    display: flex;
    flex-direction: column;
    gap: 6px;
}

.selection-island {
    display: inline-flex;
    align-items: center;
    height: 28px;
    overflow: hidden;
    border: 2px solid var(--primary);
    border-radius: 6px;
    background: #f7f8fa;
    color: var(--text-secondary);
    font-size: 12px;
}

.isl-seg {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    height: 100%;
    padding: 0 7px;
    border-left: 1px solid var(--border-color);
}

.isl-seg:first-child {
    border-left: none;
}

.isl-seg b {
    color: var(--text-primary);
}

.icon-action {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: 6px;
    color: var(--text-primary);
    font-size: 14px;
}

.icon-action:hover {
    background: var(--hover-bg);
}

.icon-action.active {
    background: var(--primary);
    color: #fff;
}

.fields-demo {
    display: flex;
    flex-direction: column;
    gap: 12px;
}

.fields-two {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
}

.search-input {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 8px;
    border: 1px solid transparent;
    border-radius: 6px;
    background: var(--bg-secondary);
    color: var(--text-tertiary);
    font-size: 12px;
}

.search-input:focus-within {
    border-color: var(--primary);
    background: var(--island-surface);
}

.search-input input {
    flex: 1;
    min-width: 0;
    border: none;
    background: none;
    outline: none;
    color: var(--text-primary);
    font-size: 13px;
}

.search-input input::placeholder {
    color: var(--text-tertiary);
}

.search-clear {
    cursor: pointer;
    color: var(--text-tertiary);
}

.search-clear:hover {
    color: var(--text-primary);
}

.range-row {
    display: flex;
    align-items: center;
    gap: 10px;
    height: 30px;
}

.range-row :deep(.custom-slider) {
    flex: 1;
    min-width: 0;
}

.range-value {
    flex: 0 0 38px;
    padding: 2px 5px;
    border-radius: 4px;
    background: var(--bg-secondary);
    font-size: 11px;
    text-align: center;
    color: var(--text-secondary);
}

.sc-switch.form-switch {
    padding-left: 0;
    margin-left: 0;
}

.sc-switch.form-switch .form-check-input {
    margin: 0;
}

.choices-demo {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.choice-row {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-top: 4px;
}

.tag-demo {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.tag-input {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px;
    min-height: 34px;
    padding: 4px 6px;
    border: 1px solid var(--border-color);
    border-radius: 6px;
    background: var(--bg-primary);
}

.tag-chip {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 11.5px;
    line-height: 1.35;
}

.tag-remove {
    opacity: 0.55;
    font-size: 10px;
    cursor: pointer;
}

.tag-remove:hover {
    opacity: 1;
}

.tag-input input {
    flex: 1;
    min-width: 90px;
    border: none;
    background: none;
    outline: none;
    padding: 1px 3px;
    font-size: 12.5px;
    color: var(--text-primary);
}

.tag-input input::placeholder {
    color: var(--text-tertiary);
}

.tag-picker {
    overflow: hidden;
    border: 1px solid var(--border-color);
    border-radius: 7px;
    background: var(--bg-primary);
    box-shadow: 0 3px 10px rgba(0, 0, 0, 0.07);
}

.tag-picker-search {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px 8px;
    border-bottom: 1px solid var(--border-light);
    color: var(--text-tertiary);
    font-size: 12px;
}

.tag-picker-search input {
    flex: 1;
    min-width: 0;
    border: none;
    background: none;
    outline: none;
    font-size: 12.5px;
    color: var(--text-primary);
}

.tag-picker-list {
    padding: 3px;
}

.tag-option {
    display: flex;
    align-items: center;
    gap: 7px;
    height: 25px;
    padding: 0 7px;
    border-radius: 4px;
    font-size: 12.5px;
    cursor: pointer;
}

.tag-option:hover {
    background: var(--hover-bg);
}

.tag-option.selected {
    background: var(--primary-light);
}

.tag-option.create {
    color: var(--primary);
    border-top: 1px solid var(--border-light);
    border-radius: 0 0 4px 4px;
    margin-top: 2px;
}

.tag-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
}

.tag-option-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.tag-option-count {
    font-size: 10.5px;
    color: var(--text-tertiary);
}

@media (max-width: 560px) {
    .fields-two {
        grid-template-columns: 1fr;
    }
}
</style>
