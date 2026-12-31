<script setup lang="ts">
import { ModalId } from '@/data/models';
import { ref } from 'vue';
import PageWindow from '../utils/PageWindow.vue';
import Modal2 from './Modal2.vue';
import VectorSettings from '../settings/VectorSettings.vue';
import PluginSettingsWindow from '../settings/PluginSettingsWindow.vue';
import ImageSettings from '../settings/ImageSettings.vue';
import DataSettings from '../settings/DataSettings.vue';

enum PAGE {
    Images = 'images',
    Vectors = 'vectors',
    Plugins = 'plugins',
    Data = 'data',
}

const options = ref(Object.values(PAGE))
const selectedPage = ref('')

// The browser may have kept images at a lower size than the ones made since.
function clearImageCache() {
    caches.keys().then(keys => Promise.all(keys.map(key => caches.delete(key))))
}
</script>

<template>
    <Modal2 :id="ModalId.SETTINGS" @show="clearImageCache">
        <template #title>{{ $t('modals.settings.title') }}</template>
        <template #content>
            <div class="h-100 overflow-hidden">
                <PageWindow :options="options" v-model:page="selectedPage" lang-key="modals.settings">
                    <template #default="{ page }">
                        <div v-if="page == ''" class="h-100 w-100">
                            <div class="d-flex flex-wrap h-100 justify-content-center">
                                <div class="bb align-self-center m-4" style="width: 120px;"
                                    @click="selectedPage = PAGE.Images">
                                    <div class="border rounded p-2 text-center">
                                        <div><i class="bi bi-images" style="font-size: 50px;" /></div>
                                        <div>{{$t('modals.settings.images')}}</div>
                                    </div>
                                </div>

                                <div class="bb align-self-center m-4" style="width: 120px;"
                                    @click="selectedPage = PAGE.Vectors">
                                    <div class="border rounded p-2 text-center">
                                        <div><i class="bi bi-arrow-left-right" style="font-size: 50px;" /></div>
                                        <div>{{$t('modals.settings.vectors')}}</div>
                                    </div>
                                </div>

                                <div class="bb align-self-center m-4" style="width: 120px;"
                                    @click="selectedPage = PAGE.Plugins">
                                    <div class="border rounded p-2 text-center">
                                        <div><i class="bi bi-boxes" style="font-size: 50px;" /></div>
                                        <div>{{$t('modals.settings.plugins')}}</div>
                                    </div>
                                </div>

                                <div class="bb align-self-center m-4" style="width: 120px;"
                                    @click="selectedPage = PAGE.Data">
                                    <div class="border rounded p-2 text-center">
                                        <div><i class="bi bi-clock-history" style="font-size: 50px;" /></div>
                                        <div>{{$t('modals.settings.data')}}</div>
                                    </div>
                                </div>
                            </div>
                        </div>
                        <ImageSettings v-if="page == PAGE.Images" />
                        <VectorSettings v-if="page == PAGE.Vectors" />
                        <PluginSettingsWindow v-if="page == PAGE.Plugins" />
                        <DataSettings v-if="page == PAGE.Data" />
                    </template>
                </PageWindow>
            </div>
        </template>
    </Modal2>
</template>

<style scoped></style>