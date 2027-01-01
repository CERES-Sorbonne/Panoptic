import { FileSource, Folder } from "@/data/models"
import { useDataStore } from "@/data/stores/dataStore"

export function getFolderAndParents(folder: Folder) {
    const data = useDataStore()
    const res = []
    let current = folder
    while (current) {
        res.push(current.id)
        current = data.folders[current.parent]
    }
    return res
}

export function getFolderChildren(folderId: number) {
    const data = useDataStore()
    let res: Folder[] = []
    const recursive = (fId: number) => {
        const children = data.folders[fId]?.children
        if (!children?.length) return
        res.push(...children)
        children.forEach(c => recursive(c.id))
    }
    recursive(folderId)
    return res
}

/**
 * What tells a source from the others: its name, and where it is. `place` is the parent path of a local
 * folder, whose last part is already the name, and the address of a IIIF source.
 */
export function sourcePlace(source: Pick<FileSource, 'dtype' | 'name' | 'rootUrl'>): { name: string, place: string } {
    const root = source.rootUrl ?? ''
    if (source.dtype === 'iiif') {
        const address = root.replace(/^https?:\/\//, '')
        // one without a title is named after its address by the backend: the host is enough
        return { name: source.name && source.name !== root ? source.name : address.split('/')[0], place: address }
    }
    const cut = Math.max(root.lastIndexOf('/'), root.lastIndexOf('\\'))   // a path of Windows too
    const last = root.slice(cut + 1)
    const name = source.name || last || root
    return { name, place: name === last ? root.slice(0, cut) || root.slice(0, cut + 1) : root }
}
