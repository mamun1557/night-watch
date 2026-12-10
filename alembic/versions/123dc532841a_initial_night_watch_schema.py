"""initial_night_watch_schema

Revision ID: 123dc532841a
Revises: 
Create Date: 2026-12-10 19:06:16.543662

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '123dc532841a'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'sessions',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('night_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('night_end', sa.DateTime(timezone=True), nullable=False),
        sa.Column('hold_capacity_per_hour', sa.Integer(), nullable=False),
        sa.Column('gap_timeout_ms', sa.Integer(), nullable=False),
        sa.Column('next_expected_seq', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('gap_timeout_ms >= 0', name='ck_sessions_gap_timeout_nonneg'),
        sa.CheckConstraint('hold_capacity_per_hour >= 0', name='ck_sessions_hold_capacity_nonneg'),
        sa.CheckConstraint('next_expected_seq >= 1', name='ck_sessions_next_seq_pos'),
        sa.CheckConstraint('night_end >= night_start', name='ck_sessions_night_window'),
        sa.PrimaryKeyConstraint('session_id'),
    )

    op.create_table(
        'accounts',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('account_id', sa.Text(), nullable=False),
        sa.Column('customer_id', sa.Text(), nullable=False),
        sa.Column('opening_balance', sa.Numeric(precision=38, scale=0), nullable=False),
        sa.Column('available_balance', sa.Numeric(precision=38, scale=0), nullable=False),
        sa.Column('is_frozen', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('available_balance >= 0', name='ck_accounts_available_balance_nonneg'),
        sa.CheckConstraint('opening_balance >= 0', name='ck_accounts_opening_balance_nonneg'),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'account_id'),
        sa.UniqueConstraint('session_id', 'customer_id', name='uq_accounts_session_customer'),
    )

    op.create_table(
        'rulesets',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('effective_seq', sa.Integer(), nullable=False),
        sa.Column('version', sa.Text(), nullable=False),
        sa.Column('default_decision', sa.Text(), nullable=False),
        sa.Column('default_reason', sa.Text(), nullable=False),
        sa.Column('compiled_rules_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('compilation_failed', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("default_decision IN ('APPROVE', 'HOLD', 'DECLINE')", name='ck_rulesets_default_decision'),
        sa.CheckConstraint('effective_seq >= 1', name='ck_rulesets_effective_seq_pos'),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'effective_seq'),
    )

    op.create_table(
        'events',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('event_type', sa.Text(), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('account_id', sa.Text(), nullable=True),
        sa.Column('customer_id', sa.Text(), nullable=True),
        sa.Column('card_id', sa.Text(), nullable=True),
        sa.Column('device_id', sa.Text(), nullable=True),
        sa.Column('counterparty_account_id', sa.Text(), nullable=True),
        sa.Column('amount', sa.Numeric(precision=38, scale=0), nullable=True),
        sa.Column('payload_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('payload_hash', sa.Text(), nullable=False),
        sa.Column('decision', sa.Text(), nullable=True),
        sa.Column('response_status', sa.Integer(), nullable=False),
        sa.Column('response_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('amount IS NULL OR amount > 0', name='ck_events_amount_pos'),
        sa.CheckConstraint('response_status IN (200, 422)', name='ck_events_response_status'),
        sa.CheckConstraint('seq >= 1', name='ck_events_seq_pos'),
        sa.ForeignKeyConstraint(
            ['session_id', 'account_id'],
            ['accounts.session_id', 'accounts.account_id'],
            name='fk_events_session_account',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'seq'),
    )
    op.create_index('ix_events_session_account_ts', 'events', ['session_id', 'account_id', 'ts'], unique=False)
    op.create_index('ix_events_session_card_ts', 'events', ['session_id', 'card_id', 'ts'], unique=False)
    op.create_index('ix_events_session_cp_ts', 'events', ['session_id', 'counterparty_account_id', 'ts'], unique=False)
    op.create_index('ix_events_session_customer_ts', 'events', ['session_id', 'customer_id', 'ts'], unique=False)
    op.create_index('ix_events_session_device_ts', 'events', ['session_id', 'device_id', 'ts'], unique=False)

    op.create_table(
        'holds',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('account_id', sa.Text(), nullable=False),
        sa.Column('receiver_account_id', sa.Text(), nullable=True),
        sa.Column('amount', sa.Numeric(precision=38, scale=0), nullable=False),
        sa.Column('status', sa.Text(), server_default=sa.text("'OPEN'"), nullable=False),
        sa.Column('resolved_by_seq', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('amount > 0', name='ck_holds_amount_pos'),
        sa.CheckConstraint('resolved_by_seq IS NULL OR resolved_by_seq > seq', name='ck_holds_resolved_seq_after'),
        sa.CheckConstraint('seq >= 1', name='ck_holds_seq_pos'),
        sa.CheckConstraint("status IN ('OPEN', 'RELEASED', 'CAPTURED')", name='ck_holds_status'),
        sa.ForeignKeyConstraint(
            ['session_id', 'account_id'],
            ['accounts.session_id', 'accounts.account_id'],
            name='fk_holds_session_account',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['session_id', 'receiver_account_id'],
            ['accounts.session_id', 'accounts.account_id'],
            name='fk_holds_session_receiver_account',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['session_id', 'resolved_by_seq'],
            ['events.session_id', 'events.seq'],
            name='fk_holds_session_resolved_event',
            ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(
            ['session_id', 'seq'],
            ['events.session_id', 'events.seq'],
            name='fk_holds_session_event',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'seq'),
    )
    op.create_index('ix_holds_session_account_status', 'holds', ['session_id', 'account_id', 'status'], unique=False)

    op.create_table(
        'hold_hour_usage',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('hour_bucket_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.CheckConstraint('used_count >= 0', name='ck_hold_hour_usage_nonneg'),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'hour_bucket_start'),
    )

    op.create_table(
        'confirmed_fraud_payees',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('counterparty_account_id', sa.Text(), nullable=False),
        sa.Column('confirmed_at_seq', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('confirmed_at_seq >= 1', name='ck_confirmed_fraud_seq_pos'),
        sa.ForeignKeyConstraint(
            ['session_id', 'confirmed_at_seq'],
            ['events.session_id', 'events.seq'],
            name='fk_confirmed_fraud_session_event',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.session_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'counterparty_account_id'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('confirmed_fraud_payees')
    op.drop_table('hold_hour_usage')
    op.drop_index('ix_holds_session_account_status', table_name='holds')
    op.drop_table('holds')
    op.drop_index('ix_events_session_device_ts', table_name='events')
    op.drop_index('ix_events_session_customer_ts', table_name='events')
    op.drop_index('ix_events_session_cp_ts', table_name='events')
    op.drop_index('ix_events_session_card_ts', table_name='events')
    op.drop_index('ix_events_session_account_ts', table_name='events')
    op.drop_table('events')
    op.drop_table('rulesets')
    op.drop_table('accounts')
    op.drop_table('sessions')
