"""Legacy Flask API entrypoint (routes split into backend/legacy_routes/)."""

from backend.legacy_routes import (  # noqa: F401
    autoresync,
    demo,
    resync,
    system,
    tools,
    webhooks,
)
from backend.legacy_routes.shared import app

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
