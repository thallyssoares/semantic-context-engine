"""Small deterministic compiler-evaluation records and scoring helpers.

This is not an agent A/B harness. Infrastructure and blocked cases are kept out
of the semantic quality denominator so a provider outage cannot become a model
failure or a fabricated score.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: StrictStr
    category: StrictStr
    status: Literal["passed", "failed", "infrastructure_error", "blocked"]
    expected: dict[str, Any] = Field(default_factory=dict)
    observed: dict[str, Any] = Field(default_factory=dict)
    version: StrictStr
    model: StrictStr
    prompt_schema: StrictStr
    dataset: StrictStr
    configuration: dict[str, Any] = Field(default_factory=dict)
    evidence: list[StrictStr] = Field(default_factory=list)
    provider_calls: StrictInt = 0
    tolerance: float = Field(default=0.000001, ge=0)


def _matches(expected: Any, observed: Any, tolerance: float) -> bool:
    if isinstance(expected, dict) and isinstance(observed, dict):
        return expected.keys() == observed.keys() and all(
            _matches(expected[key], observed[key], tolerance) for key in expected
        )
    if isinstance(expected, list) and isinstance(observed, list):
        return len(expected) == len(observed) and all(
            _matches(left, right, tolerance) for left, right in zip(expected, observed)
        )
    if (
        isinstance(expected, (int, float))
        and not isinstance(expected, bool)
        and isinstance(observed, (int, float))
        and not isinstance(observed, bool)
    ):
        return abs(float(expected) - float(observed)) <= tolerance
    return expected == observed


def score_cases(cases: list[EvaluationCase]) -> dict[str, Any]:
    """Summarize deterministic outcomes without mixing infra failures into quality."""
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("Evaluation case IDs must be unique")
    scored_cases = [case for case in cases if case.status in {"passed", "failed"}]
    passed = sum(
        case.status == "passed" and _matches(case.expected, case.observed, case.tolerance)
        for case in scored_cases
    )
    failed = len(scored_cases) - passed
    infrastructure = sum(case.status == "infrastructure_error" for case in cases)
    blocked = sum(case.status == "blocked" for case in cases)
    scored = passed + failed
    return {
        "cases": len(cases),
        "scored": scored,
        "passed": passed,
        "failed": failed,
        "infrastructure_errors": infrastructure,
        "blocked": blocked,
        "pass_rate": passed / scored if scored else None,
        "results": [
            {
                **case.model_dump(mode="json"),
                "score": (
                    "pass"
                    if case.status == "passed"
                    and _matches(case.expected, case.observed, case.tolerance)
                    else "fail"
                    if case.status in {"passed", "failed"}
                    else case.status
                ),
            }
            for case in cases
        ],
    }
