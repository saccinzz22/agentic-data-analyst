"""Shared definitions for all inference paths. Never imports evaluation data."""

import json
from pathlib import Path

METRICS = json.loads(Path(__file__).with_name("metrics.json").read_text())
GRAINS = {
    "orders": "one row per order, all statuses",
    "customers": "one record per order, customer_unique_id links repeat buyers",
    "order_items": "one line item, many per order",
    "products": "one product",
    "sellers": "one seller",
    "order_payments": "one payment component, many per order",
    "order_reviews": "one review association, possibly multiple per order",
    "product_category_name_translation": "optional English category labels",
}
