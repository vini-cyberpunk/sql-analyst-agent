from pathlib import Path
import duckdb

RAW_DIR = Path("data/raw")
DB_PATH = Path("data/olist.duckdb")

TABLES = {
    "orders": "olist_orders_dataset.csv",
    "customers": "olist_customers_dataset.csv",
    "order_items": "olist_order_items_dataset.csv",
    "order_payments": "olist_order_payments_dataset.csv",
    "products": "olist_products_dataset.csv",
    "order_reviews": "olist_order_reviews_dataset.csv",
}


def build_database() -> None:
    con = duckdb.connect(str(DB_PATH))
    for table_name, csv_file in TABLES.items():
        csv_path = RAW_DIR / csv_file
        if not csv_path.exists():
            raise FileNotFoundError(f"Missing {csv_path}. Check data/raw/ folder.")
        con.execute(
            f"CREATE OR REPLACE TABLE {table_name} AS SELECT * FROM read_csv_auto('{csv_path.as_posix()}')"
        )
        row_count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
        print(f"Loaded {table_name:<15} -> {row_count:,} rows")
    con.close()
    print(f"\nDatabase ready at: {DB_PATH}")


if __name__ == "__main__":
    build_database()
