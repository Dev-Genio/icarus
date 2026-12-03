import os

from backend.server import handler_for


class handler(handler_for(None, "live", neon_url=os.environ.get("ICARUS_DATABASE_URL"))):
    pass
