"""Source-faithful column order is required by PostgreSQL COPY."""

from sqlalchemy import (
    TIMESTAMP,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData(schema="bi")
MONEY = Numeric(12, 2)
TRANSLATION = "product_category_name_translation"


def field(name, dtype=Text, *, key=False, optional=False, ref=None):
    fk = [ForeignKey("bi." + ref)] if ref else []
    return Column(name, dtype, *fk, primary_key=key, nullable=optional)


customers = Table(
    "customers",
    metadata,
    field("customer_id", key=True),
    field("customer_unique_id"),
    field("customer_zip_code_prefix"),
    field("customer_city"),
    field("customer_state"),
)
sellers = Table(
    "sellers",
    metadata,
    field("seller_id", key=True),
    field("seller_zip_code_prefix"),
    field("seller_city"),
    field("seller_state"),
)
products = Table(
    "products",
    metadata,
    field("product_id", key=True),
    field("product_category_name", optional=True),
    *(
        field(n, Integer, optional=True)
        for n in (
            "product_name_lenght",
            "product_description_lenght",
            "product_photos_qty",
            "product_weight_g",
            "product_length_cm",
            "product_height_cm",
            "product_width_cm",
        )
    ),
)
translations = Table(
    TRANSLATION,
    metadata,
    field("product_category_name", key=True),
    field("product_category_name_english"),
)
orders = Table(
    "orders",
    metadata,
    field("order_id", key=True),
    field("customer_id", ref="customers.customer_id"),
    field("order_status"),
    field("order_purchase_timestamp", TIMESTAMP),
    field("order_approved_at", TIMESTAMP, optional=True),
    field("order_delivered_carrier_date", TIMESTAMP, optional=True),
    field("order_delivered_customer_date", TIMESTAMP, optional=True),
    field("order_estimated_delivery_date", TIMESTAMP),
    UniqueConstraint("customer_id"),
)
items = Table(
    "order_items",
    metadata,
    field("order_id", key=True, ref="orders.order_id"),
    field("order_item_id", Integer, key=True),
    field("product_id", ref="products.product_id"),
    field("seller_id", ref="sellers.seller_id"),
    field("shipping_limit_date", TIMESTAMP),
    field("price", MONEY),
    field("freight_value", MONEY),
    CheckConstraint("price >= 0 AND freight_value >= 0 AND order_item_id > 0"),
)
payments = Table(
    "order_payments",
    metadata,
    field("order_id", key=True, ref="orders.order_id"),
    field("payment_sequential", Integer, key=True),
    field("payment_type"),
    field("payment_installments", Integer),
    field("payment_value", MONEY),
    CheckConstraint("payment_value >= 0 AND payment_sequential > 0"),
)
reviews = Table(
    "order_reviews",
    metadata,
    field("review_id", key=True),
    field("order_id", key=True, ref="orders.order_id"),
    field("review_score", Integer),
    field("review_comment_title", optional=True),
    field("review_comment_message", optional=True),
    field("review_creation_date", TIMESTAMP),
    field("review_answer_timestamp", TIMESTAMP),
    CheckConstraint("review_score BETWEEN 1 AND 5"),
)

for column in (
    customers.c.customer_unique_id,
    orders.c.order_purchase_timestamp,
    orders.c.order_delivered_customer_date,
    items.c.product_id,
    items.c.seller_id,
    reviews.c.order_id,
    reviews.c.review_creation_date,
    products.c.product_category_name,
):
    Index(f"ix_{column.table.name}_{column.name}", column)

TABLES = {t.name: t for t in metadata.sorted_tables}


def filename(name: str) -> str:
    return f"{name}.csv" if name == TRANSLATION else f"olist_{name}_dataset.csv"
