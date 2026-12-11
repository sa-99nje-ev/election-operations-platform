"""Dashboard has its own explicitly configured read-only database identity."""
import os
import logging

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

url = os.getenv("DASHBOARD_DATABASE_URL")
if not url:
    raise RuntimeError("DASHBOARD_DATABASE_URL must be explicitly configured")
parsed = make_url(url)
if parsed.get_backend_name() != "postgresql":
    raise RuntimeError("Dashboard requires a PostgreSQL URL")
engine = create_engine(parsed.set(drivername="postgresql+psycopg"), echo=False,
                       pool_pre_ping=True, pool_size=2, max_overflow=1,
                       connect_args={"options": "-c default_transaction_read_only=on"})


def fetch_safe(query, fallback_df):
    # Preserve the existing chart API until DASH-02 replaces remaining placeholder metrics.
    # Never silently return fabricated fallback values on database errors.
    try:
        return pd.read_sql(query, engine)
    except Exception:
        logging.getLogger(__name__).warning("Dashboard database query failed")
        raise
