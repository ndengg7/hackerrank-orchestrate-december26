"""Queries over build/warehouse.sqlite, one marketing request at a time.

Each request row (from the CSV) supplies the parameters:
  case_id, campaign_id, as_of (cutoff), success_event, secondary_metric.

Evidence is limited to records reported on or before as_of, as the problem
statement requires. A report with a NULL count is still pending at the cutoff.

Usage (from code/):
    python3 -m analysis.queries case_01              # sample request
    python3 -m analysis.queries <case_id> --full     # request from marketing_requests.csv
"""

import argparse
import sqlite3
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
WAREHOUSE = REPO_ROOT / "build" / "warehouse.sqlite"
DATASET = REPO_ROOT / "dataset"

QUERIES = {
    # Catalog ads in the request's campaign, client and peer.
    "campaign_ads": """
        SELECT ad_id, campaign_id, ad_source, brand, cta, ad_copy, media_path
        FROM ads
        WHERE campaign_id = :campaign_id
    """,
    # Client scopes for this case: where and to whom the ad may run, with eligibility and caps.
    "case_scopes": """
        SELECT scope_id, country, region, audience, platform, channel, device, os,
               language, age_band, eligible, max_spend_usd
        FROM case_scopes
        WHERE case_id = :case_id
    """,
    # Delivery performance for the campaign's ads in the case scopes, up to the cutoff.
    "deliveries": """
        SELECT d.delivery_id, d.delivery_date, d.ad_id, d.scope_id,
               s.country, s.region, s.platform, s.device, s.os, s.language, s.age_band,
               d.impressions, d.clicks, d.interactions, d.video_starts, d.spend_usd
        FROM delivery_report d
        JOIN case_scopes s ON s.scope_id = d.scope_id
        JOIN ads a ON a.ad_id = d.ad_id
        WHERE s.case_id = :case_id
          AND a.campaign_id = :campaign_id
          AND d.delivery_date <= :as_of
    """,
    # Latest outcome report per delivery for the success event, as known at the cutoff.
    # status = 'pending' when the count is still NULL.
    "qualifying_outcomes": """
        WITH case_deliveries AS (
            SELECT d.delivery_id
            FROM delivery_report d
            JOIN case_scopes s ON s.scope_id = d.scope_id
            JOIN ads a ON a.ad_id = d.ad_id
            WHERE s.case_id = :case_id
              AND a.campaign_id = :campaign_id
              AND d.delivery_date <= :as_of
        ),
        ranked AS (
            SELECT o.*, ROW_NUMBER() OVER (
                PARTITION BY o.delivery_id, o.event ORDER BY o.reported_on DESC
            ) AS rn
            FROM outcome_reports o
            WHERE o.stage = 'outcome'
              AND o.event = :success_event
              AND o.reported_on <= :as_of
              AND o.delivery_id IN (SELECT delivery_id FROM case_deliveries)
        )
        SELECT r.delivery_id, d.ad_id, r.event, r.count, r.reported_on, r.settles_on,
               r.measurement_definition,
               CASE WHEN r.count IS NULL THEN 'pending' ELSE 'confirmed' END AS status
        FROM ranked r
        JOIN delivery_report d ON d.delivery_id = r.delivery_id
        WHERE r.rn = 1
    """,
    # Latest secondary-metric report per delivery (e.g. uninstall or return rate) as of the cutoff.
    "secondary_metrics": """
        WITH case_deliveries AS (
            SELECT d.delivery_id
            FROM delivery_report d
            JOIN case_scopes s ON s.scope_id = d.scope_id
            JOIN ads a ON a.ad_id = d.ad_id
            WHERE s.case_id = :case_id
              AND a.campaign_id = :campaign_id
              AND d.delivery_date <= :as_of
        ),
        ranked AS (
            SELECT s.*, ROW_NUMBER() OVER (
                PARTITION BY s.delivery_id, s.metric ORDER BY s.reported_on DESC
            ) AS rn
            FROM secondary_reports s
            WHERE s.metric = :secondary_metric
              AND s.reported_on <= :as_of
              AND s.delivery_id IN (SELECT delivery_id FROM case_deliveries)
        )
        SELECT r.delivery_id, d.ad_id, r.metric, r.numerator, r.denominator,
               r.window_days, r.reported_on, r.settles_on,
               CASE WHEN r.numerator IS NULL THEN 'pending' ELSE 'confirmed' END AS status
        FROM ranked r
        JOIN delivery_report d ON d.delivery_id = r.delivery_id
        WHERE r.rn = 1
    """,
    # Completed A/B comparisons that include this campaign's deliveries.
    "ab_tests": """
        SELECT t.comparison_id, t.arm_id, t.delivery_id, d.ad_id,
               t.assignment_method, t.changed_element, t.held_fixed, t.reported_on
        FROM ab_tests t
        JOIN delivery_report d ON d.delivery_id = t.delivery_id
        JOIN ads a ON a.ad_id = d.ad_id
        WHERE a.campaign_id = :campaign_id
          AND t.reported_on <= :as_of
    """,
    # Ad-specific spend or fulfilment limits for the case scopes, latest as of the cutoff.
    "ad_limits": """
        WITH ranked AS (
            SELECT l.*, ROW_NUMBER() OVER (
                PARTITION BY l.scope_id, l.ad_id ORDER BY l.effective_on DESC, l.reported_on DESC
            ) AS rn
            FROM ad_limits l
            WHERE l.scope_id IN (SELECT scope_id FROM case_scopes WHERE case_id = :case_id)
              AND l.reported_on <= :as_of
              AND l.effective_on <= :as_of
        )
        SELECT limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity,
               effective_on, reported_on, reason
        FROM ranked
        WHERE rn = 1
    """,
    # Video segment engagement for the campaign's video deliveries (timestamps from the start of the original video).
    "video_segments": """
        SELECT v.delivery_id, d.ad_id, v.segment_start_ms, v.segment_end_ms,
               v.playbacks_at_start, v.playbacks_at_end, v.cta_clicks, v.reported_on
        FROM video_segment_metrics v
        JOIN delivery_report d ON d.delivery_id = v.delivery_id
        JOIN ads a ON a.ad_id = d.ad_id
        WHERE a.campaign_id = :campaign_id
          AND v.reported_on <= :as_of
    """,
}


