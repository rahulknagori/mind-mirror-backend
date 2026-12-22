"""Add medicine_batches and bill_item_batches (batch-wise stock)

Revision ID: d2e3f4a5b6c7
Revises: 1987baf018e1
Create Date: 2026-12-21 00:00:00.000000

Existing stock is moved into one "opening" batch per medicine, using the
medicine's own batch_number / expiry_date / mrp, so stock totals don't change.
Expiry dates are moved to the last day of their month.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'd2e3f4a5b6c7'
down_revision: Union[str, None] = '1987baf018e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'medicine_batches',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('medicine_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('medicines.id', ondelete='CASCADE'), nullable=False),
        sa.Column('purchase_item_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('purchase_items.id', ondelete='SET NULL'), nullable=True),
        sa.Column('batch_number', sa.String(length=100), nullable=False),
        sa.Column('expiry_date', sa.Date(), nullable=True),
        sa.Column('mrp', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('purchase_price', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('quantity_received', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('quantity_available', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()')),
        sa.CheckConstraint('quantity_available >= 0', name='ck_medicine_batches_available_non_negative'),
    )
    op.create_index('ix_medicine_batches_id', 'medicine_batches', ['id'])
    op.create_index('ix_medicine_batches_user_id', 'medicine_batches', ['user_id'])
    op.create_index('ix_medicine_batches_medicine_id', 'medicine_batches', ['medicine_id'])
    op.create_index('ix_medicine_batches_purchase_item_id', 'medicine_batches', ['purchase_item_id'])
    op.create_index('ix_medicine_batches_expiry_date', 'medicine_batches', ['expiry_date'])

    op.create_table(
        'bill_item_batches',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('bill_item_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('bill_items.id', ondelete='CASCADE'), nullable=False),
        sa.Column('batch_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('medicine_batches.id'), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
    )
    op.create_index('ix_bill_item_batches_id', 'bill_item_batches', ['id'])
    op.create_index('ix_bill_item_batches_bill_item_id', 'bill_item_batches', ['bill_item_id'])
    op.create_index('ix_bill_item_batches_batch_id', 'bill_item_batches', ['batch_id'])

    # Opening batch for every medicine that has stock today.
    op.execute("""
        INSERT INTO medicine_batches
            (user_id, medicine_id, batch_number, expiry_date, mrp,
             quantity_received, quantity_available)
        SELECT user_id, id,
               COALESCE(NULLIF(TRIM(batch_number), ''), 'OPENING'),
               CASE WHEN expiry_date IS NULL THEN NULL
                    ELSE (date_trunc('month', expiry_date) + interval '1 month - 1 day')::date END,
               mrp, stock_quantity, stock_quantity
        FROM medicines
        WHERE stock_quantity > 0 AND user_id IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_table('bill_item_batches')
    op.drop_table('medicine_batches')
