/**
 * How a view draws an instance that has several images: its cover alone ('single') or a mosaic
 * of them. A view panel provides it from its ViewState (`instanceView`); where nothing provides
 * it (modals, side panels) an instance shows its cover.
 */
import type { InjectionKey } from 'vue'
import type { CardView } from '@/core/group/types'

export const DEFAULT_INSTANCE_VIEW: CardView = 'mosaic'

export const instanceViewKey: InjectionKey<() => CardView> = Symbol('instanceView')