def load_request(case_id: str, full: bool = False) -> pd.Series:
    """One request row from the sample file (default) or the scored file."""
    name = "marketing_requests.csv" if full else "sample_marketing_requests.csv"
    requests = pd.read_csv(DATASET / name)
    match = requests.loc[requests["case_id"] == case_id]
    if match.empty:
        raise KeyError(f"{case_id} not found in {name}")
    return match.iloc[0]


def run_request(con: sqlite3.Connection, req: pd.Series) -> dict[str, pd.DataFrame]:
    """Run every query for one request row and return the results as DataFrames."""
    params = {
        "case_id": req["case_id"],
        "campaign_id": req["campaign_id"],
        "as_of": req["as_of"],
        "success_event": req["success_event"],
        "secondary_metric": req["secondary_metric"],
    }
    return {name: pd.read_sql(sql, con, params=params) for name, sql in QUERIES.items()}


def run_queries(case_id: str, full: bool = False) -> dict[str, pd.DataFrame]:
    """Run every query for one request, looked up by case_id."""
    con = sqlite3.connect(WAREHOUSE)
    try:
        return run_request(con, load_request(case_id, full))
    finally:
        con.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("case_id")
    parser.add_argument("--full", action="store_true", help="read marketing_requests.csv instead of the sample")
    args = parser.parse_args()

    for name, df in run_queries(args.case_id, args.full).items():
        print(f"\n== {name} ({len(df)} rows)")
        print(df.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
