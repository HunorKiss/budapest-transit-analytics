"""Replace per-observation delay rows with upserted delay events and an hourly rollup."""

from datetime import UTC, datetime

from sqlalchemy import inspect

import app.models  # noqa: F401
from alembic import op
from app.core.config import get_settings
from app.models import DelayEvent, DelayRollup
from app.services.delay_store import local_fields, partition_ddl, partition_window

revision = "0003_delay_events"
down_revision = "0002_delay_event_times"
branch_labels = None
depends_on = None

LEGACY = "delay_observations"
RENAMED = "delay_observations_legacy"


def upgrade():
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if LEGACY in tables and RENAMED not in tables:
        # Rows are kept untouched; the live step migrates them into delay_events.
        op.rename_table(LEGACY, RENAMED)
    DelayEvent.__table__.create(bind, checkfirst=True)
    DelayRollup.__table__.create(bind, checkfirst=True)
    if bind.dialect.name == "postgresql":
        today = local_fields(datetime.now(UTC))[0]
        for day in partition_window(today, get_settings()):
            op.execute(partition_ddl(day))


def downgrade():
    bind = op.get_bind()
    DelayRollup.__table__.drop(bind, checkfirst=True)
    DelayEvent.__table__.drop(bind, checkfirst=True)  # PostgreSQL drops the partitions with it
    tables = set(inspect(bind).get_table_names())
    # The legacy table is never dropped; it only gets its old name back when that is free.
    if RENAMED in tables and LEGACY not in tables:
        op.rename_table(RENAMED, LEGACY)
