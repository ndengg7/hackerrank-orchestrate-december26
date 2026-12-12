"""Store the evidence for every scored request as CSV files, one per query.

Output: build/evidence/<query_name>.csv, each with a case_id column so the
rows for any request can be filtered with pandas.

Run from code/:  python3 -m analysis.export
"""

import sqlite3
from collections import defaultdict
from pathlib import Path

import pandas as pd

from .queries import DATASET, REPO_ROOT, WAREHOUSE, run_request

OUT_DIR = REPO_ROOT / "build" / "evidence"


def export(out_dir: Path = OUT_DIR) -> dict[str, int]:
    requests = pd.read_csv(DATASET / "marketing_requests.csv")
    parts: dict[str, list[pd.DataFrame]] = defaultdict(list)

    con = sqlite3.connect(WAREHOUSE)
    try:
        for _, req in requests.iterrows():
            for name, df in run_request(con, req).items():
                df.insert(0, "case_id", req["case_id"])
                parts[name].append(df)
    finally:
        con.close()

    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, frames in parts.items():
        combined = pd.concat(frames, ignore_index=True)
        combined.to_csv(out_dir / f"{name}.csv", index=False)
        counts[name] = len(combined)
    return counts


if __name__ == "__main__":
    for name, rows in export().items():
        print(f"{name:<22} {rows:>7} rows -> {OUT_DIR / (name + '.csv')}")
