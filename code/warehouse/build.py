"""Copy every SQLite table in dataset/ into one SQLite file, unchanged.

Run from code/:  python3 -m warehouse.build
Output:          build/warehouse.sqlite (deleted and rebuilt on each run)
"""

import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "dataset"
OUTPUT_DB = REPO_ROOT / "build" / "warehouse.sqlite"


def copy_file(target: sqlite3.Connection, path: Path) -> list[tuple[str, int]]:
    """Copy all tables (with their original CREATE statements and rows) from one file."""
    source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)  # read-only
    copied = []
    try:
        tables = source.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for name, ddl in tables:
            target.execute(ddl)
            column_count = len(source.execute(f'SELECT * FROM "{name}" LIMIT 0').description)
            rows = source.execute(f'SELECT * FROM "{name}"').fetchall()
            target.executemany(
                f'INSERT INTO "{name}" VALUES ({", ".join("?" * column_count)})', rows
            )
            copied.append((name, len(rows)))
    finally:
        source.close()
    return copied


def main() -> None:
    OUTPUT_DB.parent.mkdir(exist_ok=True)
    OUTPUT_DB.unlink(missing_ok=True)

    target = sqlite3.connect(OUTPUT_DB)
    for path in sorted(DATASET_DIR.glob("*.sqlite")):
        for name, count in copy_file(target, path):
            print(f"{path.name:<32} -> {name:<30} {count:>6} rows")
    target.commit()
    target.close()
    print(f"\nWrote {OUTPUT_DB}")


if __name__ == "__main__":
    main()
