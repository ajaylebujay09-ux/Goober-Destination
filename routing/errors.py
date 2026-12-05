"""Shared error type for all routing services."""


class RoutingError(RuntimeError):
    """A routing or geocoding service failed (network, bad reply, not found)."""
