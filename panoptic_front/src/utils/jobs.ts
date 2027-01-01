import { i18n } from '@/locales/i18n'

/** The step of a job in the language of the user. The backend sends its steps in English; those of
 *  plugins have no translation and are shown as they are. */
export function jobStepLabel(step: string): string {
    const key = `dropdown.tasks.steps.${step}`
    return i18n.global.te(key) ? i18n.global.t(key) : step
}
