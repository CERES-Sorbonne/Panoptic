"""What the application refuses, on top of the `WriteError` of each database."""


class NotFoundError(LookupError):
    """Something named by its id does not exist."""

    def __init__(self, what: str, ids):
        self.what = what
        self.ids = list(ids)
        shown = ', '.join(map(str, self.ids[:10])) + (', …' if len(self.ids) > 10 else '')
        super().__init__(f'{what} not found: {shown}')


class BusyError(RuntimeError):
    """Refused now, not for good: something else is writing, or a maintenance is running."""
