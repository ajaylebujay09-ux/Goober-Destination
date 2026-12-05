"""Pick the routing service named in config.ROUTING_PROVIDER."""
from __future__ import annotations

import config
from routing import google_routes, osrm_routes

PROVIDERS = {"osrm": osrm_routes, "google": google_routes}

# Whether each service's times include live traffic (shown in the UI).
HAS_TRAFFIC = {"osrm": False, "google": True}


def get_route_fetcher(name: str | None = None):
    """Return the fetch_routes(origin, destination) function for a provider."""
    name = name or config.ROUTING_PROVIDER
    if name not in PROVIDERS:
        raise ValueError(f"Unknown routing provider {name!r}; use one of {list(PROVIDERS)}")
    return PROVIDERS[name].fetch_routes
