import type { FileRows } from '../api/projectApi'

/**
 * The files of a project: where each content is. A content can have several files, or none. Its
 * name, folder and path are those of its first file; a folder filter looks at all of them.
 */
export class FileTable {
    private slotOf = new Map<number, number>()
    private folders: number[] = []
    private contents: number[] = []
    private names: string[] = []
    private created: (number | null)[] = []
    private dead: boolean[] = []
    // content id -> its slots, in the order the files came. Built when first read.
    private byContent: Map<number, number[]> | null = null

    clear() {
        this.slotOf.clear()
        this.folders = []; this.contents = []; this.names = []; this.created = []; this.dead = []
        this.byContent = null
    }

    /** Add files, or replace the ones already there. Returns the contents they are, and were, of. */
    set(rows: FileRows): Set<number> {
        const touched = new Set<number>()
        for (let i = 0; i < rows.ids.length; i++) {
            let s = this.slotOf.get(rows.ids[i])
            if (s === undefined) {
                s = this.contents.length
                this.slotOf.set(rows.ids[i], s)
            } else touched.add(this.contents[s])
            this.folders[s] = rows.folderIds[i]
            this.contents[s] = rows.contentIds[i]
            this.names[s] = rows.names[i]
            this.created[s] = rows.createdAt[i]
            this.dead[s] = false
            touched.add(rows.contentIds[i])
        }
        this.byContent = null
        return touched
    }

    /** Remove files. Returns the contents they were of. */
    remove(ids: number[]): Set<number> {
        const touched = new Set<number>()
        for (const id of ids) {
            const s = this.slotOf.get(id)
            if (s === undefined || this.dead[s]) continue
            this.dead[s] = true
            touched.add(this.contents[s])
        }
        if (touched.size) this.byContent = null
        return touched
    }

    private slots(contentId: number): number[] {
        if (!this.byContent) {
            this.byContent = new Map()
            for (let s = 0; s < this.contents.length; s++) {
                if (this.dead[s]) continue
                const list = this.byContent.get(this.contents[s])
                if (list) list.push(s)
                else this.byContent.set(this.contents[s], [s])
            }
        }
        return this.byContent.get(contentId) ?? []
    }

    foldersOf(contentId: number): number[] {
        return this.slots(contentId).map(s => this.folders[s])
    }

    /** Every file of a content, the first one first. */
    filesOf(contentId: number): { folderId: number, name: string, createdAt: number | null }[] {
        return this.slots(contentId).map(s => this.at(s))
    }

    firstOf(contentId: number): { folderId: number, name: string, createdAt: number | null } | null {
        const s = this.slots(contentId)[0]
        return s === undefined ? null : this.at(s)
    }

    private at(s: number) {
        return { folderId: this.folders[s], name: this.names[s], createdAt: this.created[s] }
    }
}
