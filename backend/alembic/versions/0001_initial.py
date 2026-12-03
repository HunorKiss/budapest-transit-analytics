"""Initial transit observation schema."""

import app.models  # noqa: F401
from alembic import op
from app.database import Base

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

LATER_TABLES = {"delay_events", "delay_rollup_hourly"}


def upgrade():
    # delay_events and delay_rollup_hourly belong to 0003 (partitioned on PostgreSQL).
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[t for t in Base.metadata.sorted_tables if t.name not in LATER_TABLES],
    )


def downgrade():
    Base.metadata.drop_all(bind=op.get_bind())
