<script setup lang="ts">
import Create from '@/components/home/Create.vue';
import Options from '@/components/home/Options.vue';
import { usePanopticStore } from '@/data/stores/panopticStore';
import { computed, nextTick, ref, watch } from 'vue';
import Tutorial from '@/tutorials/Tutorial.vue';
import Egg from '@/tutorials/Egg.vue';
import PluginForm from '@/components/forms/PluginForm.vue';
import PanopticIcon from '@/components/icons/PanopticIcon.vue';
import { ModalId, PluginType, ProjectRef } from '@/data/models';
import wTT from "@/components/tooltips/withToolTip.vue";
import Dropdown from '@/components/dropdowns/Dropdown.vue';
import PluginOptionsDropdown from '@/components/dropdowns/PluginOptionsDropdown.vue';
import UserSelector from '@/components/home/UserSelector.vue';
import FolderSelectionModal from '@/components/modals/FolderSelectionModal.vue';
import FirstModal from '@/components/modals/FirstModal.vue';
import NotifModal from '@/components/modals/NotifModal.vue';
import TauriDbSelector from '@/components/tauri/TauriDbSelector.vue';
import { isTauri } from '@/data/tauriLauncherStore';
import { useProjectLoadStore } from '@/data/stores/projectLoadStore';
import { stepLabel } from '@/components/loading/progressText';

const panoptic = usePanopticStore()
// shown when the backend cannot be reached; empty means same origin
const backendUrl = (import.meta as any).env.VITE_API_ROUTE || window.location.origin

const menuMode = ref(0) // 0 options 1 create
const showPluginForm = ref(false)
const pluginFormElem = ref(null)
const show = ref(true)
const langs = ['fr', 'en']

const hasProjects = computed(() => panoptic.projects.length > 0)
const isProjectListEmpty = computed(() => panoptic.projectsLoaded && !hasProjects.value)

// the backend must have answered first: before that "no project" only means "not loaded yet"
const showTutorial = computed(() => panoptic.isConnected && panoptic.projectsLoaded && !hasProjects.value && panoptic.openModalId !== ModalId.FIRSTMODAL)

const hasPanopticMlPlugin = computed(() => panoptic.plugins.some(p => p.kind == PluginType.PIP && /^panopticml([^\w.-]|$)/i.test(p.location)))

const usePlugins = computed(() => {
    const res = {}
    panoptic.projects.forEach(project => {
        res[project.id] = {}
        panoptic.plugins.forEach(plugin => res[project.id][plugin.name] = true)
        project.excludedPlugins.forEach(pId => res[project.id][pId] = false)
    })
    return res
})

const projectLoad = useProjectLoadStore()

// the step a closing project is at (closes run in the background after leaving a project)
function closingText(project: ProjectRef): string {
    const close = projectLoad.closing[project.id]
    const step = close?.steps.find(s => s.status === 'running')
    if (!step) return ''
    return stepLabel(step.key) + (step.detail ? ' · ' + step.detail : '')
}

function openProject(project: ProjectRef) {
    if (!project.missing) panoptic.loadProject(project.id)
}

// use Unicode NON-BREAKING HYPHEN (U+2011)
// https://stackoverflow.com/questions/8753296/how-to-prevent-line-break-at-hyphens-in-all-browsers
function correctHyphen(path) {
    return path.replaceAll('-', '‑')
}

function createProject(project: { path: string, name: string }) {
    if (!project.path) return
    if (!project.name) return

    panoptic.createProject(project.path, project.name)
}

function importProject(path: string) {
    panoptic.importProject(path)
}

async function loadDefaultPlugin() {
    showPluginForm.value = true
    await nextTick()
    pluginFormElem.value.setPanopticMl()
}

async function rerender() {
    show.value = false
    await nextTick()
    show.value = true
}

async function updateIgnorePlugin(project: ProjectRef, pluginName: string, value: boolean) {
    if (!value && !project.excludedPlugins.includes(pluginName)) {
        project.excludedPlugins.push(pluginName)
    } else if (value && project.excludedPlugins.includes(pluginName)) {
        project.excludedPlugins = project.excludedPlugins.filter(n => n !== pluginName)
    }
    await panoptic.updateProject(project)
}

