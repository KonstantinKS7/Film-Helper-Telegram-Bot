from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from scripts.migrate_user_movies import migrate_database


class StatusMigrationTests(unittest.TestCase):
    def test_migration_resolves_conflicts_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "legacy.sqlite3"
            self._create_legacy_database(database_path)

            report = migrate_database(database_path)

            self.assertFalse(report.already_applied)
            self.assertEqual(report.source_records, 7)
            self.assertEqual(report.migrated_records, 4)
            self.assertEqual(report.conflicts, 2)
            self.assertEqual(
                report.conflict_types,
                {
                    "watched+disliked+planned": 1,
                    "watched+planned": 1,
                },
            )
            self.assertEqual(
                set(report.renamed_tables),
                {
                    "watched_movies_backup",
                    "disliked_movies_backup",
                    "planned_movies_backup",
                },
            )

            with closing(sqlite3.connect(database_path)) as connection:
                migrated = {
                    (user_id, tmdb_id): (status, rating)
                    for user_id, tmdb_id, status, rating in connection.execute(
                        """
                        SELECT user_id, tmdb_id, status, rating
                        FROM user_movies
                        """
                    )
                }
                self.assertEqual(migrated[(1, 10)], ("watched", 9))
                self.assertEqual(migrated[(1, 20)], ("watched", 7))
                self.assertEqual(migrated[(1, 30)], ("disliked", None))
                self.assertEqual(migrated[(1, 40)], ("planned", None))
                original_tables = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM sqlite_master
                    WHERE type = 'table'
                      AND name IN (
                          'watched_movies',
                          'disliked_movies',
                          'planned_movies'
                      )
                    """
                ).fetchone()[0]
                self.assertEqual(original_tables, 0)

            repeated_report = migrate_database(database_path)
            self.assertTrue(repeated_report.already_applied)
            self.assertEqual(repeated_report.migrated_records, 4)
            self.assertEqual(repeated_report.conflicts, 2)
            self.assertEqual(repeated_report.renamed_tables, ())

    @staticmethod
    def _create_legacy_database(database_path: Path) -> None:
        with closing(sqlite3.connect(database_path)) as connection:
            connection.executescript(
                """
                CREATE TABLE users (
                    user_id INTEGER PRIMARY KEY
                );
                CREATE TABLE watched_movies (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    tmdb_id INTEGER NOT NULL,
                    rating REAL NOT NULL,
                    watched_at DATETIME NOT NULL
                );
                CREATE TABLE disliked_movies (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    tmdb_id INTEGER NOT NULL,
                    disliked_at DATETIME NOT NULL
                );
                CREATE TABLE planned_movies (
                    user_id INTEGER NOT NULL,
                    tmdb_id INTEGER NOT NULL,
                    planned_at DATETIME NOT NULL,
                    PRIMARY KEY (user_id, tmdb_id)
                );
                """
            )
            connection.execute("INSERT INTO users (user_id) VALUES (1)")
            connection.executemany(
                """
                INSERT INTO watched_movies (
                    user_id,
                    tmdb_id,
                    rating,
                    watched_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    (1, 10, 9, "2026-01-03 00:00:00"),
                    (1, 20, 7, "2026-01-04 00:00:00"),
                ),
            )
            connection.executemany(
                """
                INSERT INTO disliked_movies (
                    user_id,
                    tmdb_id,
                    disliked_at
                )
                VALUES (?, ?, ?)
                """,
                (
                    (1, 10, "2026-01-02 00:00:00"),
                    (1, 30, "2026-01-05 00:00:00"),
                ),
            )
            connection.executemany(
                """
                INSERT INTO planned_movies (
                    user_id,
                    tmdb_id,
                    planned_at
                )
                VALUES (?, ?, ?)
                """,
                (
                    (1, 10, "2026-01-01 00:00:00"),
                    (1, 20, "2026-01-01 00:00:00"),
                    (1, 40, "2026-01-06 00:00:00"),
                ),
            )
            connection.commit()


if __name__ == "__main__":
    unittest.main()
