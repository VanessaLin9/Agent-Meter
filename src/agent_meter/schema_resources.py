"""Packaged JSON Schema resources for an installed Agent Meter wheel（B2-07）.

Responsibility: locate the public schema files that ship with the package.
Non-goals: validating snapshots, serving HTTP, or reading the Git checkout
at runtime in production.

Inputs: a schema filename. Outputs: UTF-8 schema text. The committed
source of truth remains repo-root `schemas/`; the wheel copies those files
to `agent_meter/schemas/`.

Contract: `docs/contracts/README.md`. Runtime API validation stays in
Pydantic models; these files are the machine-readable public contract.
"""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

# CONTRACT: keep this list aligned with docs/contracts/README.md.
PACKAGED_SCHEMA_NAMES: tuple[str, ...] = (
    "usage-v0.1.schema.json",
    "settings-v1.schema.json",
    "settings-write-v1.schema.json",
    "health-v1.schema.json",
    "error-v1.schema.json",
    "bootstrap-v1.schema.json",
    "accounts-v1.schema.json",
    "refresh-v1.schema.json",
    "refresh-write-v1.schema.json",
    "cache-v1.schema.json",
    "claude-mailbox-descriptor-v1.schema.json",
    "claude-mailbox-event-v1.schema.json",
)


class SchemaResourceError(FileNotFoundError):
    """A public schema file is missing from the package and checkout."""

    def __init__(self) -> None:
        super().__init__("Schema resource is missing")


def read_schema_text(name: str) -> str:
    """Return one public schema document from the wheel or the checkout."""

    if name not in PACKAGED_SCHEMA_NAMES:
        raise SchemaResourceError()
    packaged = files("agent_meter").joinpath("schemas").joinpath(name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    # FALLBACK: editable installs may not rewrite force-include files into
    # src/. Repo-root schemas/ remains the checkout source of truth.
    checkout = _checkout_schema_dir()
    if checkout is not None:
        path = checkout / name
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise SchemaResourceError()


def packaged_schema_names() -> tuple[str, ...]:
    return PACKAGED_SCHEMA_NAMES


def _checkout_schema_dir() -> Path | None:
    # src/agent_meter/schema_resources.py -> repo root. An installed wheel
    # lives under site-packages, whose parents do not contain schemas/.
    candidate = Path(__file__).resolve().parents[2] / "schemas"
    marker = candidate / "usage-v0.1.schema.json"
    if candidate.is_dir() and marker.is_file():
        return candidate
    return None
