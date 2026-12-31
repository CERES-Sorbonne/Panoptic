import { TagIndex } from "./tag"
import { DateUnit } from "./ui"

export interface Property {
    id: number
    name: string
    type: PropertyType
    mode: PropertyMode
    // Set on the fields (below) and on the built-in properties of the project (width, height...).
    systemKey?: string
    // Who writes it when users cannot: 'system' or a plugin. Null for a property of the users.
    writer?: string | null
    propertyGroupId?: number
    tagListId?: number | null
    tags?: TagIndex
}

// Single edit gate: a field, or a property with a writer. The backend refuses writes to these.
export function isReadonly(property: Property): boolean {
    return Boolean(property.systemKey) || Boolean(property.writer)
}

/**
 * The fields of a row, shown and used like properties: what the project stores about the rows
 * themselves (their id, the hash of an image, where its first file is). They are made here and
 * have no property in the project, so their negative ids are never sent to the backend.
 */
export enum FieldId {
    id = -1,
    hash = -2,
    folder = -4,
    name = -5,
    path = -6,
    createdAt = -7,
    // how many images an instance has (instance rows only)
    imageCount = -20,
}

export function isField(propertyId: number): boolean {
    return propertyId in FieldId
}

export type PropertyIndex = { [propertyId: number]: Property }

export type PropertyGroupIndex = { [groupId: number]: PropertyGroup }

export enum PropertyType {
    multi_tags = "multi_tags",
    tag = "tag",
    string = "text",
    number = "number",
    date = "date",
    color = "color",
    url = "url",


    checkbox = "checkbox",
    path = "path",
    image_link = "image_link",
    // types of fields only
    _hash = "hash",
    _folders = "folder",
    _id = "id",
}

// What holds the values: the instances, or the contents (the images) and subcontents.
export enum PropertyMode {
    content = 'content',
    instance = 'instance'
}

/** The fields, as properties. */
export const FIELDS: readonly Property[] = [
    { id: FieldId.id, name: 'id', type: PropertyType._id, mode: PropertyMode.content, systemKey: 'id' },
    { id: FieldId.hash, name: 'hash', type: PropertyType._hash, mode: PropertyMode.content, systemKey: 'hash' },
    { id: FieldId.name, name: 'name', type: PropertyType.string, mode: PropertyMode.content, systemKey: 'name' },
    { id: FieldId.folder, name: 'folder', type: PropertyType._folders, mode: PropertyMode.content, systemKey: 'folder' },
    { id: FieldId.path, name: 'path', type: PropertyType.path, mode: PropertyMode.content, systemKey: 'path' },
    { id: FieldId.createdAt, name: 'created_at', type: PropertyType.date, mode: PropertyMode.content, systemKey: 'created_at' },
    { id: FieldId.imageCount, name: 'image_count', type: PropertyType.number, mode: PropertyMode.instance, systemKey: 'image_count' },
]

export interface PropertyValue {
    propertyId: number
    value: any

    // ui only
    valueEnd?: any // allow to specidy an interval [value, valueEnd] in special cases like date grouping
    unit?: DateUnit
}

/** Cells of one property. `ids` are instances or contents, as the mode of the property says. */
export interface PropertyValues {
    propertyId: number
    ids: number[]
    values: any[]
}

export interface PropertyOption {
    size: number
}

export interface PropertyGroup {
    id: number,
    name: string
}

export interface PropertyGroupNode {
    groupId: number
    propertyIds: number[]
}

export interface PropertyGroupOrder {
    groups: { [groupId: number]: number }
    properties: { [propertyId: number]: number }
}

export enum PropertyGroupId {
    DEFAULT = -1,
    METADATA = -2
}
