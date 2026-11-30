"""Bounded deterministic hierarchy inference from aggregate dependencies."""

from __future__ import annotations

from typing import Any

from semantic_context_engine.sources.base import SourceCapabilities


def infer_hierarchies(source, structural, columns: list[dict[str, Any]], query_budget: int) -> dict:
    """Infer parent -> child paths only from non-vacuous measured dependencies.

    Candidate selection uses semantic roles but those roles are only a filter;
    aggregate functional-dependency evidence is the approval criterion.
    """
    if isinstance(query_budget, bool) or not isinstance(query_budget, int) or query_budget < 0:
        raise ValueError("hierarchy query budget must be a non-negative integer")
    if query_budget == 0:
        return {
            "hierarchies": [],
            "evidence": [],
            "status": "disabled",
            "queries": 0,
            "pending": [],
        }
    capabilities = getattr(source, "capabilities", None)
    if not isinstance(capabilities, SourceCapabilities) or not capabilities.hierarchy_aggregate:
        return {
            "hierarchies": [],
            "evidence": [],
            "status": "unsupported",
            "queries": 0,
            "pending": [],
        }
    if not hasattr(source, "hierarchy_dependency"):
        return {
            "hierarchies": [],
            "evidence": [],
            "status": "unsupported",
            "queries": 0,
            "pending": [],
        }
    roles: dict[str, str] = {}
    for item in columns:
        name = item.get("name") if isinstance(item, dict) else None
        role = item.get("role") if isinstance(item, dict) else None
        if isinstance(name, str) and isinstance(role, str) and name in structural.columns:
            roles[name] = role
    eligible = sorted(name for name, role in roles.items() if role in {"dimension", "id"})
    policy_reader = getattr(source, "hierarchy_columns", None)
    allowed_columns = policy_reader(structural.key) if callable(policy_reader) else None
    if allowed_columns is not None:
        if any(
            not isinstance(name, str) or name not in structural.columns for name in allowed_columns
        ):
            return {
                "hierarchies": [],
                "evidence": [],
                "status": "unverified",
                "queries": 0,
                "pending": [],
            }
        eligible = [name for name in eligible if name in set(allowed_columns)]
    candidates: list[tuple[str, str]] = []
    # IDs are the most specific candidates; dimension-to-dimension checks are
    # retained for chains such as region -> city. Measures and technical fields
    # are excluded even if their observed values happen to correlate.
    ids = [name for name in eligible if roles[name] == "id"]
    dimensions = [name for name in eligible if roles[name] == "dimension"]
    dimension_pairs: list[tuple[str, str]] = []
    for index, left in enumerate(dimensions):
        for right in dimensions[index + 1 :]:
            dimension_pairs.extend(((left, right), (right, left)))
    candidates.extend(sorted(dimension_pairs))
    # Check dimension chains before dimension-to-ID edges, with stable order.
    candidates.extend(
        sorted((parent, child) for parent in dimensions for child in ids if parent != child)
    )
    candidates = list(dict.fromkeys(candidates))
    evidence: list[dict] = []
    edges: set[tuple[str, str]] = set()
    pending: list[dict] = []
    queries = 0
    for parent, child in candidates:
        if queries >= query_budget:
            pending.append({"parent": parent, "child": child, "status": "pending_budget"})
            continue
        queries += 1
        try:
            result = source.hierarchy_dependency(structural, parent, child)
        except Exception:
            evidence.append(
                {
                    "parent": parent,
                    "child": child,
                    "status": "unverified",
                    "reason": "aggregate_unavailable",
                }
            )
            continue
        item = {"parent": parent, "child": child, **result}
        state = result.get("status")
        evidence.append(item)
        if state == "verified":
            edges.add((parent, child))

    # If both directions are verified, the fields are equivalent at the
    # observed grain; do not invent an ordering between them.
    equivalent = {frozenset(edge) for edge in edges if (edge[1], edge[0]) in edges}
    edges = {edge for edge in edges if frozenset(edge) not in equivalent}
    cyclic = {edge for edge in edges if _has_alternate_path(edges, edge[1], edge[0], excluded=edge)}
    if equivalent or cyclic:
        for item in evidence:
            edge = (item["parent"], item["child"])
            if edge in cyclic:
                item["status"] = "cycle_suppressed"
                item["reason"] = "verified edge participates in a directed cycle"
            elif frozenset(edge) in equivalent:
                item["status"] = "equivalent_suppressed"
                item["reason"] = "equivalent fields do not establish a hierarchy direction"
    edges.difference_update(cyclic)
    reduced = set(edges)
    for start, end in sorted(edges):
        if _has_alternate_path(edges, start, end, excluded=(start, end)):
            reduced.discard((start, end))
    paths = _edge_paths(reduced)
    status = (
        "partial"
        if pending
        or cyclic
        or equivalent
        or any(item["status"] == "unverified" for item in evidence)
        else "complete"
    )
    if not candidates:
        status = "unverified"
    return {
        "hierarchies": paths,
        "evidence": evidence,
        "status": status,
        "queries": queries,
        "pending": pending,
    }


def _has_alternate_path(edges, start: str, end: str, excluded: tuple[str, str]) -> bool:
    stack = [start]
    seen: set[str] = set()
    while stack:
        node = stack.pop()
        if node == end and node != start:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(
            child for parent, child in edges if (parent, child) != excluded and parent == node
        )
    return False


def _edge_paths(edges: set[tuple[str, str]]) -> list[list[str]]:
    children: dict[str, list[str]] = {}
    parents: dict[str, int] = {}
    for parent, child in edges:
        children.setdefault(parent, []).append(child)
        parents[child] = parents.get(child, 0) + 1
        parents.setdefault(parent, parents.get(parent, 0))
    roots = sorted(node for node in children if parents.get(node, 0) == 0)
    paths: list[list[str]] = []

    def walk(node: str, path: list[str]) -> None:
        next_nodes = sorted(children.get(node, []))
        if not next_nodes:
            if len(path) > 1:
                paths.append(path)
            return
        for child in next_nodes:
            if child in path:
                continue
            walk(child, [*path, child])

    for root in roots:
        walk(root, [root])
    return sorted(paths)
