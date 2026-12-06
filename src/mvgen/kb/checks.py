"""Checks on the seed CSVs before anything is imported or generated."""
from __future__ import annotations

from dataclasses import dataclass

from .loader import KBTable, split_ids

OPTIONAL_COLUMN_FIELDS = (
    "name_column",
    "weight_column",
    "allowed_genres_column",
    "world_column",
    "original_column",
    "status_column",
    "kind_column",
    "rule_type_column",
    "subject_column",
    "value_column",
    "text_column",
)


@dataclass
class Issue:
    level: str  # "error" or "warning"
    table: str
    message: str
    row: int | None = None  # 1-based data row (header is row 0)

    def __str__(self) -> str:
        where = f"{self.table}" + (f" row {self.row}" if self.row else "")
        return f"[{self.level.upper()}] {where}: {self.message}"


def check_tables(tables: dict[str, KBTable]) -> list[Issue]:
    issues: list[Issue] = []
    ids: dict[str, set[str]] = {}

    for name, t in tables.items():
        if t.error:
            issues.append(Issue("error", name, t.error))
            continue
        if t.encoding and t.encoding != "utf-8":
            issues.append(Issue("warning", name, f"read as {t.encoding}; save it as UTF-8 to be safe"))
        if t.schema.id_column not in t.columns:
            issues.append(
                Issue("error", name, f"ID column '{t.schema.id_column}' not found; columns are {t.columns}")
            )
            continue
        for field in OPTIONAL_COLUMN_FIELDS:
            col = getattr(t.schema, field)
            if col and col not in t.columns:
                issues.append(Issue("warning", name, f"{field} '{col}' not found; feature using it is off"))
        for col in t.schema.references:
            if col not in t.columns:
                issues.append(Issue("warning", name, f"reference column '{col}' not found"))
        if not t.rows:
            issues.append(Issue("error", name, "file has no data rows"))

        seen: set[str] = set()
        for i, row in enumerate(t.rows, start=1):
            rid = t.row_id(row)
            if not rid:
                issues.append(Issue("error", name, "empty ID", i))
            elif rid in seen:
                issues.append(Issue("error", name, f"duplicate ID '{rid}'", i))
            seen.add(rid)
            if "_extra" in row:
                issues.append(Issue("warning", name, "row has more cells than the header", i))
        ids[name] = seen

    # Cross-table references
    for name, t in tables.items():
        if t.error or t.schema.id_column not in t.columns:
            continue
        for col, target in t.schema.references.items():
            if col not in t.columns:
                continue
            if target not in ids:
                issues.append(Issue("error", name, f"reference to unknown table '{target}'"))
                continue
            for i, row in enumerate(t.rows, start=1):
                for ref in split_ids(row.get(col, "")):
                    if ref not in ids[target]:
                        issues.append(Issue("error", name, f"{col} '{ref}' not found in {target}", i))

    # Genres file needs at least one genre if it distinguishes kinds
    gf = tables.get("genres_formats")
    if gf and not gf.error and gf.schema.kind_column and gf.schema.kind_column in gf.columns:
        kinds = {r.get(gf.schema.kind_column, "").lower() for r in gf.rows}
        if "genre" not in kinds:
            issues.append(Issue("error", "genres_formats", "no rows with kind 'genre'"))

    # Alternate selves must not point at themselves
    ch = tables.get("characters")
    if ch and not ch.error and ch.schema.original_column in (ch.columns or []):
        for i, row in enumerate(ch.rows, start=1):
            if row.get(ch.schema.original_column) and row.get(ch.schema.original_column) == ch.row_id(row):
                issues.append(Issue("error", "characters", "original_id points to itself", i))

    return issues


def has_errors(issues: list[Issue]) -> bool:
    return any(i.level == "error" for i in issues)
