# Panoptic — Full Data Flow

> The backend parts (routes, events, writes) describe the backend as it is on the branch `rust`.
> The frontend does not follow these routes yet: its parts name its stores as they are today.

A visualization of how data moves through Panoptic, in every direction: from files on
disk → backend databases → HTTP/WebSocket → frontend stores → the view pipeline → the UI,
and back again on every edit. Diagrams are Mermaid (render in GitHub / VS Code / most
markdown viewers).

---

## 1. System overview

```mermaid
flowchart LR
    subgraph DISK["🗄️ Filesystem (per project folder)"]
        IMG["Original images<br/>(jpg/png/…)"]
        ATLASPNG["atlas/*.png<br/>(thumbnail sheets)"]
        PLG["plugins/ dir"]
    end

    subgraph DBS["SQLite databases"]
        GLOBAL[("panoptic.db<br/>projects · plugins · users")]
        PROJ[("project.db<br/>config · id-allocators<br/>tabs · UI state")]
        DATA[("data.db<br/>properties · tags · instances<br/>files · folders · values<br/>+ commit log + sequence")]
        MEDIA[("media.db<br/>thumbnails (blobs) · vectors<br/>atlases · maps · image_types")]
    end

    subgraph BACK["🐍 Backend — FastAPI + Socket.IO (ASGI, uvicorn)"]
        PAN["Panoptic<br/>(loaded projects registry)"]
        PROJECT["Project<br/>(read/write facade)"]
        READER["DataReader / DataWriter"]
        MEDIADB["MediaDB"]
        TASKS["TaskManager<br/>(worker thread + multiprocess)"]
        WATCH["DataFollower<br/>(data.db change check)"]
        SERVER["PanopticServer<br/>(socket events + broadcasts)"]
        ROUTES["REST routes<br/>panoptic_router / project_router"]
        PLUGINS["Plugins<br/>(via PluginProjectInterface)"]
    end

    subgraph FRONT["🖥️ Frontend — Vue 3 + Pinia"]
        SOCK["socketStore"]
        APISTORES["panoptic / project / data stores"]
        COL["columnStore<br/>(typed-array columnar engine)"]
        INST["instanceStore · mediaStore · tabStore"]
        PIPE["TabManager → CollectionManager<br/>Filter → Sort → Group"]
        UI["Views: tree · grid · map · graph"]
    end

    IMG --> READER
    ATLASPNG --> ROUTES
    PLG --> PLUGINS

    GLOBAL <--> PAN
    PROJ <--> PROJECT
    DATA <--> READER
    MEDIA <--> MEDIADB

    PAN --> PROJECT
    PROJECT --> READER
    PROJECT --> MEDIADB
    PROJECT --> TASKS
    TASKS --> PROJECT
    PLUGINS --> READER
    PLUGINS --> MEDIADB
    PLUGINS --> TASKS

    READER --> WATCH
    WATCH -- subscribe --> SERVER
    TASKS -- on_update --> SERVER
    WATCH -- seq++ --> SERVER

    ROUTES <-->|HTTP REST + NDJSON streams| APISTORES
    SERVER <-->|WebSocket events| SOCK
    PROJECT --> ROUTES

    SOCK --> APISTORES
    APISTORES --> COL
    APISTORES --> INST
    COL --> PIPE
    PIPE --> UI
    UI -->|user edits| APISTORES
```

**Four data stores per project** (plus one global registry):

| Store | Owner | Holds |
|-------|-------|-------|
| `panoptic.db` (global, `~/.panoptic/`) | `PanopticDB` | project registry, installed plugins, users |
| `project.db` | `ProjectDB` | project config/id, **ID allocators**, tabs, per-user UI state |
| `data.db` | `DataReader` / `DataWriter` | properties, tags, instances, files, folders, file_sources, **all property values**, the **commit log**, and the monotonic **sequence** |
| `media.db` | `MediaDB` | thumbnail **blobs**, vectors, atlases, maps, image_types |
| filesystem | — | original images, `atlas/*.png` sheets, plugin code |

