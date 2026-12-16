"""Settings, read from environment variables (all optional).

DATABASE_URL   libpq connection string, default "dbname=auction_db".
               PGHOST / PGPORT / PGUSER / PGPASSWORD are also honoured.
POOL_MIN/MAX   connection pool size (default 2 / 20). PostgreSQL allows 100
               connections in total, and the lab needs some of them too.
MAX_RETRIES    retries after a deadlock or serialization failure (default 3)
CORS_ORIGINS   comma-separated origins allowed to call the API (the React dev server)
"""

import os

DATABASE_URL = os.getenv("DATABASE_URL", "dbname=auction_db")
POOL_MIN = int(os.getenv("POOL_MIN", "2"))
POOL_MAX = int(os.getenv("POOL_MAX", "20"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
CORS_ORIGINS = [o.strip() for o in os.getenv(
    "CORS_ORIGINS", "http://localhost:5173,http://localhost:3000").split(",") if o.strip()]
