from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

from semantic_layer.models import (
    ObjectSnapshot, ColumnMeta, VariantKey,
)


class Source(ABC):
    """Protocolo para conectores de fonte de metadados.

    Obs.: RawObjectMetadata usa dicts puros em vez de pydantic BaseModel
    para evitar dependência externa não instalável.
    """

    @abstractmethod
    def describe(self, key: str) -> dict:
        """Descreve um objeto identificado pela key canônica.

        Args:
            key: key canônica do objeto (ex.: 'vendas_diarias').

        Returns a dict with keys: key, fqn, object_type, description, hint,
        table_comment, columns (name->data_type strings), ddl_raw,
        dependencies (list), variant_discriminators (dict column->expr).
        Subclasses should raise KeyError if the key is not in the allowlist.
        """

    @abstractmethod
    def allowlist(self) -> Tuple[str, ...]:
        """Retorna a allowlist de keys (chaves) que esta source conhece."""

    @abstractmethod
    def all_fqns(self) -> Tuple[str, ...]:
        """Retorna todos os fqns conhecidos por esta source.

        Apenas metadados auxiliares; o engine opera pelas keys canônicas.
        """

    def describe_many(self, keys: Optional[List[str]] = None) -> Dict[str, dict]:
        """Descreve múltiplos objetos pelas keys canônicas.

        Se keys for None, descreve todas da allowlist.
        """
        if keys is None:
            keys = list(self.allowlist())
        return {k: self.describe(k) for k in keys if k in self.allowlist()}