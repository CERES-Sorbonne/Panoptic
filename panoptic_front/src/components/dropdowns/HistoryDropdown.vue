<script setup lang="ts">
// History button in the toolbar: this user's changes with undo and redo arrows, or the last
// commits of the whole project, whoever made them.
import { computed, ref, watch } from 'vue'
import Dropdown from './Dropdown.vue'
import { useDataStore } from '@/data/stores/dataStore'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { apiGetCommits } from '@/data/api/projectApi'
import { CommitInfo } from '@/data/models'
import wTT from '@/components/tooltips/withToolTip.vue'

const data = useDataStore()
const panoptic = usePanopticStore()
const flash = ref(false)

const maxShow = 5
const maxCommits = 20

// 'own': the undo and redo lists of this user, the ones Ctrl+Z works on.
// 'all': the commits of the project, only shown here.
const scope = ref<'own' | 'all'>('own')
const commits = ref<CommitInfo[]>([])
const loading = ref(false)

// Set a background only while flashing. Any inline background, even `transparent`,
// would win over the :hover rule in the CSS.
const buttonStyle = computed(() => flash.value ? { backgroundColor: '#89b0cd' } : {})

// Show at most maxShow changes on each side. The next one of each list is its last: it is shown
// next to the arrows.
const undos = computed(() => [...data.history.undo].reverse().slice(0, maxShow))
const redos = computed(() => data.history.redo.slice(-maxShow))

const canUndo = computed(() => data.history.undo.length > 0)
const canRedo = computed(() => data.history.redo.length > 0)

const userNames = computed(() => {
    const res: { [id: string]: string } = {}
    for (const u of panoptic.users) res[u.id] = u.name
    return res
})

// Who made a commit: a user, else what did (import, plugin, system).
function authorName(commit: CommitInfo) {
    if (commit.source !== 'user' || !commit.author) return commit.source
    return userNames.value[commit.author] ?? commit.author
}

async function loadAll() {
    loading.value = true
    try {
        // The user names are needed for the author labels. Some start paths do not load them.
        if (!panoptic.users.length) await panoptic.fetchUsers()
        commits.value = await apiGetCommits(maxCommits)
    } finally {
        loading.value = false
    }
}

function setScope(value: 'own' | 'all') {
    scope.value = value
    if (value === 'all') loadAll()
}

function onShow() {
    if (scope.value === 'all') loadAll()
}

watch(() => data.historyChanged, () => {
    if (scope.value === 'all') loadAll()
})

