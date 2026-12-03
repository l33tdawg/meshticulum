"""Payload-free transport failures suitable for bounded status records."""


class TransportError(ValueError):
    """A transport contract or message was refused."""


class TransportStateError(TransportError):
    """The requested operation is invalid for the current transport state."""


def require(value, code):
    if not value:
        raise TransportError(code)
