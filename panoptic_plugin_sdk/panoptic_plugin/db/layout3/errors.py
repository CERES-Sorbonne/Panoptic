# Copied from panoptic_back/panoptic/core/databases/layout3/errors.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Errors of the layout 3 writer, in their own module so the resolver can raise them too."""


class WriteError(ValueError):
    """A write refused before anything is written: unknown or dead entity, bad field, bad id."""


class ConflictError(WriteError):
    """A commit, undo or redo refused because its result would break the structure: a file in
    a dead folder, a folder under a dead parent or source, two rows on one unique key (a file
    location, a folder name, an instance key). Nothing is written."""
