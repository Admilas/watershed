"""SQLite store for everything the ingest pulls.

Tables
- sites:        canyons, gauges, SNOTEL stations, weather sample points
- observations: one numeric value per (source, site, variable, time, issued_at).
                Observations have issued_at = ''. Forecasts keep issued_at set to
                when they were issued (or fetched), so every forecast run is kept
                and forecast skill can be measured later.
- events:       non-numeric items such as NWS alerts and RopeWiki page facts
- runs:         one row per ingest run with a per-source summary
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import sqlite3
from typing import Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT,
    lat REAL,
    lon REAL,
    elevation_m REAL,
    meta TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS observations (
    source TEXT NOT NULL,
    site_id TEXT NOT NULL,
    variable TEXT NOT NULL,
    time TEXT NOT NULL,
    value REAL,
    unit TEXT,
    is_forecast INTEGER NOT NULL DEFAULT 0,
    issued_at TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source, site_id, variable, time, issued_at)
);
CREATE INDEX IF NOT EXISTS obs_site_var_time ON observations (site_id, variable, time);
CREATE TABLE IF NOT EXISTS events (
    source TEXT NOT NULL,
    site_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    time TEXT,
    payload TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source, site_id, kind, key)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    summary TEXT
);
"""


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


@dataclasses.dataclass
class Obs:
    source: str
    site_id: str
    variable: str
    time: str  # ISO 8601, UTC
    value: Optional[float]
    unit: str
    is_forecast: bool = False
    issued_at: str = ""


@dataclasses.dataclass
class Site:
    id: str
    kind: str  # canyon | usgs_gauge | snotel | weather_point
    name: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    elevation_m: Optional[float] = None
    meta: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Event:
    source: str
    site_id: str
    kind: str
    key: str
    time: Optional[str]
    payload: dict


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def upsert_sites(self, sites: Iterable[Site]) -> int:
        rows = [(s.id, s.kind, s.name, s.lat, s.lon, s.elevation_m, json.dumps(s.meta), utcnow()) for s in sites]
        self.db.executemany(
            """INSERT INTO sites VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, name=excluded.name,
                 lat=COALESCE(excluded.lat, lat), lon=COALESCE(excluded.lon, lon),
                 elevation_m=COALESCE(excluded.elevation_m, elevation_m),
                 meta=excluded.meta, updated_at=excluded.updated_at""",
            rows,
        )
        self.db.commit()
        return len(rows)

    def add_observations(self, obs: Iterable[Obs]) -> int:
        now = utcnow()
        rows = [
            (o.source, o.site_id, o.variable, o.time, o.value, o.unit, int(o.is_forecast), o.issued_at, now)
            for o in obs
        ]
        # Observations get revised (provisional USGS data, late radar), so newer wins.
        self.db.executemany(
            """INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(source, site_id, variable, time, issued_at) DO UPDATE SET
                 value=excluded.value, unit=excluded.unit, fetched_at=excluded.fetched_at""",
            rows,
        )
        self.db.commit()
        return len(rows)

    def add_events(self, events: Iterable[Event]) -> int:
        now = utcnow()
        rows = [(e.source, e.site_id, e.kind, e.key, e.time, json.dumps(e.payload), now) for e in events]
        self.db.executemany(
            """INSERT INTO events VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(source, site_id, kind, key) DO UPDATE SET
                 time=excluded.time, payload=excluded.payload, fetched_at=excluded.fetched_at""",
            rows,
        )
        self.db.commit()
        return len(rows)

    def start_run(self) -> int:
        cur = self.db.execute("INSERT INTO runs (started_at) VALUES (?)", (utcnow(),))
        self.db.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, summary: dict) -> None:
        self.db.execute("UPDATE runs SET finished_at=?, summary=? WHERE id=?", (utcnow(), json.dumps(summary), run_id))
        self.db.commit()

    def get_site(self, site_id: str) -> Optional[Site]:
        row = self.db.execute("SELECT id, kind, name, lat, lon, elevation_m, meta FROM sites WHERE id=?", (site_id,)).fetchone()
        if not row:
            return None
        return Site(row[0], row[1], row[2], row[3], row[4], row[5], json.loads(row[6] or "{}"))

    def latest(self, site_id: str, variable: str, source: Optional[str] = None):
        q = "SELECT time, value, unit, source FROM observations WHERE site_id=? AND variable=? AND is_forecast=0"
        args: list = [site_id, variable]
        if source:
            q += " AND source=?"
            args.append(source)
        return self.db.execute(q + " ORDER BY time DESC LIMIT 1", args).fetchone()