---

## 2. Ingestion — files → databases (write-in)

How raw image files on disk become queryable instances + thumbnails.

```mermaid
flowchart TD
    U["User: add folder / IIIF URL"] -->|POST /jobs<br/>import.folder · import.iiif| R["job_routes"]
    R --> P["ActionPanel → CoreActions"]
    P --> TM["TaskManager.add_task(ImportSourceTask)"]

    subgraph WORKER["TaskManager worker thread"]
        SCAN["_scan: walk filesystem"]
        MP["multiprocess pool<br/>_process_one: read bytes →<br/>sha1 hash + PIL resize per image_type"]
        WB["_write_batch"]
    end

    TM --> SCAN --> MP --> WB
    WB -->|sources, folders, files<br/>one undoable group| DATA[("data.db<br/>(seq++)")]
    WB -->|thumbnail blobs<br/>upsert_images| MEDIA[("media.db")]
    WB -.->|on_instance_import| PLG["Plugins<br/>(e.g. compute vectors)"]
    PLG -->|vectors| MEDIA

    TM -->|on_last| ATLAS["GenerateAtlasTask"]
    ATLAS -->|resize cells → sheet PNGs| FS["atlas/*.png"]
    ATLAS -->|ImageAtlas row| MEDIA

    DATA -. seq++ .-> BROADCAST["PanopticServer<br/>→ socket changed (data)"]
    TM -. progress .-> TASKEV["PanopticServer<br/>→ socket jobs / changed (media)"]
```

Key points:
- **A content is a picture, known by its hash** (`sha1` in the API). A `File` (a place on
  disk) points to one content; an `Instance` holds an ordered list of contents. Values are
  kept per instance or per content (subcontents included); files take no values. The rules
  are in `opti/datadb/`.
- Structural writes (`files`, `folders`, `instances`) are commits like values: undoable, an
  import is one group of commits, and a delete is a dead row that undo brings back.
- Everything long is a job (`POST /jobs`). Progress and completion reach the clients with the
  `jobs` event, and `changed` (store `media`) once the atlas is rebuilt.

---

## 3. Initial project load — backend → frontend

What happens when a project is opened, filling the in-memory columnar engine.

```mermaid
sequenceDiagram
    participant UI as Frontend (Vue)
    participant SOCK as socketStore
    participant SRV as PanopticServer
    participant DATA as dataStore
    participant COL as columnStore
    participant API as REST routes
    participant DB as data.db

    UI->>SOCK: socket.io connect (connection_id)
    SOCK->>SRV: connect
    SRV-->>SOCK: connection_state {user, connected_project}<br/>(the session: a client that comes back is where it was)

    UI->>API: POST /load  (load_project)
    SRV-->>SOCK: connection_state {connectedProject}

    Note over DATA: dataStore.init()
    DATA->>API: GET /state
    API->>DB: properties, groups, tags, folders,<br/>file_sources, sequence
    API-->>DATA: lightweight structural payload
    DATA->>COL: init(idProp, sha1Prop, fileIdProp)

    COL->>API: GET /rows/{level}  (NDJSON stream)
    API->>DB: levels.rows_base_lines (batched)
    API-->>COL: {ids, parents, hashes, …} batches
    Note over COL: build slotMap + typed arrays<br/>(Int32Array / string[])

    Note over COL: property columns are LAZY —
    COL->>API: GET /rows/{level}/column/{propId}  (NDJSON)
    API->>DB: stream values for that property
    API-->>COL: columnar batches → writeSlot()
```

- `/state` returns only **structure** (sources, folders, properties, groups, tags) and the
  sequence — fast even on huge projects.
- `/rows/{level}` streams the **rows** of a level (`instance`, `file`, `subimage`) as NDJSON,
  building `columnStore.slotMap` (instanceId → slot index) and parallel typed arrays.
