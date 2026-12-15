import { onMounted, onUnmounted, shallowRef, type Ref, watch, ref } from 'vue'
import { MapRenderer } from './MapRenderer'
import { useDataStore } from '@/data/stores/dataStore'
import { useRowColumnStore } from '@/data/composables/useRows'

/**
 * Controller Composable for the MapRenderer.
 * * @param containerRef - The HTML element reference where the canvas will be mounted.
 * @returns { map } - The reactive reference to the MapRenderer instance.
 */
export function useMapRenderer(containerRef: Ref<HTMLElement | null>) {
    const map = shallowRef<MapRenderer | null>(null)
    const hoverInstanceId = ref(null)
    const store = useDataStore()
    // rows of the view's level: a hovered point resolves to one of them
    const rows = useRowColumnStore()

    onMounted(() => {
        if (!containerRef.value) {
            console.error("MapRenderer: Container ref is null on mount.")
            return
        }

        console.log('Initializing MapRenderer...')
        // Initialize the engine with the DOM element
        map.value = new MapRenderer(containerRef.value, store.baseImgUrl)
        map.value.rows = rows
        map.value.onHover.addListener((v) => hoverInstanceId.value = v)
        
        // Start the animation loop
        map.value.animate()
    })

    onUnmounted(() => {
        if (map.value) {
            console.log('Disposing MapRenderer...')
            map.value.dispose()
            map.value = null
        }
    })

    return {
        map,
        hoverInstanceId
    }
}