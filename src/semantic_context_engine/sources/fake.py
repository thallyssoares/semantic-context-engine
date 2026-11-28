from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from semantic_context_engine.sources.base import Source, SourceCapabilities


# Dados sintéticos do warehouse de exemplo (compatível com a spec §6.1)
# VW_VENDAS_DIARIAS: DATA DATE, LOJA_ID VARCHAR, PRODUTO_ID VARCHAR, RECEITA NUMBER, UNIDADES NUMBER
# VW_LOJAS: LOJA_ID VARCHAR, REGIAO VARCHAR
# VW_METAS_MENSAIS: MES VARCHAR, LOJA_ID VARCHAR, PRODUTO_ID VARCHAR, META_RECEITA NUMBER

_FAKE_WAREHOUSE: Dict[str, dict] = {
    "vendas_diarias": {
        "key": "vendas_diarias",
        "fqn": "DEMO.GOLD.VW_VENDAS_DIARIAS",
        "object_type": "VIEW",
        "description": "Vendas por dia, loja e produto",
        "hint": "Use para receita e unidades",
        "table_comment": None,
        "columns": {
            "DATA": "DATE",
            "LOJA_ID": "VARCHAR",
            "PRODUTO_ID": "VARCHAR",
            "RECEITA": "NUMBER",
            "UNIDADES": "NUMBER",
        },
        "ddl_raw": 'create view DEMO.GOLD.VW_VENDAS_DIARIAS as select * from DEMO.SILVER.VENDAS /* {"app":"dbt","dbt_version":"1.11.2"} */;',
        "dependencies": ["DEMO.SILVER.VENDAS"],
        "variant_discriminators": None,
    },
    "lojas": {
        "key": "lojas",
        "fqn": "DEMO.GOLD.VW_LOJAS",
        "object_type": "VIEW",
        "description": "Dimensão de loja",
        "hint": "Use para informações de loja",
        "table_comment": None,
        "columns": {
            "LOJA_ID": "VARCHAR",
            "REGIAO": "VARCHAR",
        },
        "ddl_raw": "create view DEMO.GOLD.VW_LOJAS as select LOJA_ID, REGIAO from DEMO.SILVER.LOJAS;",
        "dependencies": None,
        "variant_discriminators": None,
    },
    "metas_mensais": {
        "key": "metas_mensais",
        "fqn": "DEMO.GOLD.VW_METAS_MENSAIS",
        "object_type": "VIEW",
        "description": "Metas mensais por loja e produto",
        "hint": "Use para comparação de meta vs receita",
        "table_comment": None,
        "columns": {
            "MES": "VARCHAR",
            "LOJA_ID": "VARCHAR",
            "PRODUTO_ID": "VARCHAR",
            "META_RECEITA": "NUMBER",
        },
        "ddl_raw": "create view DEMO.GOLD.VW_METAS_MENSAIS as select MES, LOJA_ID, PRODUTO_ID, META_RECEITA from DEMO.SILVER.METAS;",
        "dependencies": None,
        "variant_discriminators": None,
    },
}


class FakeSource(Source):
    """Source que lê um warehouse sintético de um dict (exemplos da spec).

    Útil para testes e demonstrações sem conexão com banco real.
    """

    def __init__(self, warehouse: Optional[Dict[str, dict]] = None):
        self._warehouse = warehouse or _FAKE_WAREHOUSE

    @property
    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(ddl=True)

    # --- Source ABC ---

    def describe(self, key: str) -> dict:
        """Retorna o raw metadata pela key canônica.

        A key canonical é o nome curto do objeto (ex.: 'vendas_diarias').
        O warehouse armazena as keys como principais identificadores.
        """
        if key in self._warehouse:
            return self._warehouse[key]
        raise KeyError(f"Key {key} not in allowlist")

    def allowlist(self) -> Tuple[str, ...]:
        return tuple(self._warehouse.keys())

    def all_fqns(self) -> Tuple[str, ...]:
        """Apenas metadados auxiliares; o engine opera pelas keys canônicas."""
        return tuple(m["fqn"] for m in self._warehouse.values())

    # --- Helper ---

    def get_by_key(self, key: str) -> dict:
        return self._warehouse[key]

    def describe_many(self, keys: Optional[List[str]] = None) -> Dict[str, dict]:
        if keys is None:
            return dict(self._warehouse)
        return {k: self.describe(k) for k in keys}
