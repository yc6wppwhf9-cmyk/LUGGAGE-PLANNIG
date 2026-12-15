class UserError(Exception):
    """A problem the user can fix (bad file, not enough stock...). Returned as HTTP 400."""


class NotFound(Exception):
    """Returned as HTTP 404."""
