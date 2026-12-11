from alembic import context
from sqlalchemy import create_engine

from ntests_server import models  # noqa: F401  (registers the tables)
from ntests_server.config import settings
from ntests_server.db import Base

connectable = create_engine(context.config.attributes.get('url') or settings().database_url)
with connectable.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
