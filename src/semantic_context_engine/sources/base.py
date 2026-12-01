from __future__ import annotations

from typing import Dict, List, Optional, Protocol, Tuple, runtime_checkable

from semantic_context_engine.domain_contracts import SourceCapabilitiesContract


SourceCapabilities = SourceCapabilitiesContract


@runtime_checkable
class GrainAggregateSource(Protocol):
    def count_rows_and_distinct(self, structural, columns: list[str]) -> tuple[int, int]: ...


@runtime_checkable
class RelationshipAggregateSource(Protocol):
    """Legacy relationship adapter; each call must execute at most one aggregate statement."""

    def relationship_metrics(
        self,
        left,
        right,
        left_keys: list[str],
        right_keys: list[str],
        *,
        conditions: list[dict] | None = None,
    ) -> dict: ...


@runtime_checkable
class MeteredRelationshipAggregateSource(Protocol):
    """Optional extension for adapters that need multiple statements per relation.

    The implementation must reject insufficient budgets before executing and
    return the exact number of aggregate SQL statements it executed. If it
    raises after starting SQL, raise AggregateQueryExecutionError with the
    exact number already executed; generic failures are conservatively charged
    the full remaining budget by the caller.
    """

    def relationship_metrics_counted(
        self,
        left,
        right,
        left_keys: list[str],
        right_keys: list[str],
        *,
        max_aggregate_queries: int,
        conditions: list[dict] | None = None,
        key_transforms: list[dict] | None = None,
    ) -> tuple[dict, int]: ...


@runtime_checkable
class SemistructuredProfileSource(Protocol):
    def profile_json_keys(self, key: str) -> dict: ...


@runtime_checkable
class BoundedSamplingSource(Protocol):
    def sample_values(
        self,
        structural,
        columns: list[str],
        *,
        mode: str,
        max_rows: int,
        max_values: int,
        max_queries: int,
    ) -> dict: ...


@runtime_checkable
class ColumnStatisticsSource(Protocol):
    def profile_column_statistics(self, structural, columns: list[str]) -> dict: ...


@runtime_checkable
class Source(Protocol):
    """Protocolo para conectores de fonte de metadados.

    Obs.: RawObjectMetadata usa dicts puros em vez de pydantic BaseModel
    para evitar dependência externa não instalável.
    """

    def describe(self, key: str) -> dict:
        """Descreve um objeto identificado pela key canônica.

        Args:
            key: key canônica do objeto (ex.: 'vendas_diarias').

        Returns a dict with keys: key, fqn, object_type, description, hint,
        table_comment, columns (name->data_type strings), ddl_raw,
        dependencies (list), variant_discriminators (dict column->expr).
        Subclasses should raise KeyError if the key is not in the allowlist.
        """

    def allowlist(self) -> Tuple[str, ...]:
        """Retorna a allowlist de keys (chaves) que esta source conhece."""

    def all_fqns(self) -> Tuple[str, ...]:
        """Retorna todos os fqns conhecidos por esta source.

        Apenas metadados auxiliares; o engine opera pelas keys canônicas.
        """

    def describe_many(self, keys: Optional[List[str]] = None) -> Dict[str, dict]:
        """Descreve múltiplos objetos pelas keys canônicas.

        Se keys for None, descreve todas da allowlist.
        Keys fora da allowlist falham; não são silenciosamente descartadas.
        """
        if keys is None:
            keys = list(self.allowlist())
        allowed = set(self.allowlist())
        unexpected = set(keys) - allowed
        if unexpected:
            raise KeyError(f"Keys outside source allowlist: {', '.join(sorted(unexpected))}")
        return {k: self.describe(k) for k in keys}

    @property
    def dialect(self) -> str:
        """SQLGlot dialect name used by source-specific parsing and rendering."""
        return "generic"

    @property
    def capabilities(self) -> SourceCapabilities:
        """Conservative default for custom sources without optional operations."""
        return SourceCapabilities()
