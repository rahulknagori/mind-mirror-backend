"""Sales and purchase returns, customer ledger (udhaar), free quantity and PTR

Revision ID: a8b9c0d1e2f3
Revises: f7a8b9c0d1e2
Create Date: 2026-12-21 00:00:00.000000

- doc_counters: credit note (CN) and debit note (DN) serials per year.
- sales_returns / sales_return_items: customer returns (credit notes).
- purchase_returns / purchase_return_items: returns to suppliers (debit notes).
- customer_ledger: every change to a customer's dues. Filled from each
  customer's current outstanding_balance (as an opening balance) plus the
  balance still due on their sold bills; outstanding_balance is then set to
  the ledger total.
- bills.returned_amount; purchase_items.free_quantity and ptr.
- purchases.purchase_number: unique per supplier within a shop (was unique
  across all shops). suppliers.gst_number: unique per shop (was across all).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a8b9c0d1e2f3'
down_revision: Union[str, None] = 'f7a8b9c0d1e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _id():
    return sa.Column('id', UUID, primary_key=True, server_default=sa.text('gen_random_uuid()'))


def _gst(line: bool):
    size = (10, 2) if line else (12, 2)
    return [
        sa.Column('taxable_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('cgst_amount', sa.Numeric(*size), nullable=False, server_default='0'),
        sa.Column('sgst_amount', sa.Numeric(*size), nullable=False, server_default='0'),
        sa.Column('igst_amount', sa.Numeric(*size), nullable=False, server_default='0'),
    ]


def upgrade() -> None:
    op.create_table(
        'doc_counters', _id(),
        sa.Column('user_id', UUID, sa.ForeignKey('users.id'), nullable=False, index=True),
        sa.Column('series', sa.String(10), nullable=False),
        sa.Column('fy', sa.String(7), nullable=False),
        sa.Column('last_serial', sa.Integer(), nullable=False, server_default='0'),
        sa.UniqueConstraint('user_id', 'series', 'fy', name='uq_doc_counters_user_series_fy'),
    )

    op.create_table(
        'sales_returns', _id(),
        sa.Column('user_id', UUID, sa.ForeignKey('users.id'), nullable=False, index=True),
        sa.Column('bill_id', UUID, sa.ForeignKey('bills.id'), nullable=False, index=True),
        sa.Column('customer_id', UUID, sa.ForeignKey('customers.id'), nullable=True, index=True),
        sa.Column('return_number', sa.String(50), nullable=False, index=True),
        sa.Column('fy', sa.String(7), nullable=False),
        sa.Column('serial', sa.Integer(), nullable=False),
        sa.Column('return_date', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('reason', sa.String(500), nullable=True),
        *_gst(line=False),
        sa.Column('tax_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('total_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('adjusted_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('refund_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('refund_mode', sa.String(10), nullable=False, server_default='cash'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint('user_id', 'return_number', name='uq_sales_returns_user_number'),
    )
    op.create_table(
        'sales_return_items', _id(),
        sa.Column('sales_return_id', UUID, sa.ForeignKey('sales_returns.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('bill_item_id', UUID, sa.ForeignKey('bill_items.id'), nullable=False, index=True),
        sa.Column('medicine_id', UUID, sa.ForeignKey('medicines.id'), nullable=False),
        sa.Column('medicine_name', sa.String(255), nullable=False),
        sa.Column('batch_number', sa.String(255), nullable=True),
        sa.Column('hsn_code', sa.String(8), nullable=True),
        sa.Column('quantity', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('loose_quantity', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('units', sa.Integer(), nullable=False),
        sa.Column('restocked', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('tax_rate', sa.Numeric(5, 2), nullable=False, server_default='0'),
        *_gst(line=True),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
    )

    op.create_table(
        'purchase_returns', _id(),
        sa.Column('user_id', UUID, sa.ForeignKey('users.id'), nullable=False, index=True),
        sa.Column('supplier_id', UUID, sa.ForeignKey('suppliers.id'), nullable=False, index=True),
        sa.Column('return_number', sa.String(50), nullable=False, index=True),
        sa.Column('fy', sa.String(7), nullable=False),
        sa.Column('serial', sa.Integer(), nullable=False),
        sa.Column('return_date', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('reason', sa.String(20), nullable=False, server_default='expiry'),
        sa.Column('note', sa.String(500), nullable=True),
        sa.Column('is_interstate', sa.Boolean(), nullable=False, server_default=sa.false()),
        *_gst(line=False),
        sa.Column('tax_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('total_amount', sa.Numeric(12, 2), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint('user_id', 'return_number', name='uq_purchase_returns_user_number'),
    )
    op.create_table(
        'purchase_return_items', _id(),
        sa.Column('purchase_return_id', UUID, sa.ForeignKey('purchase_returns.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('batch_id', UUID, sa.ForeignKey('medicine_batches.id'), nullable=False, index=True),
        sa.Column('medicine_id', UUID, sa.ForeignKey('medicines.id'), nullable=False),
        sa.Column('medicine_name', sa.String(255), nullable=False),
        sa.Column('batch_number', sa.String(100), nullable=True),
        sa.Column('expiry_date', sa.Date(), nullable=True),
        sa.Column('quantity', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('loose_quantity', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('units', sa.Integer(), nullable=False),
        sa.Column('rate', sa.Numeric(10, 2), nullable=False),
        sa.Column('tax_rate', sa.Numeric(5, 2), nullable=False, server_default='0'),
        *_gst(line=True),
        sa.Column('line_total', sa.Numeric(12, 2), nullable=False),
    )

    op.create_table(
        'customer_ledger', _id(),
        sa.Column('user_id', UUID, sa.ForeignKey('users.id'), nullable=False, index=True),
        sa.Column('customer_id', UUID, sa.ForeignKey('customers.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('bill_id', UUID, sa.ForeignKey('bills.id'), nullable=True, index=True),
        sa.Column('sales_return_id', UUID, sa.ForeignKey('sales_returns.id'), nullable=True),
        sa.Column('entry_date', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
        sa.Column('payment_method', sa.String(20), nullable=True),
        sa.Column('note', sa.String(500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.add_column('bills', sa.Column('returned_amount', sa.Numeric(12, 2), nullable=False, server_default='0'))
    op.add_column('purchase_items', sa.Column('free_quantity', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('purchase_items', sa.Column('ptr', sa.Numeric(10, 2), nullable=True))

    # Uniqueness per shop instead of across every shop.
    op.execute("ALTER TABLE purchases DROP CONSTRAINT IF EXISTS purchases_purchase_number_key")
    op.execute("DROP INDEX IF EXISTS ix_purchases_purchase_number")
    op.create_index('ix_purchases_purchase_number', 'purchases', ['purchase_number'])
    op.create_unique_constraint('uq_purchases_user_supplier_number', 'purchases', ['user_id', 'supplier_id', 'purchase_number'])
    op.execute("ALTER TABLE suppliers DROP CONSTRAINT IF EXISTS suppliers_gst_number_key")
    op.create_unique_constraint('uq_suppliers_user_gst_number', 'suppliers', ['user_id', 'gst_number'])

    # Ledger from today's numbers: the stored balance becomes the opening
    # balance, and each sold bill with money due becomes a bill entry.
    op.execute("""
        INSERT INTO customer_ledger (user_id, customer_id, kind, amount, note, entry_date)
        SELECT user_id, id, 'opening', outstanding_balance, 'Opening balance', COALESCE(created_at, now())
        FROM customers WHERE outstanding_balance <> 0
    """)
    op.execute("""
        INSERT INTO customer_ledger (user_id, customer_id, bill_id, kind, amount, note, entry_date)
        SELECT user_id, customer_id, id, 'bill', balance_amount, 'Bill', bill_date
        FROM bills
        WHERE customer_id IS NOT NULL AND balance_amount > 0
          AND lower(status) IN ('pending', 'partial', 'completed')
    """)
    op.execute("""
        UPDATE customers c SET outstanding_balance = COALESCE(
            (SELECT SUM(amount) FROM customer_ledger l WHERE l.customer_id = c.id), 0)
    """)


def downgrade() -> None:
    op.drop_constraint('uq_suppliers_user_gst_number', 'suppliers', type_='unique')
    op.create_unique_constraint('suppliers_gst_number_key', 'suppliers', ['gst_number'])
    op.drop_constraint('uq_purchases_user_supplier_number', 'purchases', type_='unique')
    op.create_unique_constraint('purchases_purchase_number_key', 'purchases', ['purchase_number'])
    op.drop_column('purchase_items', 'ptr')
    op.drop_column('purchase_items', 'free_quantity')
    op.drop_column('bills', 'returned_amount')
    op.drop_table('customer_ledger')
    op.drop_table('purchase_return_items')
    op.drop_table('purchase_returns')
    op.drop_table('sales_return_items')
    op.drop_table('sales_returns')
    op.drop_table('doc_counters')
