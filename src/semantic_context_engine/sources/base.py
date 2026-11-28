from __future__ import annotations

from typing import Dict, List, Optional, Protocol, Tuple, runtime_checkable

from semantic_context_engine.domain_contracts import SourceCapabilitiesContract


SourceCapabilities = SourceCapabilitiesContract


@runtime_checkable
class GrainAggregateSource(Protocol):
    def count_rows_and_distinct(self, structural, columns: list[str]) -> tuple[int, int]: ...


@runtime_checkable
class RelationshipAggregateSource(Protocol):
    def relationship_metrics(
        self, left, right, left_keys: list[str], right_keys: list[str]
    ) -> dict: ...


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
