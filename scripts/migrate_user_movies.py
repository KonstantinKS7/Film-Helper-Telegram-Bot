from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import resolve_database_path  # noqa: E402
from app.recommender_settings import (  # noqa: E402
    MOVIE_RATING_MAX,
    MOVIE_RATING_MIN,
)
LEGACY_TABLES = {
    "watched": ("watched_movies", "watched_at"),
    "disliked": ("disliked_movies", "disliked_at"),
    "planned": ("planned_movies", "planned_at"),
}
STATUS_PRIORITY = {"planned": 1, "disliked": 2, "watched": 3}
CONFLICT_STATUS_ORDER = ("watched", "disliked", "planned")


@dataclass(frozen=True)
class MigrationReport:
    database_path: Path
    source_records: int
    migrated_records: int
    conflicts: int
    conflict_types: dict[str, int]
    renamed_tables: tuple[str, ...]
    already_applied: bool


def migrate_database(database_path: str | Path) -> MigrationReport:
    path = resolve_database_path(database_path)
    if not path.exists():
        raise FileNotFoundError(f"Database file does not exist: {path}")

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        originals = {
            status: table_name
            for status, (table_name, _) in LEGACY_TABLES.items()
            if _table_exists(connection, table_name)
        }
        backups = {
            status: f"{table_name}_backup"
            for status, (table_name, _) in LEGACY_TABLES.items()
            if _table_exists(connection, f"{table_name}_backup")
        }

        if originals and backups:
            raise RuntimeError(
                "Found both original and backup legacy tables; "
                "refusing to guess the state of a partial migration"
            )

        source_tables = originals or backups
        user_movies_existed = _table_exists(connection, "user_movies")
        already_applied = bool(backups and user_movies_existed)
        records, source_records, conflict_types = _collect_records(
            connection,
            source_tables,
        )

        renamed_tables: list[str] = []
        with connection:
            _create_user_movies_table(connection)
            if not already_applied:
                _upsert_records(connection, records)
                for status, table_name in originals.items():
                    backup_name = f"{table_name}_backup"
                    connection.execute(
                        f'ALTER TABLE "{table_name}" RENAME TO "{backup_name}"'
                    )
                    renamed_tables.append(backup_name)

        migrated_records = connection.execute(
            "SELECT COUNT(*) FROM user_movies"
        ).fetchone()[0]

    return MigrationReport(
        database_path=path,
        source_records=source_records,
        migrated_records=migrated_records,
        conflicts=sum(conflict_types.values()),
        conflict_types=dict(conflict_types),
        renamed_tables=tuple(renamed_tables),
        already_applied=already_applied,
    )


def _collect_records(
    connection: sqlite3.Connection,
    source_tables: dict[str, str],
) -> tuple[dict[tuple[int, int], dict[str, object]], int, Counter[str]]:
    selected: dict[tuple[int, int], dict[str, object]] = {}
    statuses_by_movie: defaultdict[tuple[int, int], set[str]] = defaultdict(set)
    timestamps_by_movie: defaultdict[tuple[int, int], list[str]] = defaultdict(list)
    source_records = 0

    for status in ("planned", "disliked", "watched"):
        table_name = source_tables.get(status)
        if table_name is None:
            continue

        _, timestamp_column = LEGACY_TABLES[status]
        rating_column = ", rating" if status == "watched" else ""
        rows = connection.execute(
            f'SELECT user_id, tmdb_id{rating_column}, "{timestamp_column}" '
            f'FROM "{table_name}"'
        ).fetchall()
        source_records += len(rows)

        for row in rows:
            user_id = int(row[0])
            tmdb_id = int(row[1])
            rating = _normalize_rating(row[2]) if status == "watched" else None
            timestamp = row[3] if status == "watched" else row[2]
            key = (user_id, tmdb_id)
            statuses_by_movie[key].add(status)
            if timestamp:
                timestamps_by_movie[key].append(str(timestamp))

            current = selected.get(key)
            if current is None or STATUS_PRIORITY[status] > STATUS_PRIORITY[str(current["status"])]:
                selected[key] = {
                    "user_id": user_id,
                    "tmdb_id": tmdb_id,
                    "status": status,
                    "rating": rating,
                }

    now = datetime.now(timezone.utc).isoformat()
    for key, record in selected.items():
        timestamps = timestamps_by_movie[key]
        record["added_at"] = min(timestamps) if timestamps else now
        record["updated_at"] = max(timestamps) if timestamps else now

    conflict_types: Counter[str] = Counter()
    for statuses in statuses_by_movie.values():
        if len(statuses) <= 1:
            continue
        conflict_name = "+".join(
            status for status in CONFLICT_STATUS_ORDER if status in statuses
        )
        conflict_types[conflict_name] += 1

    return selected, source_records, conflict_types


