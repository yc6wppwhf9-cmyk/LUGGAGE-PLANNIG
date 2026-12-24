class UserError(Exception):
    """A problem the user can fix (bad file, not enough stock...). Returned as HTTP 400."""


class Conflict(Exception):
    """The request contradicts an earlier one (a reused reference). Returned as HTTP 409."""


class Forbidden(Exception):
    """Signed in, but not allowed to change this. Returned as HTTP 403."""


class NotFound(Exception):
    """Returned as HTTP 404."""