- **Value columns are loaded on demand**: `columnStore.requireFullColumn(propId)` streams
  `/rows/{level}/column/{propId}` only when a property is filtered/sorted/grouped/displayed.
- `lastSequence` is captured here — it's the cursor for all future delta syncs.

---

## 4. Real-time sync — an edit propagates to every client

The core loop. Every write bumps a sequence; clients pull just the delta since their cursor.

```mermaid
sequenceDiagram
    participant A as Client A (editor)
    participant API as REST routes
    participant PRJ as Project
    participant DW as DataWriter
    participant DB as data.db
    participant SRV as PanopticServer
    participant B as Client B (+ A)

    A->>API: POST /commit  (any change: rows, values, merge, deletes)
    API->>PRJ: project.commit(payload, author)
    PRJ->>DW: UserCommit: check every rule + write rows + log
    DW->>DB: one transaction (sequence = seq++), all or nothing
    API-->>A: {commit_id, sequence, ids: placeholder → real id}
    PRJ-->>SRV: follower.check() → DataChange
    Note over SRV: last sequence + erasure row (1 snapshot)
    SRV-->>B: socket "changed" {project_id, store: data, sequence, reset, rewritten}

    Note over A: optimistic local write<br/>applyValuesToColumnStore()

    B->>API: GET /delta?since=lastSequence&level=…<br/>(+ property_id of the loaded columns)
    API->>DB: state.delta(since) — changed rows only
    API-->>B: {structure rows, deleted ids,<br/>levels: rows, deleted, values}
    Note over B: dataStore.applyDelta →<br/>columnStore.updateFromLoadResult +<br/>instanceStore + mark dirty
    Note over B: onChange → CollectionManager.setDirty →<br/>re-filter/sort/group
```

One change detector feeds the `changed` event of the store `data`: the project's `DataFollower`.
- Every in-process data.db write calls `follower.check()` once its connection closed.
- A follower thread also checks every second: it catches writes made by other processes.
- `sequence` is the last sequence handed out; `reset`: an erase or a replaced file means the
  client reloads; `rewritten`: an erase rewrote the history.

What a client does with a delta, in this order (reference: `Replica.apply` in
`panoptic_back/test/live/live_client.py`):
- drop the `deleted` rows; a deleted row takes its values with it, a deleted property its columns;
- set the rows and the cells sent (null: an empty cell);
- read the columns of a property it did not have (new, or back after an undo);
- `{"reset": true}`: load again.

The server sends every row and cell that differs: a client works nothing else out, deletes and
merges included.

---

## 5. The view pipeline — columnStore → screen

How filtered/sorted/grouped results are computed without ever allocating Instance objects.

```mermaid
flowchart LR
    subgraph COL["columnStore (raw, non-reactive)"]
        SLOTS["slotMap + typed arrays<br/>+ deletedMask + selectionMasks[ns]"]
        CD["columnData[propId]<br/>numeric / bool / string / tag(CSR)"]
    end

    subgraph TAB["TabManager (per tab)"]
        TS["TabState: collections[] + views[]"]
        CM["CollectionManager<br/>(one per collectionId)"]
    end

    subgraph PIPE["Pipeline (operates on Int32Array of slots)"]
        F["FilterManager.filter()"]
        S["SortManager.sort()"]
        G["GroupManager.group()"]
    end

    VIEWS["Views<br/>tree · grid · map · graph"]

    SLOTS --> F
    CD --> F
    TS --> CM
    CM --> F --> S --> G --> VIEWS

    DSCHANGE["dataStore.onChange<br/>(dirty instances)"] -->|setDirty| CM
    STATEW["watch: filter/sort/group state"] -->|requestReload<br/>(coalesced, debounced)| CM
    COLREADY["watch: columnStore.isReady"] -->|update| CM
    VIEWS -->|select / edit| DSCHANGE
```

- A **`CollectionManager`** wires `Filter → Sort → Group`, all working on `Int32Array` slot
  indices — fast, allocation-free. Two views can **share** one collection (one computation)
  or **unbind** to diverge.