def _normalize_rating(raw_rating: object) -> int:
    if raw_rating is None:
        raise ValueError("Watched movie has no rating")
    numeric_rating = float(raw_rating)
    integer_rating = int(numeric_rating)
    if (
        numeric_rating != integer_rating
        or integer_rating < MOVIE_RATING_MIN
        or integer_rating > MOVIE_RATING_MAX
    ):
        raise ValueError(
            f"Cannot preserve non-integer or out-of-range watched rating: {raw_rating}"
        )
    return integer_rating


def _upsert_records(
    connection: sqlite3.Connection,
    records: dict[tuple[int, int], dict[str, object]],
) -> None:
    connection.executemany(
        """
        INSERT INTO user_movies (
            user_id,
            tmdb_id,
            status,
            rating,
            added_at,
            updated_at
        )
        VALUES (
            :user_id,
            :tmdb_id,
            :status,
            :rating,
            :added_at,
            :updated_at
        )
        ON CONFLICT(user_id, tmdb_id) DO UPDATE SET
            status = excluded.status,
            rating = excluded.rating,
            added_at = MIN(user_movies.added_at, excluded.added_at),
            updated_at = MAX(user_movies.updated_at, excluded.updated_at)
        """,
        records.values(),
    )


def _create_user_movies_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE TABLE IF NOT EXISTS user_movies (
            user_id INTEGER NOT NULL,
            tmdb_id INTEGER NOT NULL,
            status VARCHAR(16) NOT NULL,
            rating INTEGER,
            added_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, tmdb_id),
            CONSTRAINT fk_user_movies_user
                FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            CONSTRAINT ck_user_movies_status
                CHECK (status IN ('planned', 'watched', 'disliked')),
            CONSTRAINT ck_user_movies_rating_for_status
                CHECK (
                    (
                        status = 'watched'
                        AND rating IS NOT NULL
                        AND rating BETWEEN {MOVIE_RATING_MIN} AND {MOVIE_RATING_MAX}
                        AND rating = CAST(rating AS INTEGER)
                    )
                    OR (
                        status IN ('planned', 'disliked')
                        AND rating IS NULL
                    )
                )
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_user_movies_user_status
        ON user_movies (user_id, status)
        """
    )


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _print_report(report: MigrationReport) -> None:
    print(f"Database: {report.database_path}")
    print(f"Already applied: {'yes' if report.already_applied else 'no'}")
    print(f"Source records: {report.source_records}")
    print(f"Rows in user_movies: {report.migrated_records}")
    print(f"Conflicts: {report.conflicts}")
    if report.conflict_types:
        for conflict_type, count in sorted(report.conflict_types.items()):
            print(f"  {conflict_type}: {count}")
    else:
        print("  none")
    if report.renamed_tables:
        print("Renamed legacy tables:")
        for table_name in report.renamed_tables:
            print(f"  {table_name}")
    else:
        print("Renamed legacy tables: none")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate watched/planned/disliked tables into user_movies."
    )
    parser.add_argument(
        "--database-path",
        default=os.getenv("DATABASE_PATH", "filmhelper.db"),
        help="SQLite file path, resolved from the project root when relative.",
    )
    args = parser.parse_args()
    _print_report(migrate_database(args.database_path))


if __name__ == "__main__":
    main()
