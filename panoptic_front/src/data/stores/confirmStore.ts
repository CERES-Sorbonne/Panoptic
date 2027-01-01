import { defineStore } from 'pinia'
import { computed, shallowRef } from 'vue'

export type ConfirmVariant = 'default' | 'danger' | 'warning'

export interface ConfirmCheckboxOption {
    label: string
    hint?: string
    checked?: boolean
    disabled?: boolean
}

export interface ConfirmInputOption {
    label?: string
    placeholder?: string
    value?: string
    hint?: string
    required?: boolean
    multiline?: boolean
}

/**
 * Ask the user to confirm an action (and optionally a checkbox / a text detail).
 * The dialog is rendered once by ConfirmHost in App.vue. Example:
 *
 *   const res = await askConfirm({
 *       message: 'Delete this project?', subject: name, variant: 'danger',
 *       checkbox: { label: 'Also delete the files on disk' },
 *   })
 *   if (res.confirmed) await apiDeleteProject(id, res.checked)
 */
export interface ConfirmTagHighlight {
    id?: number
    name: string
    color?: number
}

export interface ConfirmOptions {
    message?: string
    /** The item being acted on: a name, a path, a URL… shown in a quiet context box. */
    subject?: string
    /** Icon for the subject box, a bootstrap-icons name. */
    subjectIcon?: string
    /** Extra explanation under the message. */
    details?: string | string[]
    variant?: ConfirmVariant
    /** A bootstrap-icons name. Defaults to a variant-appropriate icon. */
    icon?: string
    confirmLabel?: string
    cancelLabel?: string
    /** Optional extra question (a checkbox). */
    checkbox?: ConfirmCheckboxOption
    /** Optional extra field (text or textarea). */
    input?: ConfirmInputOption
    /** A substring of the message to render in monospace (e.g. a name). */
    highlight?: string
    /** A substring of the message to render as a coloured tag badge. */
    highlightTag?: ConfirmTagHighlight
    /** A substring of the message to render in the danger/accent colour. */
    emphasis?: string
}

export interface ConfirmResult {
    confirmed: boolean
    checked: boolean
    value: string
}

interface ConfirmRequest extends ConfirmOptions {
    id: number
    resolve: (result: ConfirmResult) => void
}

export const useConfirmStore = defineStore('confirmStore', () => {
    // Requests wait in order: a second question never replaces the one on screen.
    const requests = shallowRef<ConfirmRequest[]>([])
    const current = computed(() => requests.value[0] ?? null)
    let nextId = 0

    function ask(options: ConfirmOptions): Promise<ConfirmResult> {
        return new Promise(resolve => {
            requests.value = [...requests.value, { ...options, id: ++nextId, resolve }]
        })
    }

    function settle(result: ConfirmResult) {
        const head = requests.value[0]
        if (!head) return
        requests.value = requests.value.slice(1)
        head.resolve(result)
    }

    return { current, ask, settle }
})

/** Ask for confirmation and receive the whole answer (confirm flag + extra field values). */
export function askConfirm(options: ConfirmOptions): Promise<ConfirmResult> {
    return useConfirmStore().ask(options)
}

/** Ask for confirmation and receive only whether the user confirmed. */
export async function confirmDialog(options: ConfirmOptions): Promise<boolean> {
    const result = await askConfirm(options)
    return result.confirmed
}