function formatTime(ts: number) {
    return new Date(ts).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

watch(() => data.onUndo, () => {
    flash.value = true
    setTimeout(() => flash.value = false, 100)
})
</script>

<template>
    <Dropdown @show="onShow">
        <template #button>
            <wTT message="dropdown.history.info">
                <div class="history-btn" :style="buttonStyle">
                    <i class="bi bi-clock-history"></i>
                </div>
            </wTT>
        </template>
        <template #popup>
            <div class="history-popup">
                <div class="scope">
                    <div class="scope-btn" :class="{ selected: scope === 'own' }" @click="setScope('own')">
                        {{ $t('dropdown.history.mine') }}
                    </div>
                    <div class="scope-btn" :class="{ selected: scope === 'all' }" @click="setScope('all')">
                        {{ $t('dropdown.history.all') }}
                    </div>
                </div>

                <div v-if="loading" class="empty">…</div>
                <template v-else-if="scope === 'all'">
                    <div v-if="!commits.length" class="empty">{{ $t('dropdown.history.empty') }}</div>
                    <div v-for="commit in commits" :key="commit.id" class="entry" :class="{ undone: !commit.active }">
                        <span class="time num">{{ formatTime(commit.timestamp) }}</span>
                        <span class="author">{{ authorName(commit) }}</span>
                    </div>
                </template>
                <template v-else>
                    <div v-if="!canUndo && !canRedo" class="empty">{{ $t('dropdown.history.empty') }}</div>

                    <div v-if="data.history.redo.length > maxShow" class="more num">
                        + {{ data.history.redo.length - maxShow }}
                    </div>
                    <div v-for="change in redos" :key="change.id" class="entry undone">
                        <span class="time num">{{ formatTime(change.timestamp) }}</span>
                        <span><span class="num">{{ change.changes }}</span> {{ $t('dropdown.history.changes') }}</span>
                    </div>

                    <div class="arrows">
                        <wTT v-if="canUndo" message="dropdown.history.undo">
                            <div class="arrow-btn bi bi-arrow-down" @click="data.undo"></div>
                        </wTT>
                        <div v-else class="arrow-btn disabled bi bi-arrow-down"></div>
                        <wTT v-if="canRedo" message="dropdown.history.redo">
                            <div class="arrow-btn bi bi-arrow-up" @click="data.redo"></div>
                        </wTT>
                        <div v-else class="arrow-btn disabled bi bi-arrow-up"></div>
                    </div>

                    <div v-for="change in undos" :key="change.id" class="entry">
                        <span class="time num">{{ formatTime(change.timestamp) }}</span>
                        <span><span class="num">{{ change.changes }}</span> {{ $t('dropdown.history.changes') }}</span>
                    </div>
                    <div v-if="data.history.undo.length > maxShow" class="more num">
                        + {{ data.history.undo.length - maxShow }}
                    </div>
                </template>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.history-popup {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 220px;
    padding: 8px;
    font-size: 12px;
}

/* Segmented control: two pills inside one rounded track. */
.scope {
    display: flex;
    gap: 2px;
    padding: 2px;
    margin-bottom: 4px;
    border-radius: var(--radius-lg);
    background-color: var(--bg-secondary);
}

.scope-btn {
    flex: 1;
    text-align: center;
    padding: 3px 8px;
    border-radius: var(--radius-md);
    color: var(--text-secondary);
    cursor: pointer;
    transition: background-color var(--transition-fast), color var(--transition-fast);
}

.scope-btn:hover {
    color: var(--text-primary);
}

.scope-btn.selected {
    background-color: var(--bg-primary);
    color: var(--text-primary);
    font-weight: var(--font-weight-medium);
    box-shadow: var(--shadow-sm);
}

.empty {
    padding: 6px;
    text-align: center;
    color: var(--text-secondary);
}

.entry {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: var(--radius-md);
    background-color: var(--bg-secondary);
    white-space: nowrap;
}

.time {
    color: var(--text-secondary);
}

/* Redo entries are commits that are undone right now, so they are crossed out. */
.undone {
    background-color: transparent;
    border: 1px dashed var(--border-light);
    color: var(--text-tertiary);
    text-decoration: line-through;
}

.author {
    margin-left: auto;
    padding: 0 6px;
    border-radius: 999px;
    background-color: var(--primary-light);
    color: var(--primary-dark);
    font-size: 11px;
}

.more {
    align-self: center;
    padding: 1px 8px;
    border-radius: 999px;
    background-color: var(--bg-secondary);
    color: var(--text-secondary);
    font-size: 11px;
}

.arrows {
    display: flex;
    justify-content: center;
    gap: 12px;
    padding: 2px 0;
}

.arrow-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: 50%;
    background-color: var(--primary-light);
    color: var(--primary);
    cursor: pointer;
    transition: background-color var(--transition-fast), color var(--transition-fast);
}

.arrow-btn:hover {
    background-color: var(--primary);
    color: var(--text-inverse);
}

.arrow-btn.disabled {
    background-color: var(--disabled-bg);
    color: var(--disabled-text);
    cursor: default;
}

.history-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    height: 28px;
    box-sizing: border-box;
    border-radius: var(--radius-sm);
    color: var(--text-primary);
    cursor: pointer;
    font-size: 14px;
    transition: background-color var(--transition-fast);
}

.history-btn:hover {
    background-color: var(--hover-bg);
}
</style>
