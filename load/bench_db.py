"""Create and fill `auction_bench`, a separate database for measurements.

    python -m load.bench_db [REVISION]

It drops and recreates the database. The default size is 200,000 auctions and 1,000,000 bids.
"""

import os
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text

SERVER = os.environ.get(
    "BENCH_DATABASE_URL", "postgresql+psycopg://auction:auction@localhost:5432/auction_bench"
)

SEED = """
INSERT INTO users (email, password_hash, role)
SELECT 'seller' || n || '@bench', 'x', 'seller' FROM generate_series(1, 1000) n;
INSERT INTO users (email, password_hash, role)
SELECT 'buyer' || n || '@bench', 'x', 'buyer' FROM generate_series(1, 5000) n;
INSERT INTO wallets (user_id, balance) SELECT id, 100000000 FROM users;
INSERT INTO items (seller_id, title, description)
SELECT 1 + n % 1000, 'Item ' || n, repeat('A long description. ', 100)
FROM generate_series(1, 200000) n;
INSERT INTO auctions (item_id, category, status, starting_price, min_increment,
                      start_time, end_time, original_end_time, current_price,
                      high_bidder_id, version, last_sequence)
SELECT n, 'category-' || (n * 7919 % 50), 'live', 1000, 100,
       now() - interval '1 day', now() + n * 7907 % 2592000 * interval '1 second',
       now() + n * 7907 % 2592000 * interval '1 second',
       1000 + 400, 1001 + n % 5000, 4, 4
FROM generate_series(1, 200000) n;
"""
# 4 bids on every auction, and 200,000 more on auction 1.
SEED_BIDS = """
INSERT INTO bids (auction_id, bidder_id, amount, is_proxy, created_at, sequence)
SELECT a, 1001 + (a + k) % 5000, 1000 + k * 100, false,
       now() - interval '1 day' + (a % 1000 + k * 1000) * interval '1 second', k
FROM generate_series(1, 200000) a, generate_series(1, 4) k;
INSERT INTO bids (auction_id, bidder_id, amount, is_proxy, created_at, sequence)
SELECT 1, 1001 + k % 5000, 2000 + k * 100, false,
       now() - interval '12 hours' + k * interval '100 milliseconds', 4 + k
FROM generate_series(1, 200000) k;
UPDATE auctions SET current_price = 20002000, last_sequence = 200004 WHERE id = 1;
"""


def build(revision: str = "head") -> str:
    url = make_url(SERVER)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    os.environ["DATABASE_URL"] = SERVER
    os.environ.setdefault("JWT_SECRET", "benchmark-secret-of-at-least-32-bytes")
    command.upgrade(Config("alembic.ini"), revision)
    engine = create_engine(url)
    with engine.begin() as connection:
        # The raw cursor, without parameters, so that `%` in the SQL means modulo.
        cursor = connection.connection.cursor()
        cursor.execute(SEED)
        cursor.execute(SEED_BIDS)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql("VACUUM ANALYZE")
    engine.dispose()
    return SERVER


if __name__ == "__main__":
    print(build(*sys.argv[1:]))
