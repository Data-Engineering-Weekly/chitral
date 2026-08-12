"""Seed a realistic marketing-domain playground.

Creates two things:
  1. data/marketing_seed.db — a SQLite SOURCE database with coherent,
     realistic marketing data (channels → campaigns → ads → ad_events,
     customers, conversions, daily spend), including the
     _chitral_column_types metadata table so the SQLite connector
     recovers canonical types (TIMESTAMP/DATE/BOOLEAN/VARIANT).
  2. Clean canvas metadata in the app DB — wipes the accumulated
     test-run datasets/relationships and registers the marketing schema
     with the fidelity features pre-configured:
       - campaigns:            ordering rule start_date <= end_date
       - campaign_daily_spend: ordering rule clicks <= impressions,
                               composite unique (campaign_id, spend_date)
       - ad_events:            discriminator column event_type
       - customers→ad_events / customers→conversions: correlated fan-out

Run from backend/ (the app DB path is relative):
    uv run python scripts/seed_marketing.py [--source-only | --canvas-only]

Deterministic: the same data is produced on every run.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SOURCE_DB = Path(__file__).resolve().parents[2] / "data" / "marketing_seed.db"

rng = random.Random(42)

# ---------------------------------------------------------------------------
# Realistic value pools
# ---------------------------------------------------------------------------

CHANNELS = [
    ("Paid Search", "paid", "cpc"),
    ("Paid Social", "paid", "cpm"),
    ("Display", "paid", "cpm"),
    ("Email", "owned", "flat"),
    ("Organic Social", "organic", "none"),
    ("Affiliate", "paid", "cpa"),
    ("Content / SEO", "organic", "none"),
    ("Retargeting", "paid", "cpm"),
]

OBJECTIVES = ["awareness", "consideration", "conversion", "retention"]
SEASONS = ["Spring", "Summer", "Back-to-School", "Black Friday", "Holiday", "New Year"]
PRODUCTS = ["Pro Plan", "Starter", "Mobile App", "Enterprise", "Add-ons", "Bundle"]
AD_FORMATS = ["image", "video", "carousel", "text"]
CTAS = ["Shop Now", "Learn More", "Sign Up", "Get Demo", "Start Free Trial", "Subscribe"]
HEADLINE_TEMPLATES = [
    "{product} — {benefit}",
    "{benefit} with {product}",
    "New: {product}. {benefit}",
    "{season} Sale: {product}",
    "Why teams choose {product}",
]
BENEFITS = [
    "Save 20% today",
    "Built for growing teams",
    "Setup in minutes",
    "Trusted by 10,000+ brands",
    "No credit card required",
    "Cancel anytime",
]
COUNTRIES = [
    ("US", 0.42),
    ("GB", 0.13),
    ("DE", 0.11),
    ("IN", 0.10),
    ("CA", 0.08),
    ("AU", 0.06),
    ("FR", 0.06),
    ("BR", 0.04),
]
AGE_BANDS = [("18-24", 0.14), ("25-34", 0.33), ("35-44", 0.27), ("45-54", 0.16), ("55+", 0.10)]
LIFECYCLE = [("lead", 0.38), ("mql", 0.22), ("sql", 0.12), ("customer", 0.21), ("churned", 0.07)]
DEVICES = [("mobile", 0.58), ("desktop", 0.34), ("tablet", 0.08)]
BROWSERS = [("Chrome", 0.55), ("Safari", 0.24), ("Firefox", 0.08), ("Edge", 0.08), ("Other", 0.05)]
OSES = [("iOS", 0.34), ("Android", 0.30), ("Windows", 0.22), ("macOS", 0.14)]
PLACEMENTS = ["feed", "stories", "search_top", "sidebar", "in_article", "video_preroll"]
EVENT_TYPES = [("impression", 0.78), ("click", 0.15), ("video_view", 0.05), ("conversion", 0.02)]
# engagement seconds per event type — the discriminator showcase
ENGAGEMENT = {
    "impression": (0.2, 2.0),
    "click": (5.0, 30.0),
    "video_view": (10.0, 120.0),
    "conversion": (30.0, 300.0),
}
CONVERSION_TYPES = [("purchase", 0.55), ("signup", 0.30), ("demo_request", 0.15)]
# Conversions depend on the customer's lifecycle stage — the cross-table
# conditioning demo (customers.lifecycle_stage -> conversions.*): later-stage
# customers buy more and spend more.
STAGE_CONVERSION = {
    "customer": {
        "types": [("purchase", 0.80), ("signup", 0.10), ("demo_request", 0.10)],
        "mu": 4.9,
    },
    "sql": {"types": [("purchase", 0.45), ("signup", 0.25), ("demo_request", 0.30)], "mu": 4.3},
    "mql": {"types": [("purchase", 0.15), ("signup", 0.50), ("demo_request", 0.35)], "mu": 3.6},
    "lead": {"types": [("purchase", 0.05), ("signup", 0.75), ("demo_request", 0.20)], "mu": 3.2},
    "churned": {"types": [("purchase", 0.05), ("signup", 0.85), ("demo_request", 0.10)], "mu": 2.8},
}
FIRST_NAMES = [
    "ava",
    "liam",
    "maya",
    "noah",
    "zoe",
    "ethan",
    "ines",
    "kai",
    "lena",
    "omar",
    "priya",
    "sam",
    "tara",
    "victor",
    "wren",
    "yuki",
]
LAST_NAMES = [
    "nguyen",
    "garcia",
    "smith",
    "patel",
    "mueller",
    "rossi",
    "kim",
    "silva",
    "dubois",
    "okafor",
    "ivanov",
    "tanaka",
    "brown",
    "haddad",
]
EMAIL_DOMAINS = ["gmail.com", "outlook.com", "yahoo.com", "proton.me", "icloud.com"]

YEAR_START = datetime(2025, 1, 1)
YEAR_DAYS = 365


def pick(weighted: list[tuple[str, float]]) -> str:
    r = rng.random()
    acc = 0.0
    for value, w in weighted:
        acc += w
        if r < acc:
            return value
    return weighted[-1][0]


def zipf_weights(n: int, alpha: float = 1.1) -> list[float]:
    raw = [1.0 / (i + 1) ** alpha for i in range(n)]
    order = list(range(n))
    rng.shuffle(order)  # hot items in random positions
    total = sum(raw)
    out = [0.0] * n
    for pos, w in zip(order, raw, strict=True):
        out[pos] = w / total
    return out


def ts(day_offset: float) -> str:
    return (YEAR_START + timedelta(days=day_offset)).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Source database
# ---------------------------------------------------------------------------

N_CAMPAIGNS = 60
N_ADS = 420
N_CUSTOMERS = 5_000
N_EVENTS = 120_000
N_CONVERSIONS = 6_000

COLUMN_TYPES: dict[str, dict[str, tuple[str, bool, bool]]] = {
    # table -> column -> (canonical_type, is_nullable, is_primary_key)
    "channels": {
        "channel_id": ("INTEGER", False, True),
        "channel_name": ("VARCHAR", False, False),
        "channel_type": ("VARCHAR", False, False),
        "cost_model": ("VARCHAR", False, False),
    },
    "campaigns": {
        "campaign_id": ("INTEGER", False, True),
        "channel_id": ("INTEGER", False, False),
        "campaign_name": ("VARCHAR", False, False),
        "objective": ("VARCHAR", False, False),
        "status": ("VARCHAR", False, False),
        "daily_budget": ("FLOAT", False, False),
        "start_date": ("DATE", False, False),
        "end_date": ("DATE", False, False),
        "utm_code": ("VARCHAR", False, False),
    },
    "ads": {
        "ad_id": ("INTEGER", False, True),
        "campaign_id": ("INTEGER", False, False),
        "ad_format": ("VARCHAR", False, False),
        "headline": ("VARCHAR", False, False),
        "cta": ("VARCHAR", False, False),
        "landing_page": ("VARCHAR", False, False),
    },
    "customers": {
        "customer_id": ("INTEGER", False, True),
        "email": ("VARCHAR", False, False),
        "full_name": ("VARCHAR", False, False),
        "country": ("VARCHAR", False, False),
        "age_band": ("VARCHAR", False, False),
        "lifecycle_stage": ("VARCHAR", False, False),
        "acquisition_channel_id": ("INTEGER", False, False),
        "signup_date": ("DATE", False, False),
        "marketing_opt_in": ("BOOLEAN", False, False),
    },
    "ad_events": {
        "event_id": ("INTEGER", False, True),
        "ad_id": ("INTEGER", False, False),
        "customer_id": ("INTEGER", True, False),
        "event_type": ("VARCHAR", False, False),
        "event_ts": ("TIMESTAMP", False, False),
        "device": ("VARCHAR", False, False),
        "engagement_seconds": ("FLOAT", False, False),
        "properties": ("VARIANT", True, False),
    },
    "conversions": {
        "conversion_id": ("INTEGER", False, True),
        "customer_id": ("INTEGER", False, False),
        "campaign_id": ("INTEGER", False, False),
        "conversion_type": ("VARCHAR", False, False),
        "conversion_ts": ("TIMESTAMP", False, False),
        "revenue": ("FLOAT", True, False),
        "attributed": ("BOOLEAN", False, False),
    },
    "campaign_daily_spend": {
        "spend_id": ("INTEGER", False, True),
        "campaign_id": ("INTEGER", False, False),
        "spend_date": ("DATE", False, False),
        "impressions": ("INTEGER", False, False),
        "clicks": ("INTEGER", False, False),
        "spend": ("FLOAT", False, False),
    },
}


def build_source_db(path: Path) -> dict[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    cur = conn.cursor()

    cur.executescript("""
        CREATE TABLE channels (
            channel_id INTEGER PRIMARY KEY, channel_name TEXT NOT NULL,
            channel_type TEXT NOT NULL, cost_model TEXT NOT NULL);
        CREATE TABLE campaigns (
            campaign_id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL REFERENCES channels(channel_id),
            campaign_name TEXT NOT NULL, objective TEXT NOT NULL,
            status TEXT NOT NULL, daily_budget REAL NOT NULL,
            start_date TEXT NOT NULL, end_date TEXT NOT NULL,
            utm_code TEXT NOT NULL UNIQUE);
        CREATE TABLE ads (
            ad_id INTEGER PRIMARY KEY,
            campaign_id INTEGER NOT NULL REFERENCES campaigns(campaign_id),
            ad_format TEXT NOT NULL, headline TEXT NOT NULL,
            cta TEXT NOT NULL, landing_page TEXT NOT NULL);
        CREATE TABLE customers (
            customer_id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL, country TEXT NOT NULL,
            age_band TEXT NOT NULL, lifecycle_stage TEXT NOT NULL,
            acquisition_channel_id INTEGER NOT NULL REFERENCES channels(channel_id),
            signup_date TEXT NOT NULL, marketing_opt_in INTEGER NOT NULL);
        CREATE TABLE ad_events (
            event_id INTEGER PRIMARY KEY,
            ad_id INTEGER NOT NULL REFERENCES ads(ad_id),
            customer_id INTEGER REFERENCES customers(customer_id),
            event_type TEXT NOT NULL, event_ts TEXT NOT NULL,
            device TEXT NOT NULL, engagement_seconds REAL NOT NULL,
            properties TEXT);
        CREATE TABLE conversions (
            conversion_id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
            campaign_id INTEGER NOT NULL REFERENCES campaigns(campaign_id),
            conversion_type TEXT NOT NULL, conversion_ts TEXT NOT NULL,
            revenue REAL, attributed INTEGER NOT NULL);
        CREATE TABLE campaign_daily_spend (
            spend_id INTEGER PRIMARY KEY,
            campaign_id INTEGER NOT NULL REFERENCES campaigns(campaign_id),
            spend_date TEXT NOT NULL, impressions INTEGER NOT NULL,
            clicks INTEGER NOT NULL, spend REAL NOT NULL,
            UNIQUE (campaign_id, spend_date));
        CREATE TABLE _chitral_column_types (
            table_name TEXT, column_name TEXT, data_type TEXT,
            is_nullable TEXT, is_primary_key TEXT);
    """)

    for table, cols in COLUMN_TYPES.items():
        cur.executemany(
            "INSERT INTO _chitral_column_types VALUES (?,?,?,?,?)",
            [
                (table, col, dtype, "YES" if nullable else "NO", "TRUE" if pk else "FALSE")
                for col, (dtype, nullable, pk) in cols.items()
            ],
        )

    # -- channels ----------------------------------------------------------
    cur.executemany(
        "INSERT INTO channels VALUES (?,?,?,?)",
        [(i + 1, n, t, c) for i, (n, t, c) in enumerate(CHANNELS)],
    )

    # -- campaigns (start <= end; budget by objective) ----------------------
    campaigns = []
    for cid in range(1, N_CAMPAIGNS + 1):
        channel_id = rng.randint(1, len(CHANNELS))
        objective = rng.choice(OBJECTIVES)
        season = rng.choice(SEASONS)
        product = rng.choice(PRODUCTS)
        start = rng.randint(0, YEAR_DAYS - 45)
        duration = rng.randint(14, 120)
        end = min(start + duration, YEAR_DAYS - 1)
        budget = round(rng.lognormvariate(5.5, 0.8), 2)  # ~$250 median/day
        status = "completed" if end < 280 else "active" if rng.random() < 0.75 else "paused"
        campaigns.append(
            (
                cid,
                channel_id,
                f"{season} {product} {objective.title()} {2025}",
                objective,
                status,
                budget,
                (YEAR_START + timedelta(days=start)).strftime("%Y-%m-%d"),
                (YEAR_START + timedelta(days=end)).strftime("%Y-%m-%d"),
                f"CMP-{cid:03d}-{rng.randint(10000, 99999)}",
            )
        )
    cur.executemany("INSERT INTO campaigns VALUES (?,?,?,?,?,?,?,?,?)", campaigns)

    # -- ads ----------------------------------------------------------------
    ads = []
    for ad_id in range(1, N_ADS + 1):
        campaign_id = rng.randint(1, N_CAMPAIGNS)
        product = rng.choice(PRODUCTS)
        headline = rng.choice(HEADLINE_TEMPLATES).format(
            product=product,
            benefit=rng.choice(BENEFITS),
            season=rng.choice(SEASONS),
        )
        slug = product.lower().replace(" ", "-").replace("/", "")
        ads.append(
            (
                ad_id,
                campaign_id,
                pick([(f, 0.25) for f in AD_FORMATS]),
                headline,
                rng.choice(CTAS),
                f"https://shop.example.com/{slug}?ad={ad_id}",
            )
        )
    cur.executemany("INSERT INTO ads VALUES (?,?,?,?,?,?)", ads)

    # -- customers (unique emails) -------------------------------------------
    customers = []
    seen_emails: set[str] = set()
    for cust_id in range(1, N_CUSTOMERS + 1):
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        email = f"{first}.{last}{cust_id}@{rng.choice(EMAIL_DOMAINS)}"
        assert email not in seen_emails
        seen_emails.add(email)
        customers.append(
            (
                cust_id,
                email,
                f"{first.title()} {last.title()}",
                pick(COUNTRIES),
                pick(AGE_BANDS),
                pick(LIFECYCLE),
                rng.randint(1, len(CHANNELS)),
                (YEAR_START + timedelta(days=rng.randint(-400, 300))).strftime("%Y-%m-%d"),
                1 if rng.random() < 0.62 else 0,
            )
        )
    cur.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?,?,?,?)", customers)

    # -- ad_events: zipf-hot ads, shared customer hotness, JSON properties --
    ad_w = zipf_weights(N_ADS)
    cust_w = zipf_weights(N_CUSTOMERS, alpha=0.9)
    ad_ids = rng.choices(range(1, N_ADS + 1), weights=ad_w, k=N_EVENTS)
    cust_ids = rng.choices(range(1, N_CUSTOMERS + 1), weights=cust_w, k=N_EVENTS)

    events = []
    for event_id in range(1, N_EVENTS + 1):
        etype = pick(EVENT_TYPES)
        lo, hi = ENGAGEMENT[etype]
        anonymous = rng.random() < 0.30
        props = None
        if rng.random() < 0.90:
            obj = {
                "browser": pick(BROWSERS),
                "os": pick(OSES),
                "placement": rng.choice(PLACEMENTS),
                # polymorphic on purpose: int on ~40% of rows, string otherwise
                "code": (
                    rng.randint(1000, 9999)
                    if rng.random() < 0.4
                    else f"C-{rng.randint(1000, 9999)}"
                ),
            }
            if rng.random() < 0.35:
                obj["scroll_depth"] = round(rng.random(), 2)
            props = json.dumps(obj)
        events.append(
            (
                event_id,
                ad_ids[event_id - 1],
                None if anonymous else cust_ids[event_id - 1],
                etype,
                ts(rng.random() * YEAR_DAYS),
                pick(DEVICES),
                round(rng.uniform(lo, hi), 1),
                props,
            )
        )
    cur.executemany("INSERT INTO ad_events VALUES (?,?,?,?,?,?,?,?)", events)

    # -- conversions: SAME customer hotness as events (correlated fan-out),
    #    with type mix + revenue conditioned on the customer's lifecycle
    #    stage (the cross-table conditioning demo) --
    conversions = []
    conv_custs = rng.choices(range(1, N_CUSTOMERS + 1), weights=cust_w, k=N_CONVERSIONS)
    for conv_id in range(1, N_CONVERSIONS + 1):
        cust_id = conv_custs[conv_id - 1]
        stage = customers[cust_id - 1][5]  # lifecycle_stage
        profile = STAGE_CONVERSION.get(stage, {"types": CONVERSION_TYPES, "mu": 4.2})
        ctype = pick(profile["types"])
        revenue = round(rng.lognormvariate(profile["mu"], 0.5), 2) if ctype == "purchase" else None
        conversions.append(
            (
                conv_id,
                cust_id,
                rng.randint(1, N_CAMPAIGNS),
                ctype,
                ts(rng.random() * YEAR_DAYS),
                revenue,
                1 if rng.random() < 0.8 else 0,
            )
        )
    cur.executemany("INSERT INTO conversions VALUES (?,?,?,?,?,?,?)", conversions)

    # -- campaign_daily_spend: one row per campaign per active day ----------
    spend_rows = []
    spend_id = 1
    for cid, _, _, _, _, budget, start_s, end_s, _ in campaigns:
        start_d = date.fromisoformat(start_s)
        end_d = date.fromisoformat(end_s)
        day = start_d
        while day <= end_d:
            impressions = max(50, int(rng.lognormvariate(7.5, 0.9)))
            ctr = rng.uniform(0.005, 0.06)
            clicks = min(impressions, int(impressions * ctr))
            spend_rows.append(
                (
                    spend_id,
                    cid,
                    day.isoformat(),
                    impressions,
                    clicks,
                    round(min(budget * rng.uniform(0.5, 1.0), budget), 2),
                )
            )
            spend_id += 1
            day += timedelta(days=1)
    cur.executemany(
        "INSERT INTO campaign_daily_spend VALUES (?,?,?,?,?,?)",
        spend_rows,
    )

    conn.commit()
    counts = {
        t: cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        for t in COLUMN_TYPES
    }
    conn.close()
    return counts


# ---------------------------------------------------------------------------
# Canvas metadata (app DB)
# ---------------------------------------------------------------------------

# table -> (dataset type, grid position, synthesis_config)
DATASETS = {
    "channels": ("dimension", (0, 0), None),
    "campaigns": (
        "dimension",
        (1, 0),
        {
            "ordering_rules": [{"lower": "start_date", "higher": "end_date"}],
        },
    ),
    "ads": ("dimension", (2, 0), None),
    "customers": ("dimension", (0, 1), None),
    "ad_events": (
        "fact",
        (1, 1),
        {
            "discriminator_column": "event_type",
        },
    ),
    "conversions": ("fact", (2, 1), None),
    "campaign_daily_spend": (
        "fact",
        (3, 0),
        {
            "ordering_rules": [{"lower": "clicks", "higher": "impressions"}],
            "composite_unique_keys": [["campaign_id", "spend_date"]],
        },
    ),
}

# (parent, parent_col, child, child_col, correlated_fanout, conditioning_col)
RELATIONSHIPS = [
    ("channels", "channel_id", "campaigns", "channel_id", False, None),
    ("channels", "channel_id", "customers", "acquisition_channel_id", False, None),
    ("campaigns", "campaign_id", "ads", "campaign_id", False, None),
    ("campaigns", "campaign_id", "conversions", "campaign_id", False, None),
    ("campaigns", "campaign_id", "campaign_daily_spend", "campaign_id", False, None),
    ("ads", "ad_id", "ad_events", "ad_id", False, None),
    # a busy customer is busy everywhere: share fan-out hotness
    ("customers", "customer_id", "ad_events", "customer_id", True, None),
    # conversions inherit the customer's lifecycle-stage distributions
    ("customers", "customer_id", "conversions", "customer_id", True, "lifecycle_stage"),
]

GRID_X, GRID_Y = 340, 260


def reset_canvas(*, reset_program_state: bool = False) -> tuple[int, int]:
    """Wipe existing datasets/relationships, register the marketing schema."""
    from app.core.database import SessionLocal, init_db
    from app.crud import crud
    from app.models import (
        Dataset,
        Field,
        GenerationExecutionEvent,
        GenerationExecutionRecord,
        GenerationSpecRecord,
        GenerationSpecVersion,
        Relationship,
    )
    from app.schemas.dataset import DatasetCreate, FieldSchema, SynthesisConfigSchema
    from app.schemas.relationship import ColumnPairSchema, RelationshipCreate

    init_db()
    db = SessionLocal()
    try:
        removed = db.query(Dataset).count()
        if reset_program_state:
            # Explicit disposable-test cleanup only. Normal playground seeding
            # preserves immutable specifications and execution history.
            db.query(GenerationExecutionEvent).delete(synchronize_session=False)
            db.query(GenerationExecutionRecord).delete(synchronize_session=False)
            db.query(GenerationSpecVersion).delete(synchronize_session=False)
            db.query(GenerationSpecRecord).delete(synchronize_session=False)
        db.query(Field).delete()
        db.query(Dataset).delete()
        db.query(Relationship).delete()
        db.commit()

        name_to_id: dict[str, str] = {}
        for table, (ds_type, (gx, gy), config) in DATASETS.items():
            fields = [
                FieldSchema(
                    name=col,
                    data_type=dtype,
                    is_primary_key=pk,
                    position=i,
                )
                for i, (col, (dtype, _nullable, pk)) in enumerate(
                    COLUMN_TYPES[table].items(),
                )
            ]
            ds = crud.create_dataset(
                db,
                DatasetCreate(
                    name=table,
                    type=ds_type,
                    description=f"Marketing seed — {table.replace('_', ' ')}",
                    owner="growth-team",
                    fields=fields,
                    position_x=80 + gx * GRID_X,
                    position_y=80 + gy * GRID_Y,
                    synthesis_config=(SynthesisConfigSchema(**config) if config else None),
                ),
            )
            name_to_id[table] = ds.id

        for parent, p_col, child, c_col, correlated, cond_col in RELATIONSHIPS:
            crud.create_relationship(
                db,
                RelationshipCreate(
                    source_id=name_to_id[parent],
                    target_id=name_to_id[child],
                    source_handle=f"col-{p_col}-source",
                    target_handle=f"col-{c_col}-target",
                    relationship_type="one_to_many",
                    column_pairs=[
                        ColumnPairSchema(
                            source_column=p_col,
                            target_column=c_col,
                            role="join_key",
                        )
                    ],
                    correlated_fanout=correlated,
                    conditioning_column=cond_col,
                ),
            )
        return removed, len(DATASETS)
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-only", action="store_true", help="only build data/marketing_seed.db"
    )
    parser.add_argument(
        "--canvas-only", action="store_true", help="only reset the app canvas metadata"
    )
    parser.add_argument(
        "--reset-program-state",
        action="store_true",
        help="also wipe generation specs/jobs in an explicitly disposable test database",
    )
    args = parser.parse_args()

    if not args.canvas_only:
        counts = build_source_db(SOURCE_DB)
        print(f"✅ Source database: {SOURCE_DB}")
        for table, count in counts.items():
            print(f"   {table:<22} {count:>8,} rows")

    if not args.source_only:
        removed, created = reset_canvas(reset_program_state=args.reset_program_state)
        print(
            f"✅ Canvas reset: removed {removed} old dataset(s), "
            f"created {created} marketing dataset(s) + "
            f"{len(RELATIONSHIPS)} relationship(s)"
        )
        print(
            "   Fidelity config: campaigns(start<=end), "
            "campaign_daily_spend(clicks<=impressions, "
            "unique campaign_id+spend_date), ad_events(event_type "
            "discriminator), customers fan-out correlated, "
            "conversions conditioned on customers.lifecycle_stage"
        )


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
