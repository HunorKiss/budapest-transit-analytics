"""Preserve realtime event and matched schedule timestamps."""

from sqlalchemy import Column, DateTime, inspect

from alembic import op

revision = "0002_delay_event_times"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "delay_observations" not in inspect(bind).get_table_names():
        return  # fresh installs no longer have the table; 0003 creates delay_events
    columns = {column["name"] for column in inspect(bind).get_columns("delay_observations")}
    if "event_timestamp" not in columns:
        op.add_column(
            "delay_observations",
            Column("event_timestamp", DateTime(timezone=True), nullable=True),
        )
    if "scheduled_timestamp" not in columns:
        op.add_column(
            "delay_observations",
            Column("scheduled_timestamp", DateTime(timezone=True), nullable=True),
        )


def downgrade():
    bind = op.get_bind()
    if "delay_observations" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("delay_observations")}
    if "scheduled_timestamp" in columns:
        op.drop_column("delay_observations", "scheduled_timestamp")
    if "event_timestamp" in columns:
        op.drop_column("delay_observations", "event_timestamp")
