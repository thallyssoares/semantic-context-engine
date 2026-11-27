from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, Tuple, List

from semantic_layer.models import (
    ObjectSnapshot, ColumnMeta, VariantKey,
)


class Source(ABC):
    """Protocolo para conectores de fonte de metadados.

    Obs.: RawObjectMetadata usa dicts puros em vez de pydantic BaseModel
    para evitar dependência externa não instalável.
    """

    @abstractmethod
    def describe(self, fqn: str) -> dict:
        """Descreve um objeto identificado pelo fully-qualified name.

        Returns a dict with keys: key, fqn, object_type, description, hint,
        table_comment, columns (name->data_type strings), ddl_raw,
        dependencies (list), variant_discriminators (dict column->expr).
        Subclasses should raise KeyError if the fqn is not in the allowlist.
        """

    @abstractmethod
    def allowlist(self) -> Tuple[str, ...]:
        """Retorna a allowlist de keys (chaves) que esta source conhece."""

    @abstractmethod
    def all_fqns(self) -> Tuple[str, ...]:
        """Retorna todos os fqns conhecidos por esta source."""

    def describe_many(self, fqns: Optional[List[str]] = None) -> Dict[str, dict]:
        """Descreve múltiplos objetos. Se fqns for None, descreve todos da allowlist."""
        if fqns is None:
            fqns = list(self.all_fqns())
        return {fqn: self.describe(fqn) for fqn in fqns}