"""Read the seed CSVs described in config/kb_schema.yaml."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from ..config import KBSchema, TableSchema

ENCODINGS = ("utf-8", "utf-8-sig", "cp1252")


@dataclass
class KBTable:
    name: str
    schema: TableSchema
    path: Path | None
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, str]] = field(default_factory=list)
    encoding: str | None = None
    error: str | None = None

    def row_id(self, row: dict[str, str]) -> str:
        return (row.get(self.schema.id_column) or "").strip()

    def row_name(self, row: dict[str, str]) -> str:
        col = self.schema.name_column
        name = (row.get(col) or "").strip() if col else ""
        return name or self.row_id(row)


def _resolve(folder: Path, names: list[str]) -> Path | None:
    for n in names:
        p = folder / n
        if p.exists():
            return p
    return None


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]], str]:
    last_error: Exception | None = None
    for enc in ENCODINGS:
        try:
            with path.open("r", encoding=enc, newline="") as fh:
                reader = csv.DictReader(fh)
                columns = [c.strip() for c in (reader.fieldnames or [])]
                rows = []
                for raw in reader:
                    row = {}
                    for k, v in raw.items():
                        if k is None:  # extra cells beyond the header
                            row["_extra"] = ";".join(x for x in v if x)
                            continue
                        row[k.strip()] = (v or "").strip()
                    if any(row.values()):
                        rows.append(row)
                return columns, rows, enc
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"could not decode {path.name} as {', '.join(ENCODINGS)}: {last_error}")


def load_tables(folder: Path, schema: KBSchema) -> dict[str, KBTable]:
    tables: dict[str, KBTable] = {}
    for name, ts in schema.tables.items():
        path = _resolve(folder, ts.file_names)
        table = KBTable(name=name, schema=ts, path=path)
        if path is None:
            table.error = f"file not found (looked for {', '.join(ts.file_names)} in {folder})"
        else:
            try:
                table.columns, table.rows, table.encoding = read_csv(path)
            except (OSError, ValueError, csv.Error) as exc:
                table.error = str(exc)
        tables[name] = table
    return tables


def split_ids(value: str) -> list[str]:
    return [v.strip() for v in (value or "").replace(",", ";").split(";") if v.strip()]
