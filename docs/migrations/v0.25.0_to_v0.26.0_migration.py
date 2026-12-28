"""Alembic migration template for upgrading agent-control-plane from v0.25.0 to v0.26.0.

Adds the two columns introduced in v0.26.0:
- policy_snapshots.max_steering_retries
- agent_runs.steering_history

The database must already have the v0.25.0 schema. When upgrading from an earlier version,
first apply the v0.24.0 and v0.25.0 sections of docs/compatibility.md.

Copy/paste these operations into your own Alembic migration scripts.
"""

from alembic import op
import sqlalchemy as sa


def upgrade() -> None:
    op.add_column('policy_snapshots', sa.Column('max_steering_retries', sa.Integer(), server_default='3', nullable=False))
    op.add_column('agent_runs', sa.Column('steering_history', sa.JSON(), server_default='{}', nullable=False))


def downgrade() -> None:
    op.drop_column('agent_runs', 'steering_history')
    op.drop_column('policy_snapshots', 'max_steering_retries')
