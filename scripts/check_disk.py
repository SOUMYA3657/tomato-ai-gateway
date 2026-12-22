import tempfile


def check_disk(path):
    try:
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError:
        raise SystemExit(
            "DATA_DIR must be writable by the service user. Check disk ownership."
        )
