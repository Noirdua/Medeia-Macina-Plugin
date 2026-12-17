from plugins.api.server import ensure_started

if __name__ == "__main__":
    address = ensure_started()
    if not address:
        raise SystemExit("plugin.api.enabled is not set")
    import time
    while True:
        time.sleep(3600)
