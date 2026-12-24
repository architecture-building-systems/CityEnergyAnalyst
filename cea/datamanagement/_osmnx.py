import logging
import os

_configured = False


def configure_osmnx() -> None:
    """Configure osmnx cache directory and log level on first OSM use."""
    global _configured
    if _configured:
        return
    import osmnx.settings

    # Enable caching to reduce chance of timeouts due to API rate limiting (default is True)
    osmnx.settings.use_cache = True
    cache_dir = os.path.expanduser("~")
    osmnx.settings.cache_folder = os.path.join(cache_dir, ".cache", "osmnx")
    osmnx.settings.log_level = logging.ERROR
    _configured = True
