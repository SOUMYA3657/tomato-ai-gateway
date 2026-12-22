import secrets
from pathlib import Path

path = Path(".env")
if path.exists():
    print("Keeping existing .env")
else:
    path.write_text(
        Path(".env.example")
        .read_text()
        .replace("ADMIN_TOKEN=", "ADMIN_TOKEN=" + secrets.token_urlsafe(36))
    )
    print("Local .env created. Find the admin token there.")
