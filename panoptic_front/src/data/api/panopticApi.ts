/**
 * The routes of the application: users, projects, plugins, files of the computer (backend
 * `notes/routes_reference.md`).
 */

import axios from 'axios'
import { DirInfo, FileInfo, PluginAddPayload, Notif, NotifType, ApiRequestDescription, ProjectRef, User, PluginKey } from '../models'
import { usePanopticStore } from '../stores/panopticStore'
import { keysToCamel, keysToSnake } from '@/utils/utils'

export const SERVER_PREFIX = (import.meta as any).env.VITE_API_ROUTE

// The error of the backend for a project folder known at another place.
const PROJECT_KNOWN = 'ProjectKnownError'

export const panopticApi = axios.create({
    baseURL: SERVER_PREFIX,
});

panopticApi.interceptors.request.use(config => {
    const panoptic = usePanopticStore()
    if (panoptic.connectionState?.connectionId) {
        config.params = config.params || {};
        config.params.connection_id = panoptic.connectionState?.connectionId;
    }
    return config
})

panopticApi.interceptors.response.use(response => response, (error) => {
    if (error.config.expectedError && error.config.expectedError === error.response?.data?.name) return Promise.reject(error)
    const panoptic = usePanopticStore()

    const baseURL: string = error.config.baseURL
    const method = error.config.method
    const url = error.config.url
    const data = error.config.data
    const traceback = error.response?.data?.traceback
    const message = error.response?.data?.message
    const errorName = error.response?.data?.name

    const req: ApiRequestDescription = {
        method, baseURL, url, data
    }

    const notif: Notif = { type: NotifType.ERROR, name: 'BackendError: ' + errorName, message: message, request: req, unexpected: true, traceback: traceback }
    panoptic.notify(notif)
    return Promise.reject(error)
})

export async function apiGetFilesystemInfo() {
    let res = await panopticApi.get('/filesystem/info')
    return res.data as { partitions: DirInfo[], fast: DirInfo[], restricted: boolean }
}

export async function apiGetFilesystemLs(path: string) {
    let res = await panopticApi.get('/filesystem/ls' + '/' + path)
    return res.data as { directories: DirInfo[], images: [], files?: FileInfo[] }
}

export async function apiGetFilesystemCount(path: string) {
    let res = await panopticApi.get('/filesystem/count' + '/' + path)
    return res.data as { path: string, count: number }
}


// Per-user key/value store of the panoptic server, available without an open project.
export async function apiGetUserData(key: string) {
    const res = await panopticApi.get('/user_data/' + key)
    return res.data
}

export async function apiSetUserData(key: string, data: any) {
    await panopticApi.post('/user_data', { key, data })
}

export async function apiGetProjects() {
    const res = await panopticApi.get('/projects')
    return keysToCamel(res.data) as ProjectRef[]
}

export async function apiGetUsers() {
    const res = await panopticApi.get('/users')
    return keysToCamel(res.data) as User[]
}

export async function apiCreateUser(name: string) {
    const res = await panopticApi.post('/users', { name })
    return keysToCamel(res.data) as User
}

export async function apiDeleteUser(userId: string) {
    await panopticApi.delete(`/users/${userId}`)
}

export async function apiConnectUser(userId: string) {
    await panopticApi.post('/connect_user', { user_id: userId })
}

export async function apiDisconnectUser() {
    await panopticApi.post('/disconnect_user')
}

export async function apiGetPlugins() {
    const res = await panopticApi.get('/plugins')
    return res.data as PluginKey[]
}

export async function apiLoadProject(projectId: string) {
    await panopticApi.post('/load', { id: projectId })
}

export async function apiCloseProject(projectId: string) {
    await panopticApi.post('/close', { id: projectId })
}

export async function apiDeleteProject(projectId: string, deleteFiles: boolean) {
    await panopticApi.post('/delete_project', { id: projectId, delete_files: deleteFiles })
}

export async function apiUpdateProject(project: ProjectRef) {
    await panopticApi.post('/update_project', { id: project.id, name: project.name, excluded_plugins: project.excludedPlugins })
}

/** Create a project and open it. */
export async function apiCreateProject(name: string, folder: string) {
    await panopticApi.post('/create_project', { name, folder })
}

/** Add a project folder and open it. False: it is known at another place, `moved` says it is here now. */
export async function apiImportProject(folder: string, moved = false): Promise<boolean> {
    try {
        await panopticApi.post('/import_project', { folder, moved }, { expectedError: PROJECT_KNOWN } as any)
        return true
    } catch (e: any) {
        if (e?.response?.data?.name === PROJECT_KNOWN) return false
        throw e
    }
}

export async function apiAddPlugin(payload: PluginAddPayload) {
    await panopticApi.post('/plugins', payload)
}

export async function apiDelPlugin(name: string) {
    await panopticApi.delete('/plugins/' + encodeURIComponent(name))
}

export async function apiUpdatePlugin(name: string) {
    let res = await panopticApi.post('/plugin/update', { name })
    return keysToCamel(res.data) as { restartRequired: boolean, cudaTorchBlocked: string | null }
}

export async function apiGetVersion() {
    const res = await panopticApi.get('/version')
    return res.data
}

export async function apiGetPackagesInfo() {
    const res = await panopticApi.get('/packages')
    return res.data
}
