"""Import data/inventory.csv into the cars table, once per version of the file.

The version is the sha256 of the file's bytes: same file → same version → nothing to do.
A changed file (new price, new car) → a new version, and every car row points at it, so an
order can later prove which price list it was sold from (DESIGN §9, part 5).

Status is NOT taken from the CSV after the first import: once a car exists, the database is
the truth about available / hold / reserved / sold (DESIGN §4). Re-importing the CSV must
never "un-sell" a car.
"""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

from psycopg import AsyncConnection

COLUMNS = ["stock_no", "vin", "year", "make", "model", "trim", "body", "drivetrain",
           "transmission", "fuel", "mileage", "price_usd", "exterior_color", "seats",
           "features", "photo_id", "photo_note"]
INTS = {"year", "mileage", "price_usd", "seats"}


async def import_inventory(conn: AsyncConnection, csv_path: Path) -> tuple[str, int, bool]:
    """Returns (version, number of cars, whether this call imported anything)."""
    raw = csv_path.read_bytes()
    version = hashlib.sha256(raw).hexdigest()
    rows = list(csv.DictReader(raw.decode("utf-8").splitlines()))

    async with conn.transaction():
        cur = await conn.execute(
            "insert into pitcrew.inventory_versions (version, row_count) values (%s, %s) "
            "on conflict (version) do nothing", (version, len(rows)))
        if cur.rowcount == 0:
            return version, len(rows), False  # this exact file was already imported

        cols = ", ".join(COLUMNS)
        marks = ", ".join(["%s"] * len(COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c != "stock_no")
        for row in rows:
            values = [int(row[c]) if c in INTS else row[c] for c in COLUMNS]
            await conn.execute(
                f"insert into pitcrew.cars ({cols}, status, inventory_version) "
                f"values ({marks}, %s, %s) "
                f"on conflict (stock_no) do update set {updates}, "
                f"inventory_version = excluded.inventory_version",  # status deliberately untouched
                (*values, row["status"], version))
    return version, len(rows), True
