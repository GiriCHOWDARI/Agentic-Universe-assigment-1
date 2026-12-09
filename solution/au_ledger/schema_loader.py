"""Loads the per-workflow lead schemas and the disposition catalogue.

These are reference data the assignment gives us (schemas/*.json,
schemas/dispositions.csv) — not something we ingest, just something we read
fresh every run, so a schema change doesn't require a migration.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

from .normalize import normalize_header


@dataclass
class Field:
    name: str
    type: str
    required: bool
    pii: bool
    aliases: list[str]
    reference: bool = False
    values: list[str] | None = None
    default: str | None = None

    @property
    def normalized_names(self) -> set[str]:
        names = {normalize_header(self.name)} | {normalize_header(a) for a in self.aliases}
        return names


@dataclass
class WorkflowSchema:
    workflow_id: str
    fields: list[Field]

    def header_lookup(self) -> dict[str, Field]:
        """Map every normalised header variant (name + aliases) -> Field."""
        out: dict[str, Field] = {}
        for f in self.fields:
            for n in f.normalized_names:
                out[n] = f
        return out

    @property
    def reference_field(self) -> Field:
        for f in self.fields:
            if f.reference:
                return f
        raise ValueError(f"workflow {self.workflow_id} declares no reference field")


def load_workflow_schema(path: Path) -> WorkflowSchema:
    raw = json.loads(path.read_text())
    fields = [
        Field(
            name=f["name"],
            type=f["type"],
            required=f.get("required", False),
            pii=f.get("pii", False),
            aliases=f.get("aliases", []),
            reference=f.get("reference", False),
            values=f.get("values"),
            default=f.get("default"),
        )
        for f in raw["fields"]
    ]
    return WorkflowSchema(workflow_id=raw["workflow_id"], fields=fields)


def load_all_schemas(schema_dir: Path) -> dict[str, WorkflowSchema]:
    out = {}
    for path in sorted(schema_dir.glob("*.json")):
        s = load_workflow_schema(path)
        out[s.workflow_id] = s
    return out


@dataclass
class Disposition:
    workflow_id: str
    code: str
    label: str
    is_terminal: bool
    is_success: bool


def load_dispositions(path: Path) -> dict[tuple[str, str], Disposition]:
    out = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = Disposition(
                workflow_id=row["workflow_id"],
                code=row["code"],
                label=row["label"],
                is_terminal=row["is_terminal"].strip().lower() == "true",
                is_success=row["is_success"].strip().lower() == "true",
            )
            out[(d.workflow_id, d.code)] = d
    return out
