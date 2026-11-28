"""Typed, provider-neutral per-object semantic enrichment pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol
from pydantic import BaseModel, ConfigDict

from semantic_context_engine.sources.base import (
    GrainAggregateSource,
    SourceCapabilities,
)
from semantic_context_engine.errors import ProviderError


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TaxonomyOutput(_StrictModel):
    description: str
    synonyms: list[str]


class FamilyColumnOutput(_StrictModel):
    name: str
    family: str
    role: str
    description: str
    recompute_from: list[str]
    evidence: str


class FamiliesOutput(_StrictModel):
    columns: list[FamilyColumnOutput]


class SynthesisOutput(_StrictModel):
    grain: list[str]
    time_column: str | None
    limitations: list[str]


class GrainCorrectionOutput(_StrictModel):
    grain: list[str]


class RelationProposalOutput(_StrictModel):
    source: str
    target: str
    source_keys: list[str]
    target_keys: list[str]


class RelationAnnotationOutput(_StrictModel):
    id: str
    answers: list[str]
    caution: str


class RelationsOutput(_StrictModel):
    proposals: list[RelationProposalOutput]
    annotations: list[RelationAnnotationOutput]


_STAGE_MODELS: dict[str, type[BaseModel]] = {
    "taxonomy": TaxonomyOutput,
    "families": FamiliesOutput,
    "synthesis": SynthesisOutput,
    "grain_correction": GrainCorrectionOutput,
    "relations": RelationsOutput,
}
LLM_TIMEOUT_SECONDS = 30
LLM_MAX_ATTEMPTS = 2


def _generate(llm, stage, context, schema=None):
    """Bounded retry; adapters must enforce the supplied transport timeout.

    A synchronous Python call cannot safely be force-cancelled by the core, so
    this contract intentionally makes timeout enforcement the adapter's job.
    """
    model = _STAGE_MODELS.get(stage)
    schema = model.model_json_schema() if model is not None else (schema or {})
    last_error = None
    for _attempt in range(LLM_MAX_ATTEMPTS):
        try:
            result = llm.generate(stage, context, schema, timeout_seconds=LLM_TIMEOUT_SECONDS)
            if model is not None:
                return model.model_validate(result).model_dump(mode="python")
            return result
        except Exception as exc:
            last_error = exc
    raise ProviderError(f"Structured provider failed during {stage}") from last_error


class StructuredLLM(Protocol):
    model_name: str
    prompt_version: str

    def generate(
        self,
        stage: str,
        context: Mapping[str, Any],
        schema: Mapping[str, Any],
        *,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        """Return JSON-shaped output; enforce timeout in the provider transport."""


@dataclass(frozen=True)
class EntitySemantic:
    key: str
    description: str
    synonyms: list[str]
    grain: list[str]
    grain_check: dict[str, Any]
    time_column: str | None
    columns: list[dict[str, Any]]
    families: dict[str, list[str]]
    limitations: list[str]
    status: str
    provenance: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "description": self.description,
            "synonyms": self.synonyms,
            "grain": self.grain,
            "grain_check": self.grain_check,
            "time_column": self.time_column,
            "columns": self.columns,
            "families": self.families,
            "limitations": self.limitations,
            "status": self.status,
            "provenance": self.provenance,
        }


class DeterministicFakeLLM:
    """A test double. Optional stage responses allow precise regression cases."""

    model_name = "deterministic-fake"
    provider_name = "fake"
    prompt_version = "test-v1"

    def __init__(self, responses: Mapping[str, Mapping[str, Any]] | None = None):
        self.responses = dict(responses or {})
        self.calls: list[str] = []

    def generate(
        self,
        stage: str,
        context: Mapping[str, Any],
        schema: Mapping[str, Any],
        *,
        timeout_seconds: float = LLM_TIMEOUT_SECONDS,
    ) -> Mapping[str, Any]:
        self.calls.append(stage)
        if stage in self.responses:
            return dict(self.responses[stage])
        if stage == "taxonomy":
            return {
                "description": context.get("description") or f"Object {context['key']}",
                "synonyms": [],
            }
        if stage == "families":
            cols = []
            for name, meta in context["columns"].items():
                dtype = meta["data_type"].upper()
                role = (
                    "date"
                    if any(x in dtype for x in ("DATE", "TIME"))
                    else (
                        "id"
                        if name.upper().endswith(("_ID", "_KEY"))
                        else "additive_measure"
                        if any(x in dtype for x in ("INT", "DOUBLE", "DECIMAL", "NUMERIC", "FLOAT"))
                        else "dimension"
                    )
                )
                cols.append(
                    {
                        "name": name,
                        "family": name.split("_")[0].lower(),
                        "role": role,
                        "description": "",
                        "recompute_from": [],
                        "evidence": "structural type/name",
                    }
                )
            return {"columns": cols}
        if stage == "synthesis":
            columns = context["columns"]
            grain = [n for n, c in columns.items() if c["role"] in ("date", "id")]
            times = [n for n, c in columns.items() if c["role"] == "date"]
            return {
                "grain": grain,
                "time_column": times[0] if times else None,
                "limitations": [],
            }
        if stage == "grain_correction":
            return {"grain": list(context["grain"])}
        if stage == "relations":
            return {"proposals": [], "annotations": []}
        raise ValueError(f"Unknown enrichment stage: {stage}")


def _mapping(value: Any, stage: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{stage} output must be an object")
    model = _STAGE_MODELS.get(stage)
    if model is None:
        return dict(value)
    return model.model_validate(dict(value)).model_dump(mode="python")


def _keys(value: dict[str, Any], required: set[str], allowed: set[str], stage: str) -> None:
    missing, extra = required - value.keys(), value.keys() - allowed
    if missing or extra:
        raise ValueError(
            f"{stage} schema mismatch (missing={sorted(missing)}, extra={sorted(extra)})"
        )


def _strings(value: Any, field: str, *, allow_empty: bool = True) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(x, str) or (not allow_empty and not x.strip()) for x in value
    ):
        raise ValueError(f"{field} must be a list of strings")
    if len(set(value)) != len(value):
        raise ValueError(f"{field} contains duplicates")
    return list(value)


def enrich_object(source, structural, llm: StructuredLLM, query_budget: int = 2) -> EntitySemantic:
    """Run taxonomy → families → synthesis, validate references, verify grain."""
    if query_budget < 0:
        raise ValueError("query_budget must be non-negative")
    structural_columns = structural.columns
    column_context = {
        name: {
            "data_type": col.data_type,
            "nullable": col.nullable,
            "comment": col.comment,
        }
        for name, col in structural_columns.items()
    }
    base = {
        "key": structural.key,
        "fqn": structural.fqn,
        "description": structural.description,
        "hint": structural.hint,
        "table_comment": structural.table_comment,
        "ddl_raw": structural.ddl_raw,
        "columns": column_context,
    }

    taxonomy = _mapping(
        _generate(llm, "taxonomy", base, {"description": "string", "synonyms": ["string"]}),
        "taxonomy",
    )
    _keys(taxonomy, {"description", "synonyms"}, {"description", "synonyms"}, "taxonomy")
    if not isinstance(taxonomy["description"], str) or not taxonomy["description"].strip():
        raise ValueError("taxonomy.description must be a non-empty string")
    synonyms = _strings(taxonomy["synonyms"], "taxonomy.synonyms")

    families_raw = _mapping(
        _generate(
            llm,
            "families",
            {**base, "taxonomy": taxonomy},
            {"columns": "typed column assignments"},
        ),
        "families",
    )
    _keys(families_raw, {"columns"}, {"columns"}, "families")
    if not isinstance(families_raw["columns"], list):
        raise ValueError("families.columns must be a list")
    roles = {
        "dimension",
        "id",
        "date",
        "additive_measure",
        "non_additive_measure",
        "flag",
        "text",
        "technical",
    }
    columns: dict[str, dict[str, Any]] = {}
    for item in families_raw["columns"]:
        item = _mapping(item, "families.columns[]")
        _keys(
            item,
            {"name", "family", "role", "description", "recompute_from", "evidence"},
            {"name", "family", "role", "description", "recompute_from", "evidence"},
            "families.columns[]",
        )
        name = item["name"]
        if not isinstance(name, str) or name not in structural_columns:
            raise ValueError(f"families references unknown column {name!r}")
        if name in columns:
            raise ValueError(f"families contains duplicate column {name!r}")
        if item["role"] not in roles:
            raise ValueError(f"invalid role for column {name!r}: {item['role']!r}")
        if not isinstance(item["family"], str) or not item["family"].strip():
            raise ValueError(f"column {name!r} requires family")
        for field in ("description", "evidence"):
            if not isinstance(item[field], str):
                raise ValueError(f"column {name!r} {field} must be a string")
        refs = _strings(item["recompute_from"], f"column {name}.recompute_from", allow_empty=False)
        if any(ref not in structural_columns for ref in refs):
            raise ValueError(
                f"column {name!r} recompute_from references a missing structural column"
            )
        columns[name] = {**item, "recompute_from": refs}
    if set(columns) != set(structural_columns):
        raise ValueError("families must classify every structural column exactly once")

    synthesis_context = {**base, "taxonomy": taxonomy, "columns": columns}
    synthesis = _mapping(
        _generate(
            llm,
            "synthesis",
            synthesis_context,
            {
                "grain": ["column"],
                "time_column": "column|null",
                "limitations": ["string"],
            },
        ),
        "synthesis",
    )
    _keys(
        synthesis,
        {"grain", "time_column", "limitations"},
        {"grain", "time_column", "limitations"},
        "synthesis",
    )
    grain = _strings(synthesis["grain"], "synthesis.grain", allow_empty=False)
    if not grain or any(col not in structural_columns for col in grain):
        raise ValueError("synthesis.grain must reference existing structural columns")
    time_column = synthesis["time_column"]
    if time_column is not None and (
        not isinstance(time_column, str) or time_column not in structural_columns
    ):
        raise ValueError(f"synthesis.time_column references unknown column {time_column!r}")
    limitations = _strings(synthesis["limitations"], "synthesis.limitations")

    grain_check: dict[str, Any] = {
        "status": "unverified",
        "proposed": list(grain),
        "reason": "Source has no aggregate grain verification capability",
    }
    capabilities = getattr(source, "capabilities", None)
    if (
        query_budget > 0
        and isinstance(capabilities, SourceCapabilities)
        and capabilities.grain_aggregate
    ):
        if not isinstance(source, GrainAggregateSource):
            raise TypeError(
                "Source declares grain_aggregate but does not implement GrainAggregateSource"
            )
        try:
            rows, distinct = source.count_rows_and_distinct(structural, grain)
        except Exception:
            grain_check.update(
                {
                    "status": "unverified",
                    "reason": "Grain aggregate unavailable (source_unavailable)",
                }
            )
        else:
            grain_check.update({"rows": rows, "distinct_proposed": distinct})
            if rows == distinct:
                grain_check["status"] = "verified"
                grain_check.pop("reason", None)
            else:
                correction = _mapping(
                    _generate(
                        llm,
                        "grain_correction",
                        {
                            **synthesis_context,
                            "grain": grain,
                            "rows": rows,
                            "distinct_proposed": distinct,
                        },
                        {"grain": ["column"]},
                    ),
                    "grain_correction",
                )
                _keys(correction, {"grain"}, {"grain"}, "grain_correction")
                corrected = _strings(
                    correction["grain"], "grain_correction.grain", allow_empty=False
                )
                if not corrected or any(col not in structural_columns for col in corrected):
                    raise ValueError("grain_correction references unknown or empty grain columns")
                if corrected == grain:
                    grain_check.update(
                        {
                            "status": "failed",
                            "final": grain,
                            "distinct_final": distinct,
                            "reason": "One permitted grain correction did not change the proposal",
                        }
                    )
                elif query_budget >= 2:
                    try:
                        rows2, distinct2 = source.count_rows_and_distinct(structural, corrected)
                    except Exception:
                        grain_check.update(
                            {
                                "status": "unverified",
                                "final": corrected,
                                "reason": "Corrected grain aggregate unavailable (source_unavailable)",
                            }
                        )
                    else:
                        grain_check.update(
                            {
                                "status": "corrected" if rows2 == distinct2 else "failed",
                                "final": corrected,
                                "rows_final": rows2,
                                "distinct_final": distinct2,
                            }
                        )
                        if rows2 != distinct2:
                            grain_check["reason"] = (
                                "Grain remains non-unique after the single correction"
                            )
                    grain = corrected
                else:
                    grain_check.update(
                        {
                            "status": "unverified",
                            "final": corrected,
                            "reason": "Query budget exhausted before verifying corrected grain",
                        }
                    )
                    grain = corrected
    elif query_budget == 0:
        grain_check["reason"] = "Per-object query budget is zero"

    if grain_check["status"] in {"failed", "unverified"}:
        limitations.append(
            f"Grain is {grain_check['status']}: {grain_check.get('reason', 'not verified')}"
        )
    grouped: dict[str, list[str]] = {}
    for name, col in columns.items():
        grouped.setdefault(col["family"], []).append(name)
    columns_list = [columns[name] for name in structural_columns]
    return EntitySemantic(
        key=structural.key,
        description=taxonomy["description"],
        synonyms=synonyms,
        grain=grain,
        grain_check=grain_check,
        time_column=time_column,
        columns=columns_list,
        families=grouped,
        limitations=limitations,
        status="proposed",
        provenance={
            "provider": _safe_identity(
                getattr(
                    llm,
                    "provider_name",
                    "fake" if isinstance(llm, DeterministicFakeLLM) else type(llm).__module__,
                )
            ),
            "model": _safe_identity(getattr(llm, "model_name", type(llm).__name__)),
            "prompt_version": _safe_identity(getattr(llm, "prompt_version", "unknown")),
            "schema_version": "semantic-output-v1",
            "compiler_version": "sce-compiler-v1",
            "status": "proposed",
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _safe_identity(value: Any) -> str:
    """Keep provenance useful while excluding arbitrary provider-supplied text."""
    import re

    text = str(value)
    return text if len(text) <= 100 and re.fullmatch(r"[A-Za-z0-9_.:/+-]+", text) else "redacted"
