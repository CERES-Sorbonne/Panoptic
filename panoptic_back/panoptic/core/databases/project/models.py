from typing import Any, Annotated, Optional

import msgspec
import numpy

from panoptic.core.databases.entity_schema import PrimaryKey

class ProjectConfig(msgspec.Struct, array_like=True):
    id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None


class ProjectFlags(msgspec.Struct, array_like=True):
    """Persistent project-level booleans/markers.

    One row per field in the `project_flags` key-value table. Flags say
    "something still has to be done to this project", so they survive restarts
    and are cleared by whatever does the work. Add a field here (with a default)
    to add a flag — `ensure_keys()` seeds it on the next open, old projects
    included.
    """
    #: some sha1s have no stored thumbnail: GenerateThumbnailsTask backfills
    #: them from the original files, then clears this. Set by the legacy
    #: migration, and by anything that leaves the media DB incomplete.
    thumbnails_dirty: bool = False
    #: an erase is under way: set before data.db erases, cleared once media.db and vectors.db
    #: dropped the erased contents. Still set at open (a stop in between), the project removes
    #: from both files every content data.db no longer holds.
    erase_pending: bool = False
    #: `compaction.clear_lost_tag_cells` ran on data.db (once per project, at open).
    tag_cells_checked: bool = False


class TabData(msgspec.Struct, array_like=True):
    id: Annotated[str, PrimaryKey]
    user_id: str

    state: Any
    selection: Optional[Any]

class UserDefaults(msgspec.Struct, array_like=True):
    user_id: Annotated[str, PrimaryKey]
    key: Annotated[str, PrimaryKey]
    data: Any

