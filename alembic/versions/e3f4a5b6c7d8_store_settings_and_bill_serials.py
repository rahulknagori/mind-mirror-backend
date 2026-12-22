"""Store settings, per-financial-year bill serials, cancel reasons

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-12-21 00:00:00.000000

- store_settings: one row per account (shop name, licences, GSTIN, pharmacist).
- bill_counters: last serial per account per financial year.
- bills: fy, serial, cancel_reason, cancelled_at. bill_number becomes unique
  per account instead of across all accounts.
Existing bills keep their numbers; new ones start at 00001 for the year.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'e3f4a5b6c7d8'
down_revision: Union[str, None] = 'd2e3f4a5b6c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'store_settings',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('shop_name', sa.String(255), nullable=False),
        sa.Column('address', sa.String(500)),
        sa.Column('city', sa.String(100)),
        sa.Column('state', sa.String(100)),
        sa.Column('state_code', sa.String(2)),
        sa.Column('pincode', sa.String(10)),
        sa.Column('phone', sa.String(20)),
        sa.Column('email', sa.String(255)),
        sa.Column('gstin', sa.String(15)),
        sa.Column('drug_license_20', sa.String(100)),
        sa.Column('drug_license_21', sa.String(100)),
        sa.Column('drug_license_expiry', sa.Date()),
        sa.Column('pharmacist_name', sa.String(255)),
        sa.Column('pharmacist_reg_no', sa.String(100)),
        sa.Column('bill_prefix', sa.String(10), nullable=False, server_default='INV'),
        sa.Column('bill_footer', sa.String(500)),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()')),
    )
    op.create_index('ix_store_settings_user_id', 'store_settings', ['user_id'], unique=True)

    op.create_table(
        'bill_counters',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('fy', sa.String(7), nullable=False),
        sa.Column('last_serial', sa.Integer(), nullable=False, server_default='0'),
        sa.UniqueConstraint('user_id', 'fy', name='uq_bill_counters_user_fy'),
    )
    op.create_index('ix_bill_counters_user_id', 'bill_counters', ['user_id'])

    op.add_column('bills', sa.Column('fy', sa.String(7), nullable=True))
    op.add_column('bills', sa.Column('serial', sa.Integer(), nullable=True))
    op.add_column('bills', sa.Column('cancel_reason', sa.String(500), nullable=True))
    op.add_column('bills', sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True))

    # bill_number: unique per account, not globally. The old constraint was
    # created either by the bills migration (bills_bill_number_key) or by the
    # model (ix_bills_bill_number as a unique index); drop whichever exists.
    op.execute("ALTER TABLE bills DROP CONSTRAINT IF EXISTS bills_bill_number_key")
    op.execute("DROP INDEX IF EXISTS ix_bills_bill_number")
    op.create_index('ix_bills_bill_number', 'bills', ['bill_number'])
    op.create_unique_constraint('uq_bills_user_bill_number', 'bills', ['user_id', 'bill_number'])


def downgrade() -> None:
    op.drop_constraint('uq_bills_user_bill_number', 'bills', type_='unique')
    op.drop_index('ix_bills_bill_number', table_name='bills')
    op.create_unique_constraint('bills_bill_number_key', 'bills', ['bill_number'])
    op.drop_column('bills', 'cancelled_at')
    op.drop_column('bills', 'cancel_reason')
    op.drop_column('bills', 'serial')
    op.drop_column('bills', 'fy')
    op.drop_table('bill_counters')
    op.drop_table('store_settings')
