from plugins.api.server import ensure_started, owns_listener

if __name__ == "__main__":
    address = ensure_started()
    if not address:
        raise SystemExit("plugin.api.enabled is not set")
    if not owns_listener():
        raise SystemExit(0)
    import time
    while True:
        time.sleep(3600)
