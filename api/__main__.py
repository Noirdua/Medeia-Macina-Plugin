from plugins.api.server import (
    _mark_warmup_started,
    ensure_started,
    owns_listener,
    stop_running,
    wait_for_shutdown,
)

if __name__ == "__main__":
    import sys

    if "--stop" in sys.argv:
        raise SystemExit(stop_running())
    address = ensure_started()
    if not address:
        raise SystemExit("plugin.api.enabled is not set")
    if not owns_listener():
        raise SystemExit(0)
    _mark_warmup_started()
    wait_for_shutdown()