- Recompute is triggered by three reactive sources: data changes (`onChange`), config
  changes (deep `watch` on filter/sort/group state → debounced, coalesced to the most
  expensive pending kind), and column-load completion (`isReady`).
- Selection lives in `columnStore` as slot-indexed `Uint8Array` masks, one per **namespace**
  (`selectionMasks`, `'global'` by default), reached through a view's `GroupNavigator`. A
  per-namespace `selectionVersion` keeps the 1M-slot masks out of Vue reactivity while still
  letting templates re-render.

---

## 6. Image bytes & media serving

```mermaid
flowchart LR
    V["View / <img>"] -->|GET /image/by_size/{content_id}?size=N| IR["project_routes"]
    IR --> GB["Project.get_image_for_size(content_id, size)"]
    GB -->|pick smallest thumb ≥ N| MEDIA[("media.db blobs")]
    GB -. miss .-> RAW["/image/raw/{content_id}"]
    RAW --> RES["resolve_image_ref"]
    RES -->|local| FILE["original file on disk"]
    RES -->|iiif| PROXY["httpx proxy → remote IIIF host"]
    MAP["map view"] -->|GET /atlas/{id}<br/>/atlas_sheet/{id}/{n}| ATL["atlas/*.png"]
```

Thumbnails are served from `media.db` blobs by best-fit size; on a miss it falls back to the
original file, or proxies a remote **IIIF** URL (with a browser UA to dodge 403s), or the
largest cached thumbnail. Map/atlas views pull pre-rendered PNG sheets.

---

## 7. Channel summary — who talks how

```mermaid
flowchart TB
    subgraph HTTP["HTTP REST"]
        H1["/state · /delta · /rows/{level}/values"]
        H2["/commit · /undo · /redo · /history"]
        H3["/jobs · /panel · /uploads"]
        H4["/tabs · /ui_data · /image/* · /atlas/* · /maps"]
    end
    subgraph STREAM["HTTP NDJSON streams (fetch + ReadableStream)"]
        S1["/rows/{level}"]
        S2["/rows/{level}/column/{propId}"]
    end
    subgraph WS["Socket.IO (server → client push)"]
        W1["changed — a store has something new:<br/>data · vectors · media · plugins · settings<br/>projects · users"]
        W2["jobs · notifs"]
        W3["connection_state · project_progress"]
    end
```

| Concern | Channel | Direction |
|---------|---------|-----------|
| Bulk initial load | NDJSON streams | back → front |
| Per-property values (lazy) | NDJSON stream | back → front |
| Incremental sync | `changed` (WS) → `/delta` (HTTP) | back → front |
| Every data write | `POST /commit` | front → back |
| Live progress (jobs) | `jobs` (WS) | back → front |
| Project/user/plugin registry | REST + Socket.IO push | both |
| Image bytes | REST | back → front |

---

### Cross-references (code anchors)

- Backend compose / channels: `panoptic_back/panoptic/main.py`
- Socket events + broadcasts: `core/server/panoptic_server.py`
- REST surface: `routes/{data,job,project,panoptic}_routes.py`; who asks: `routes/deps.py`
- Read/write facade: `core/project/project.py`, `core/project/project_data.py`, `core/databases/datadb/{state,levels}.py`
- The write of a user and its rules: `panoptic_datadb/panoptic_datadb/user_commit.py`
- data.db change follower: `core/project/data_follower.py`
- Ingestion / atlas: `core/task/{import_source_task,generate_atlas_task,generate_thumbnails_task,task_manager}.py`
- Plugin sandbox: `core/plugin/plugin_interface.py`
- Frontend API: `src/data/api/projectApi.ts`
- Realtime client: `src/data/stores/socketStore.ts`
- Orchestrator: `src/data/stores/dataStore.ts`
- Columnar engine: `src/data/stores/columnStore.ts`
- View pipeline: `src/core/{TabManager,CollectionManager,FilterManager,SortManager,GroupManager}.ts`
```
