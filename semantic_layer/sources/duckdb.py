"""Read-only metadata adapter for a consumer-owned DuckDB DB-API connection."""
from __future__ import annotations

import re
from typing import Dict, Iterable, Tuple

from semantic_layer.sources.base import Source


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


class DuckDBSource(Source):
    """Describe explicitly configured DuckDB objects using a supplied connection.

    No connection is opened or closed here. ``objects`` is the authorization
    boundary: each item has a canonical ``key`` and a 1–3 part ``fqn``.
    """

    def __init__(self, connection, objects: Iterable[dict]):
        self.connection = connection
        self._objects: Dict[str, dict] = {}
        self._resolved: Dict[str, tuple[str, str, str]] = {}
        for item in objects:
            if not isinstance(item, dict) or not item.get("key") or not item.get("fqn"):
                raise ValueError("DuckDB allowlist entries require key and fqn")
            key, fqn = str(item["key"]), str(item["fqn"])
            parts = fqn.split(".")
            if not 1 <= len(parts) <= 3 or any(not _IDENTIFIER.fullmatch(p) for p in parts):
                raise ValueError(f"Invalid DuckDB identifier in allowlist: {fqn!r}")
            if key in self._objects:
                raise ValueError(f"Duplicate DuckDB allowlist key: {key}")
            self._objects[key] = {**item, "_parts": parts}

    def allowlist(self) -> Tuple[str, ...]:
        return tuple(self._objects)

    def all_fqns(self) -> Tuple[str, ...]:
        return tuple(item["fqn"] for item in self._objects.values())

    def describe(self, key: str) -> dict:
        if key not in self._objects:
            raise KeyError(f"Key {key} not in DuckDB allowlist")
        # Diagnostics describe the current metadata resolution for this
        # object only. Keep other objects' diagnostics intact across direct
        # describe() calls while preventing stale entries for this key.
        diagnostics = getattr(self, "_constraint_diagnostics", None)
        if diagnostics is None:
            diagnostics = self._constraint_diagnostics = {}
        diagnostics.pop(key, None)
        spec = self._objects[key]
        parts = spec["_parts"]
        if len(parts) == 3:
            catalog, schema, name = parts
        elif len(parts) == 2:
            catalog, schema, name = "", parts[0], parts[1]
        else:
            catalog, schema, name = "", "main", parts[0]

        # Resolve short FQNs only when they identify exactly one catalog.
        # Otherwise fail closed instead of combining same-named columns.
        matches = self.connection.execute(
            "SELECT table_catalog, table_type FROM information_schema.tables "
            "WHERE table_schema = ? AND table_name = ? "
            "AND (? = '' OR table_catalog = ?) ORDER BY table_catalog",
            [schema, name, catalog, catalog],
        ).fetchall()
        if not matches:
            raise KeyError(f"Allowlisted DuckDB object not found: {spec['fqn']}")
        if len(matches) != 1:
            names = ", ".join(row[0] for row in matches)
            raise ValueError(
                f"Ambiguous DuckDB FQN {spec['fqn']!r}; qualify catalog.schema.name "
                f"(matching catalogs: {names})"
            )
        catalog, table_type = matches[0]
        self._resolved[key] = (catalog, schema, name)

        cur = self.connection.execute(
            "SELECT column_name, data_type, is_nullable "
            "FROM information_schema.columns WHERE table_schema = ? AND table_name = ? "
            "AND table_catalog = ? ORDER BY ordinal_position",
            [schema, name, catalog],
        )
        rows = cur.fetchall()
        if not rows:
            raise KeyError(f"Allowlisted DuckDB object not found: {spec['fqn']}")
        columns = {row[0]: row[1] for row in rows}

        # Catalog functions provide type and view SQL without scanning user data.
        view = self.connection.execute(
            "SELECT sql, comment FROM duckdb_views() WHERE schema_name = ? "
            "AND view_name = ? AND (? = '' OR database_name = ?)",
            [schema, name, catalog, catalog],
        ).fetchone()
        table = self.connection.execute(
            "SELECT comment FROM duckdb_tables() WHERE schema_name = ? "
            "AND table_name = ? AND (? = '' OR database_name = ?)",
            [schema, name, catalog, catalog],
        ).fetchone()
        object_type = "VIEW" if table_type.upper() == "VIEW" else "TABLE"
        ddl_raw = (view[0] or "") if view else ""
        comment = (view[1] if view else None) or (table[0] if table else None)
        declared_constraints=[]
        for row in self.connection.execute(
            "SELECT constraint_type, constraint_column_names, referenced_table, "
            "referenced_column_names FROM duckdb_constraints() "
            "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
            "ORDER BY constraint_index", [catalog, schema, name],
        ).fetchall():
            constraint_type, cols, referenced_table, referenced_cols = row
            cols=list(cols or [])
            if constraint_type == "PRIMARY KEY":
                declared_constraints.append({"type":"primary_key","columns":cols})
            elif constraint_type == "FOREIGN KEY":
                # DuckDB FKs refer within the same catalog/schema. A target
                # outside the explicit allowlist is never added to the catalog.
                matches=[]
                for target_key,target_spec in self._objects.items():
                    target_parts=target_spec["_parts"]
                    if len(target_parts)==3:
                        tc,ts,tn=target_parts
                        match=(tc.lower(),ts.lower(),tn.lower())==(catalog.lower(),schema.lower(),referenced_table.lower())
                    elif len(target_parts)==2:
                        ts,tn=target_parts
                        match=((catalog.lower(),ts.lower(),tn.lower()) ==
                               (catalog.lower(),schema.lower(),referenced_table.lower()))
                    else:
                        match=(schema.lower()=="main" and target_parts[0].lower()==referenced_table.lower())
                    if match: matches.append(target_key)
                if len(matches)==1:
                    declared_constraints.append({"type":"foreign_key","columns":cols,
                        "target":matches[0],"target_columns":list(referenced_cols or [])})
                else:
                    # Keep diagnostics deliberately value-free: do not echo the
                    # referenced name or inspect an object outside the allowlist.
                    self._constraint_diagnostics = getattr(self,"_constraint_diagnostics",{})
                    code=("constraint_target_not_allowlisted" if not matches
                          else "constraint_target_ambiguous_in_allowlist")
                    self._constraint_diagnostics.setdefault(key,[]).append(code)
        return {
            "key": key,
            "fqn": spec["fqn"],
            "object_type": object_type,
            "description": spec.get("description"),
            "hint": spec.get("hint"),
            "table_comment": comment,
            "columns": columns,
            "ddl_raw": ddl_raw,
            "ddl_error": "DuckDB table DDL is not exposed by the metadata adapter" if not view else None,
            "dependencies": None,
            "variant_discriminators": spec.get("variant_discriminators"),
            "declared_constraints": declared_constraints,
            "constraint_diagnostics": list(getattr(self,"_constraint_diagnostics",{}).get(key,[])),
        }

    def describe_many(self, keys=None):
        """Refresh per-read constraint diagnostics and describe only requested allowlisted objects."""
        self._constraint_diagnostics={}
        return super().describe_many(keys)

    def count_rows_and_distinct(self, structural, columns: list[str]) -> tuple[int, int]:
        """Return only aggregate counts; SQL is composed and parsed with SQLGlot."""
        from sqlglot import exp, parse_one

        spec = self._objects.get(structural.key)
        if spec is None:
            raise KeyError(f"Key {structural.key} not in DuckDB allowlist")
        if not columns or any(name not in structural.columns for name in columns):
            raise ValueError("Grain query requires existing structural columns")
        if structural.key not in self._resolved:
            # Describing first performs the unambiguous catalog resolution.
            self.describe(structural.key)
        catalog, schema, name = self._resolved[structural.key]

        table = exp.Table(
            this=exp.to_identifier(name, quoted=True),
            db=exp.to_identifier(schema, quoted=True),
            catalog=exp.to_identifier(catalog, quoted=True),
        )
        grain_columns = [exp.column(col, quoted=True) for col in columns]
        groups = exp.select(*grain_columns).from_(table.copy()).group_by(*grain_columns)
        distinct_count = exp.select(exp.Count(this=exp.Star()).as_("n")).from_(groups.subquery("grain_groups"))
        query = exp.select(
            exp.Count(this=exp.Star()).as_("row_count"),
            exp.Subquery(this=distinct_count).as_("distinct_count"),
        ).from_(table)
        sql = query.sql(dialect="duckdb")

        # Defense in depth: only execute the generated, single SELECT aggregate.
        parsed = parse_one(sql, read="duckdb")
        if not isinstance(parsed, exp.Select) or not all(
            isinstance(node, exp.Select) for node in parsed.find_all(exp.Select)
        ):
            raise ValueError("Grain query must be a single aggregate SELECT")
        result = self.connection.execute(sql).fetchone()
        if not result or len(result) != 2:
            raise RuntimeError("DuckDB aggregate grain query returned an invalid result")
        return int(result[0]), int(result[1])

    def relationship_metrics(self, left, right, left_keys: list[str], right_keys: list[str]) -> dict:
        """One aggregate-only query for relationship match, cardinality and fanout."""
        from sqlglot import exp, parse_one

        if left.key not in self._objects or right.key not in self._objects:
            raise KeyError("Relationship objects must both be in the DuckDB allowlist")
        if left.key not in self._resolved:
            self.describe(left.key)
        if right.key not in self._resolved:
            self.describe(right.key)
        if (not left_keys or len(left_keys) != len(right_keys) or
                any(k not in left.columns for k in left_keys) or
                any(k not in right.columns for k in right_keys)):
            raise ValueError("Relationship keys must be non-empty existing columns with matching arity")
        def ident(value):
            return '"' + value.replace('"', '""') + '"'
        def table(key):
            return ".".join(ident(x) for x in self._resolved[key])
        def norm_expr(alias, structural, keys):
            pieces=[]
            for key in keys:
                dtype=structural.columns[key].data_type.upper()
                col=f"{alias}.{ident(key)}"
                if "DATE" in dtype or "TIME" in dtype:
                    pieces.append(f"CAST({col} AS DATE)::VARCHAR")
                else:
                    pieces.append(f"REGEXP_REPLACE(UPPER(TRIM(CAST({col} AS VARCHAR))), '[^A-Z0-9]', '', 'g')")
            null_test=" OR ".join(f"{alias}.{ident(k)} IS NULL" for k in keys)
            return f"CASE WHEN {null_test} THEN NULL ELSE CONCAT_WS('|', {', '.join(pieces)}) END"
        lk=norm_expr("l", left, left_keys); rk=norm_expr("r", right, right_keys)
        sql=f"""WITH lkeys AS (SELECT {lk} AS k, COUNT(*) AS n FROM {table(left.key)} l GROUP BY 1),
        rkeys AS (SELECT {rk} AS k, COUNT(*) AS n FROM {table(right.key)} r GROUP BY 1),
        matched AS (SELECT l.k, l.n AS ln, r.n AS rn FROM lkeys l JOIN rkeys r ON l.k = r.k),
        agg AS (SELECT (SELECT COUNT(*) FROM {table(left.key)}) AS left_rows,
          (SELECT COUNT(*) FROM {table(right.key)}) AS right_rows,
          (SELECT COUNT(*) FROM lkeys) AS left_keys, (SELECT COUNT(*) FROM rkeys) AS right_keys,
          COUNT(*) AS matched_keys, COALESCE(SUM(ln),0) AS matched_left_keys,
          COALESCE(SUM(rn),0) AS matched_right_keys, COALESCE(SUM(ln*rn),0) AS joined_rows,
          COALESCE(BOOL_OR(ln>1),FALSE) AS left_dupes, COALESCE(BOOL_OR(rn>1),FALSE) AS right_dupes
          FROM matched) SELECT * FROM agg"""
        parsed=parse_one(sql, read="duckdb")
        if not isinstance(parsed, exp.Select) or not all(isinstance(n, exp.Select) for n in parsed.find_all(exp.Select)):
            raise ValueError("Relationship validation requires aggregate SELECT")
        row=self.connection.execute(sql).fetchone()
        if row is None or len(row)!=10:
            raise RuntimeError("DuckDB relationship aggregate returned invalid result")
        (left_rows,right_rows,left_count,right_count,matched_count,matched_left,matched_right,
         joined_rows,left_dupes,right_dupes)=row
        left_rate=matched_count/left_count if left_count else 0.0
        right_rate=matched_count/right_count if right_count else 0.0
        cardinality="1:1" if not left_dupes and not right_dupes else "N:1" if left_dupes and not right_dupes else "1:N" if not left_dupes else "N:N"
        fanout=joined_rows/left_rows if left_rows else 0.0
        return {"source_match_rate": left_rate, "target_match_rate": right_rate,
                "cardinality":cardinality,"fanout":fanout,"left_rows":int(left_rows),
                "right_rows":int(right_rows),"joined_rows":int(joined_rows),
                "matched_keys":int(matched_count)}
