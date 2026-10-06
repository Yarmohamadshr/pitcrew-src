"""Fake-VIN helper for PitCrew's fictional inventory.

Every VIN we generate has the right shape (17 chars, no I/O/Q, real model-year code in
position 10) but a deliberately WRONG check digit in position 9. A real North-American VIN
must pass the check digit, so our VINs cannot belong to a real vehicle.

    python data/tools/vin.py            # verifies every VIN in data/inventory.csv
"""
import csv, pathlib, random, sys

ALLOWED = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"  # no I, O, Q
VALUES = {**{str(d): d for d in range(10)},
          **dict(zip("ABCDEFGH", [1, 2, 3, 4, 5, 6, 7, 8])),
          **dict(zip("JKLMN", [1, 2, 3, 4, 5])), "P": 7, "R": 9,
          **dict(zip("STUVWXYZ", [2, 3, 4, 5, 6, 7, 8, 9]))}
WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
YEAR_CODE = {2016: "G", 2017: "H", 2018: "J", 2019: "K", 2020: "L", 2021: "M", 2022: "N"}


def check_digit(vin: str) -> str:
    r = sum(VALUES[c] * w for c, w in zip(vin, WEIGHTS)) % 11
    return "X" if r == 10 else str(r)


def fake_vin(year: int, rng: random.Random) -> str:
    chars = [rng.choice(ALLOWED) for _ in range(17)]
    chars[9] = YEAR_CODE[year]
    chars[8] = "0"
    real = check_digit("".join(chars))
    chars[8] = next(d for d in "1234567890" if d != real)  # deliberately wrong
    return "".join(chars)


def is_fake(vin: str) -> bool:
    return len(vin) == 17 and set(vin) <= set(ALLOWED) and vin[8] != check_digit(vin)


if __name__ == "__main__":
    path = pathlib.Path(__file__).resolve().parents[1] / "inventory.csv"
    rows = list(csv.DictReader(path.open()))
    bad = [r["vin"] for r in rows if not is_fake(r["vin"])]
    print(f"{len(rows)} VINs checked, {len(rows) - len(bad)} provably fake, {len(bad)} NOT fake: {bad}")
    sys.exit(1 if bad else 0)
