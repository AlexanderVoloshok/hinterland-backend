"""Find candidate spelling variants of airline names and export them for review."""

import csv
import unicodedata
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

from sqlalchemy import text
from src.sql_utils import read_sql
from src.config import CONFIG


AIRLINE_COUNTS_SQL = """
    SELECT airline::text AS airline, count(*) AS occurrences
    FROM wikipedia.airlines_and_destinations
    WHERE airline IS NOT NULL AND btrim(airline::text) <> ''
    GROUP BY airline::text
"""

CSV_COLUMNS = (
    "airline_a", "occurrences_a", "airline_b", "occurrences_b",
    "similarity_pct", "match_type",
)


def _name_parts(name):
    normalized = unicodedata.normalize("NFKD", name.casefold())
    parts = "".join(
        char if char.isalnum() else " " for char in normalized
        if not unicodedata.category(char).startswith("M")
    ).split()
    return parts


def _initialism_matches(short_name, short_key, long_parts):
    stripped = short_name.strip()
    return (
        3 <= len(short_key) <= 6
        and stripped.isupper()
        and len(long_parts) == len(short_key)
        and short_key == "".join(part[0] for part in long_parts)
    )


def find_airline_variants(airline_counts, threshold=80.0):
    """Return directly matching pairs from (original name, row count) records."""
    names = []
    for name, count in sorted(airline_counts, key=lambda row: (-row[1], row[0])):
        parts = _name_parts(name)
        if parts:
            names.append((name, count, parts, "".join(parts)))

    candidates = []
    for (a, count_a, parts_a, key_a), (b, count_b, parts_b, key_b) in combinations(names, 2):
        if a == b:
            continue

        if key_a == key_b:
            score, match_type = 100.0, "normalized_equal"
        elif (_initialism_matches(a, key_a, parts_b)
              or _initialism_matches(b, key_b, parts_a)):
            score, match_type = None, "initialism"
        else:
            # Even a perfect alignment of the shorter string cannot exceed this bound.
            max_score = 200 * min(len(key_a), len(key_b)) / (len(key_a) + len(key_b))
            if max_score < threshold:
                continue
            score = 100 * (
                SequenceMatcher(None, key_a, key_b, autojunk=False).ratio()
                + SequenceMatcher(None, key_b, key_a, autojunk=False).ratio()
            ) / 2
            if score < threshold:
                continue
            match_type = "fuzzy"

        candidates.append((
            a, count_a, b, count_b, round(score, 2) if score is not None else None, match_type,
        ))

    return sorted(candidates, key=lambda row: (row[4] is None, -(row[4] or 0), -row[1], -row[3], row[0], row[2]))


def export_airline_variants(output_path="airline_variants.csv", threshold=80.0):
    counts = read_sql(text(AIRLINE_COUNTS_SQL), params={})
    candidates = find_airline_variants(
        counts[["airline", "occurrences"]].itertuples(index=False, name=None),
        threshold=threshold,
    )

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_COLUMNS)
        writer.writerows(candidates)

    return len(candidates)


def main():
    output = f"{CONFIG.DATA_SAVE_FOLDER}/airlines_mismatch.csv"
    threshold = 87
    count = export_airline_variants(output, threshold)
    print(f"Candidate pairs: {count}. CSV: {output}")


if __name__ == "__main__":
    main()
