"""Errors of the writes to data.db."""


class WriteError(ValueError):
    """A refused write. Nothing is written."""


class ConflictError(WriteError):
    """The result would break the structure: two rows on one unique key."""


class ContentHashTaken(WriteError):
    """A content cannot be created: another one, `holder_id`, has this hash.

    Happens when two callers register the same new hash; the first commit wins."""

    def __init__(self, content_hash: bytes, holder_id: int):
        self.hash = bytes(content_hash)
        self.holder_id = holder_id
        super().__init__(f"content hash {self.hash.hex()} is held by content {holder_id}")