async function downloadPackagesInfos() {
    try {
        const data = await panoptic.getPackagesInfo();
        const jsonData = JSON.stringify(data, null, 2);
        const blob = new Blob([jsonData], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'panoptic_infos.json';
        link.click();
        URL.revokeObjectURL(url);
    } catch (error) {
        console.error('Erreur lors de la récupération ou du téléchargement des données :', error);
    }
}

// The first visit without any project opens the introduction.
watch(() => panoptic.isConnected && panoptic.projectsLoaded, (ready) => {
    if (!ready || panoptic.introShown) return
    panoptic.introShown = true
    if (!hasProjects.value) panoptic.showModal(ModalId.FIRSTMODAL)
}, { immediate: true })
</script>

<template>
    <div v-if="show">
        <Egg />
        <Tutorial v-if="showTutorial" />

        <FolderSelectionModal :id="ModalId.FOLDERSELECTION" />
        <FirstModal />
        <NotifModal />

        <div class="window2 d-flex ">
            <!-- Toujours rendue, même vide: la colonne n'apparaît pas en cours de route
                 et ne décale pas le menu principal -->
            <div class="project-menu">
                <div v-if="isProjectListEmpty" class="dimmed-2 project-empty">{{ $t('main.home.no_projects') }}</div>
                <div v-for="project in panoptic.projects" :key="project.id" class="d-flex"
                    :class="{ 'missing-project': project.missing }">
                    <div class="project flex-grow-1 overflow-hidden" @click="openProject(project)">
                        <h5 class="m-0">{{ project.name }}</h5>
                        <div class="m-0 p-0 text-wrap text-break dimmed-2" style="font-size: 13px;">{{
                            correctHyphen(project.folder) }}</div>
                        <div v-if="projectLoad.closing[project.id]?.status === 'running'" class="closing-line">
                            <span class="spinner-border spinner-border-sm me-1"></span>
                            {{ $t('main.loading.closing') }}<template v-if="closingText(project)"> · {{ closingText(project) }}</template>
                        </div>
                        <div v-else-if="projectLoad.closing[project.id]?.status === 'failed'" class="closing-line text-danger"
                            @click.stop="projectLoad.dismissClose(project.id)">
                            <i class="bi bi-exclamation-triangle me-1"></i>{{ $t('main.loading.close_failed') }}: {{ projectLoad.closing[project.id].error }}
                        </div>
                        <div v-if="project.missing" class="text-danger" style="font-size: 12px;">{{ $t('main.home.missing_folder') }}</div>
                    </div>
                    <div class="project-option flex-shrink-0">
                        <Dropdown>
                            <template #button>
                                <div style="position: relative; top: 10px;"><i class="bb bi bi-three-dots-vertical"></i>
                                </div>
                            </template>
                            <template #popup="{ hide }">
                                <div class="text-start p-1">
                                    <div @click="panoptic.deleteProject(project.id);" class="bb">
                                        <i class="bi bi-trash me-1"></i>delete
                                    </div>
                                    <div style="border-top: 1px solid var(--border-color); width: 100%;" class="mt-1">
                                    </div>
                                    <div v-for="p in panoptic.plugins" class="mt-1">
                                        <input type="checkbox" class="me-1" :checked="usePlugins[project.id][p.name]"
                                            @change="e => updateIgnorePlugin(project, p.name, (e.target as any).checked)" />{{
                                                p.name }}
                                    </div>
                                    <!-- <div class="m-1 base-hover p-1"><i class="bi bi-pen me-1"></i>rename</div> -->
                                </div>
                            </template>
                        </Dropdown>

                    </div>
                </div>
            </div>
            <div class="flex-grow-1 d-flex flex-column overflow-hidden">
                <div class="d-flex flex-column main-menu justify-content-center">
                    <div>
                        <div class="icon">
                            <PanopticIcon />
                        </div>
                        <h1 class="m-0 p-0">Panoptic</h1>
                        <!-- rendu même hors connexion pour réserver la hauteur de la ligne -->
                        <div class="d-flex justify-content-center gap-1"
                            :style="{ visibility: panoptic.isConnected ? 'visible' : 'hidden' }">
                            <h6 class="dimmed-2 mt-1">Version <span class="num">{{ panoptic.version }}</span> </h6>
                            <wTT message='main.home.version_tooltip'><i class="bb bi-bug" style="margin-right:0.5rem"
                                    @click="downloadPackagesInfos"></i></wTT>
                        </div>
                        <TauriDbSelector v-if="isTauri && panoptic.isConnected" confirm class="mt-2" />
                        <div class="lang">
                            <i class="bi bi-translate" style="margin-right:0.5rem"></i>
                            <select v-model="$i18n.locale" @change="rerender">
                                <option v-for="(lang, i) in langs" :key="`Lang${i}`" :value="lang">
                                    {{ lang.toUpperCase() }}
                                </option>
                            </select>
                        </div>
                        <div class="ui-showcase-link">
                            <router-link to="/showcase"><i class="bi bi-palette me-1"></i>UI showcase</router-link>
                        </div>
                    </div>
                    <div v-if="!panoptic.isConnected" class="backend-status mt-5 pt-5 text-center">
                        <template v-if="panoptic.failedConnected">
                            <i class="bi bi-exclamation-triangle text-danger me-1"></i>
                            {{ $t('main.home.backend.failed') }}
                            <div class="dimmed-2 mt-1" style="font-size: 12px;">{{ backendUrl }}</div>
                        </template>
                        <template v-else>
                            <span class="spinner-border spinner-border-sm text-secondary me-2" role="status" aria-hidden="true"></span>
                            {{ $t('main.home.backend.connecting') }}
                        </template>
                    </div>
                    <div v-else id="main-menu" class="create-menu mt-5 pt-5">
                        <Options v-if="menuMode == 0" @create="menuMode = 1" @import="importProject" />
                        <Create v-if="menuMode == 1" @cancel="menuMode = 0" @create="createProject" />
                    </div>
                    <template v-if="panoptic.isConnected">
                    <div class="mt-5 plugin-preview ">
                        <h5 class="text-center">
                            Plugins
                            <span class="sb bi bi-plus" style="position: relative; top:1px"
                                @click="showPluginForm = true"></span>
                        </h5>
                        <div v-if="!hasPanopticMlPlugin" class="text-center">
                            <span class="bb ms-1 me-1" @click="loadDefaultPlugin">
                                <i class="bi bi-lightbulb"></i>
                                {{ $t('main.home.plugins.install_panoptic_ml') }}
                            </span>
                        </div>
                    </div>
                    <div class="flex-grow-1 plugin-preview" style="overflow-y: auto;">
                        <PluginForm v-if="showPluginForm" @cancel="showPluginForm = false" ref="pluginFormElem" />
                        <div v-else>
                            <div v-for="plugin in panoptic.plugins" style="display: inline-block;">
                                <PluginOptionsDropdown :plugin="plugin"></PluginOptionsDropdown>
                            </div>
                        </div>
                    </div>
                    </template>
                    <!-- remplace la liste des plugins hors connexion: le logo garde sa place -->
                    <div v-else class="flex-grow-1"></div>
                </div>
                <div v-if="panoptic.isConnected" class="user-section">
                    <UserSelector />
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.dimmed-2 {
    color: rgb(90, 90, 90)
}

.ui-showcase-link {
    margin-top: 8px;
    font-size: 12px;
}

.ui-showcase-link a {
    color: var(--text-tertiary);
}

.ui-showcase-link a:hover {
    color: var(--primary);
}

.nowrap {
    white-space: nowrap;
}

.window2 {
    width: 100vw;
    height: 100vh;
}

.project-menu {
    height: 100%;
    width: 350px;
    padding: 25px;
    padding-right: 0px;
    background-color: rgb(246, 246, 247);
    color: rgb(45, 45, 45);
    border-right: 1px solid var(--border-color);
    overflow-y: scroll;
}

.project {
    padding: 10px;
    cursor: pointer;
}

.project:hover {
    background-color: rgb(232, 232, 255);
    border-radius: 10px;
}


.main-menu {
    flex: 1;
    min-height: 0;
    /* background-color: white; */
    text-align: center;
    padding: 15px;
}

.project-option {
    width: 20px;
    margin: 0 15px;
    text-align: center;
    cursor: pointer;
}

.icon {
    font-size: 100px;
    line-height: 100px;
    margin-top: 50px;
}

.create-menu {
    /* background-color: green; */
    width: 500px;
    margin: auto;
}

.plugin-preview {
    /* position: absolute; */
    text-align: left;
    font-size: 15px;
    color: rgb(87, 87, 87);
    /* height: 100%; */
    width: 500px;
    margin: auto;
}

.add-btn {
    padding: 4px;
    font-size: 15px;
    color: rgb(50, 50, 50);
}

.user-section {
    flex-shrink: 0;
    width: 500px;
    margin: 0 auto;
    border-top: 1px solid var(--border-color);
}

.project-empty {
    padding: 10px;
    font-size: 13px;
}

.missing-project .project {
    cursor: default;
    color: rgb(150, 150, 150);
}

.closing-line {
    font-size: 12px;
    color: var(--text-secondary);
}

.closing-line .spinner-border {
    width: 10px;
    height: 10px;
    border-width: 2px;
}
</style>
