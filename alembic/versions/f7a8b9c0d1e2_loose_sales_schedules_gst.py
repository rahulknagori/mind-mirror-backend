"""Loose sales, drug schedules, HSN codes and the GST split

Revision ID: f7a8b9c0d1e2
Revises: e3f4a5b6c7d8
Create Date: 2026-12-21 00:00:00.000000

- medicines: pack_size (units per pack, default 1), schedule (OTC/G/H/H1/X,
  default OTC), hsn_code, gst_rate. With pack_size 1 a unit is a whole pack,
  so existing stock counts mean the same as before.
- bill_items: loose_quantity, pack_size, units, schedule, hsn_code and the
  taxable / CGST / SGST / IGST split.
- bills: doctor_reg_no, patient_name, patient_address and the GST split.
- purchase_items / purchases: pack_size, hsn_code and the GST split;
  purchases.is_interstate.
Existing bill lines get units = quantity (they were whole packs).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'f7a8b9c0d1e2'
down_revision: Union[str, None] = 'e3f4a5b6c7d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _split_columns(table: str, line: bool) -> None:
    size = (10, 2) if line else (12, 2)
    op.add_column(table, sa.Column('taxable_amount', sa.Numeric(12, 2), nullable=True))
    op.add_column(table, sa.Column('cgst_amount', sa.Numeric(*size), nullable=True))
    op.add_column(table, sa.Column('sgst_amount', sa.Numeric(*size), nullable=True))
    op.add_column(table, sa.Column('igst_amount', sa.Numeric(*size), nullable=True))


def upgrade() -> None:
    op.add_column('medicines', sa.Column('pack_size', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('medicines', sa.Column('schedule', sa.String(5), nullable=False, server_default='OTC'))
    op.add_column('medicines', sa.Column('hsn_code', sa.String(8), nullable=True))
    op.add_column('medicines', sa.Column('gst_rate', sa.Numeric(5, 2), nullable=True))
    op.create_check_constraint('ck_medicines_pack_size', 'medicines', 'pack_size >= 1')

    op.add_column('bill_items', sa.Column('loose_quantity', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('bill_items', sa.Column('pack_size', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('bill_items', sa.Column('units', sa.Integer(), nullable=True))
    op.add_column('bill_items', sa.Column('schedule', sa.String(5), nullable=True))
    op.add_column('bill_items', sa.Column('hsn_code', sa.String(8), nullable=True))
    _split_columns('bill_items', line=True)
    op.execute("UPDATE bill_items SET units = quantity WHERE units IS NULL")
    op.execute("UPDATE bill_items SET schedule = 'OTC' WHERE schedule IS NULL")

    op.add_column('bills', sa.Column('doctor_reg_no', sa.String(100), nullable=True))
    op.add_column('bills', sa.Column('patient_name', sa.String(255), nullable=True))
    op.add_column('bills', sa.Column('patient_address', sa.String(500), nullable=True))
    _split_columns('bills', line=False)

    op.add_column('purchase_items', sa.Column('pack_size', sa.Integer(), nullable=True))
    op.add_column('purchase_items', sa.Column('hsn_code', sa.String(8), nullable=True))
    _split_columns('purchase_items', line=True)

    op.add_column('purchases', sa.Column('is_interstate', sa.Boolean(), nullable=False, server_default=sa.false()))
    _split_columns('purchases', line=False)


def downgrade() -> None:
    for table in ('purchases', 'purchase_items', 'bills', 'bill_items'):
        for col in ('igst_amount', 'sgst_amount', 'cgst_amount', 'taxable_amount'):
            op.drop_column(table, col)
    op.drop_column('purchases', 'is_interstate')
    op.drop_column('purchase_items', 'hsn_code')
    op.drop_column('purchase_items', 'pack_size')
    for col in ('patient_address', 'patient_name', 'doctor_reg_no'):
        op.drop_column('bills', col)
    for col in ('hsn_code', 'schedule', 'units', 'pack_size', 'loose_quantity'):
        op.drop_column('bill_items', col)
    op.drop_constraint('ck_medicines_pack_size', 'medicines', type_='check')
    for col in ('gst_rate', 'hsn_code', 'schedule', 'pack_size'):
        op.drop_column('medicines', col)
