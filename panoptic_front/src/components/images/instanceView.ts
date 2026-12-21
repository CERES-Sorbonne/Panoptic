/**
 * How a view draws an instance that has several images: its cover alone ('single') or a mosaic
 * of them. A view panel provides it from its ViewState (`instanceView`); where nothing provides
 * it (modals, side panels) an instance shows its cover.
 */
import type { InjectionKey } from 'vue'
import type { CardView } from '@/core/group/types'

export const DEFAULT_INSTANCE_VIEW: CardView = 'mosaic'

// Images fill their box (cropped, centred) instead of fitting whole inside it. Provided by a
// view panel from its ViewState (`imageCover`); default off.
export const imageCoverKey: InjectionKey<() => boolean> = Symbol('imageCover')

export const instanceViewKey: InjectionKey<() => CardView> = Symbol('instanceView')
