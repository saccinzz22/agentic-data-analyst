from analyst.database.connection import Reader

if __name__ == "__main__":
    reader = Reader()
    print(reader.schema())
    for table in (
        "orders",
        "customers",
        "order_items",
        "order_payments",
        "order_reviews",
        "sellers",
        "products",
        "product_category_name_translation",
    ):
        print(table, reader.execute(f"SELECT COUNT(*) FROM {table}").rows[0][0])
