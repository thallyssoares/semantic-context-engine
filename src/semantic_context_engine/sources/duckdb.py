"""Read-only metadata adapter for a consumer-owned DuckDB DB-API connection."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Tuple

from semantic_context_engine.sources.base import Source, SourceCapabilities


def assert_aggregate_only_query(query, dialect: str = "duckdb") -> None:
    """Reject aggregate queries whose returned row can contain source records.

    The contract is deliberately conservative: the outer SELECT must read a
    single aggregate CTE, and that CTE must be a one-row aggregate projection.
    Subqueries are recursively checked instead of being accepted merely because
    they occur beneath a SELECT.
    """
    from sqlglot import exp, parse

    statements = parse(query, read=dialect) if isinstance(query, str) else [query]
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ValueError("Aggregate query must be one SELECT")
    outer = statements[0]
    with_clause = outer.args.get("with_")
    ctes = (
        {cte.alias_or_name.casefold(): cte.this for cte in with_clause.expressions}
        if with_clause
        else {}
    )
    from_clause = outer.args.get("from_")
    sources = list(from_clause.find_all(exp.Table)) if from_clause else []
    if len(sources) != 1 or sources[0].name.casefold() not in ctes:
        raise ValueError("Aggregate query must return from one validated aggregate CTE")
    if not all(
        isinstance(projection, exp.Star)
        or (isinstance(projection, exp.Column) and projection.is_star)
        for projection in outer.expressions
    ):
        raise ValueError("Aggregate query outer projection must not expose row expressions")

    def aggregate_projection(select):
        if not isinstance(select, exp.Select) or select.args.get("group") is not None:
            return False
        if not select.expressions:
            return False
        for projection in select.expressions:
            node = projection.this if isinstance(projection, exp.Alias) else projection
            if isinstance(node, exp.Subquery):
                if not aggregate_projection(node.this):
                    return False
                continue
            nested_selects = list(node.find_all(exp.Subquery))
            for nested in nested_selects:
                if not aggregate_projection(nested.this):
                    return False

            def inside_subquery(candidate):
                parent = candidate.parent
                while parent is not None and parent is not node.parent:
                    if isinstance(parent, exp.Subquery):
                        return True
                    parent = parent.parent
                return False

            aggregate_nodes = [
                agg for agg in node.find_all(exp.AggFunc) if not inside_subquery(agg)
            ]
            if isinstance(node, exp.AggFunc):
                aggregate_nodes.append(node)
            if not aggregate_nodes:
                return False
            for column in node.find_all(exp.Column):
                if inside_subquery(column):
                    continue
                ancestor = column.parent
                inside_aggregate = False
                while ancestor is not None and ancestor is not node.parent:
                    if isinstance(ancestor, exp.AggFunc):
                        inside_aggregate = True
                        break
                    ancestor = ancestor.parent
                if not inside_aggregate:
                    return False
        return True

    aggregate = ctes[sources[0].name.casefold()]
    if not aggregate_projection(aggregate):
        raise ValueError("Aggregate CTE contains a non-aggregate or row-returning projection")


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
        self._constraint_diagnostics: dict[str, list[str]] = {}
        from semantic_context_engine.domain_contracts import (
            DiscriminatorProfilePolicyContract,
            JsonProfilePolicyContract,
        )

        for item in objects:
            if not isinstance(item, dict) or not item.get("key") or not item.get("fqn"):
                raise ValueError("DuckDB allowlist entries require key and fqn")
            key, fqn = str(item["key"]), str(item["fqn"])
            parts = fqn.split(".")
            if not 1 <= len(parts) <= 3 or any(not _IDENTIFIER.fullmatch(p) for p in parts):
                raise ValueError(f"Invalid DuckDB identifier in allowlist: {fqn!r}")
            if key in self._objects:
                raise ValueError(f"Duplicate DuckDB allowlist key: {key}")
            raw_profiles = item.get("json_profiles", [])
            if not isinstance(raw_profiles, list):
                raise ValueError("DuckDB JSON profile policies must be a list")
            try:
                profiles = [
                    JsonProfilePolicyContract.model_validate(profile).model_dump()
                    for profile in raw_profiles
                ]
            except Exception as exc:
                raise ValueError("DuckDB JSON profile policy is invalid") from exc
            if any(
                len(set(profile["approved_values"])) != len(profile["approved_values"])
                for profile in profiles
            ):
                raise ValueError("DuckDB JSON profile values must be unique")
            raw_slices = item.get("discriminator_profiles", [])
            if not isinstance(raw_slices, list):
                raise ValueError("DuckDB discriminator profiles must be a list")
            try:
                slice_profiles = [
                    DiscriminatorProfilePolicyContract.model_validate(policy).model_dump()
                    for policy in raw_slices
                ]
            except Exception as exc:
                raise ValueError("DuckDB discriminator profile policy is invalid") from exc
            if any(
                len(set(policy["approved_values"])) != len(policy["approved_values"])
                for policy in slice_profiles
            ):
                raise ValueError("DuckDB discriminator profile values must be unique")
            hierarchy_columns = item.get("hierarchy_columns")
            if hierarchy_columns is not None and (
                not isinstance(hierarchy_columns, list)
                or len(hierarchy_columns) > 32
                or any(not isinstance(column, str) or not column for column in hierarchy_columns)
                or len(set(hierarchy_columns)) != len(hierarchy_columns)
            ):
                raise ValueError("DuckDB hierarchy column policy is invalid")
            self._objects[key] = {
                **item,
                "_parts": parts,
                "_json_profiles": profiles,
                "_discriminator_profiles": slice_profiles,
            }

    @property
    def dialect(self) -> str:
        return "duckdb"

    @property
    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            ddl=True,
            grain_aggregate=True,
            relationship_aggregate=True,
            semistructured_profile=True,
            hierarchy_aggregate=True,
            relationship_key_transforms=True,
            bounded_sampling=True,
            column_statistics=True,
        )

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
        diagnostics = self._constraint_diagnostics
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
        declared_constraints = []
        for row in self.connection.execute(
            "SELECT constraint_type, constraint_column_names, referenced_table, "
            "referenced_column_names FROM duckdb_constraints() "
            "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
            "ORDER BY constraint_index",
            [catalog, schema, name],
        ).fetchall():
            constraint_type, cols, referenced_table, referenced_cols = row
            cols = list(cols or [])
            if constraint_type == "PRIMARY KEY":
                declared_constraints.append({"type": "primary_key", "columns": cols})
            elif constraint_type == "FOREIGN KEY":
                # DuckDB FKs refer within the same catalog/schema. A target
                # outside the explicit allowlist is never added to the catalog.
                matches = []
                for target_key, target_spec in self._objects.items():
                    target_parts = target_spec["_parts"]
                    if len(target_parts) == 3:
                        tc, ts, tn = target_parts
                        match = (tc.lower(), ts.lower(), tn.lower()) == (
                            catalog.lower(),
                            schema.lower(),
                            referenced_table.lower(),
                        )
                    elif len(target_parts) == 2:
                        ts, tn = target_parts
                        match = (catalog.lower(), ts.lower(), tn.lower()) == (
                            catalog.lower(),
                            schema.lower(),
                            referenced_table.lower(),
                        )
                    else:
                        match = (
                            schema.lower() == "main"
                            and target_parts[0].lower() == referenced_table.lower()
                        )
                    if match:
                        matches.append(target_key)
                if len(matches) == 1:
                    declared_constraints.append(
                        {
                            "type": "foreign_key",
                            "columns": cols,
                            "target": matches[0],
                            "target_columns": list(referenced_cols or []),
                        }
                    )
                else:
                    # Keep diagnostics deliberately value-free: do not echo the
                    # referenced name or inspect an object outside the allowlist.
                    code = (
                        "constraint_target_not_allowlisted"
                        if not matches
                        else "constraint_target_ambiguous_in_allowlist"
                    )
                    self._constraint_diagnostics.setdefault(key, []).append(code)
        return {
            "key": key,
            "fqn": spec["fqn"],
            "object_type": object_type,
            "description": spec.get("description"),
            "hint": spec.get("hint"),
            "table_comment": comment,
            "columns": columns,
            "ddl_raw": ddl_raw,
            "ddl_error": "DuckDB table DDL is not exposed by the metadata adapter"
            if not view
            else None,
            "dependencies": None,
            "variant_discriminators": spec.get("variant_discriminators"),
            "json_profiles": [dict(item) for item in spec["_json_profiles"]],
            "declared_constraints": declared_constraints,
            "constraint_diagnostics": list(self._constraint_diagnostics.get(key, [])),
        }

    def describe_many(self, keys=None):
        """Refresh per-read constraint diagnostics and describe only requested allowlisted objects."""
        self._constraint_diagnostics = {}
        return super().describe_many(keys)

    def profile_policies(self, key: str) -> list[dict]:
        """Return only the already validated opt-in profile policies."""
        if key not in self._objects:
            raise KeyError("Profile object is outside the source allowlist")
        return list(self._objects[key]["_json_profiles"])

    def discriminator_policies(self, key: str) -> list[dict]:
        if key not in self._objects:
            raise KeyError("Discriminator object is outside the source allowlist")
        return list(self._objects[key]["_discriminator_profiles"])

    def hierarchy_columns(self, key: str) -> list[str] | None:
        if key not in self._objects:
            raise KeyError("Hierarchy object is outside the source allowlist")
        value = self._objects[key].get("hierarchy_columns")
        return list(value) if isinstance(value, list) else None

    def condition_is_approved(self, key: str, condition: dict) -> bool:
        """Only configured discriminator values may constrain a proposal."""
        if key not in self._objects:
            return False
        column, operator, value = (
            condition.get("column"),
            condition.get("operator"),
            condition.get("value"),
        )
        for policy in self._objects[key]["_discriminator_profiles"]:
            if column == policy["column"] and (
                (operator == "eq" and value in policy["approved_values"])
                or (
                    operator == "in"
                    and isinstance(value, list)
                    and set(value) <= set(policy["approved_values"])
                )
            ):
                return True
        return False

    def column_coverage_by_slice(
        self, structural, column: str, discriminator: str, approved_values: list[str]
    ) -> list[dict]:
        """Return bounded count/non-null aggregates for approved slices only."""
        if (
            structural.key not in self._objects
            or column not in structural.columns
            or discriminator not in structural.columns
        ):
            raise ValueError("Coverage requires allowlisted existing columns")
        if (
            not approved_values
            or len(approved_values) > 16
            or any(not isinstance(value, str) for value in approved_values)
        ):
            raise ValueError("Coverage slices must be explicitly approved and bounded")
        if structural.key not in self._resolved:
            self.describe(structural.key)
        catalog, schema, name = self._resolved[structural.key]

        def ident(value: str) -> str:
            return '"' + value.replace('"', '""') + '"'

        table_sql = ".".join(ident(part) for part in (catalog, schema, name) if part)
        placeholders = ", ".join("?" for _ in approved_values)
        query = (
            f"SELECT CAST({ident(discriminator)} AS VARCHAR) AS slice, COUNT(*) AS rows, "
            f"COUNT({ident(column)}) AS non_null FROM {table_sql} "
            f"WHERE CAST({ident(discriminator)} AS VARCHAR) IN ({placeholders}) "
            "GROUP BY 1 ORDER BY 1"
        )
        from sqlglot import exp, parse

        statements = parse(query, read="duckdb")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Generated coverage query is invalid")
        rows = self.connection.execute(query, approved_values).fetchall()
        by_slice = {
            row[0]: {"slice": row[0], "rows": int(row[1]), "non_null": int(row[2])} for row in rows
        }
        return [
            by_slice.get(value, {"slice": value, "rows": 0, "non_null": 0})
            for value in sorted(approved_values)
        ]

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
        distinct_count = exp.select(exp.Count(this=exp.Star()).as_("n")).from_(
            groups.subquery("grain_groups")
        )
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

    def count_rows_and_distinct_by_slice(
        self, structural, columns: list[str], discriminator: str, approved_values: list[str]
    ) -> list[dict[str, Any]]:
        """Return per-approved-slice grain counts; no source rows leave DuckDB."""
        from sqlglot import exp, parse

        if structural.key not in self._objects:
            raise KeyError("Discriminator grain object is outside the source allowlist")
        if not columns or any(name not in structural.columns for name in columns):
            raise ValueError("Discriminator grain requires existing grain columns")
        if discriminator not in structural.columns or not approved_values:
            raise ValueError("Discriminator grain policy is invalid")
        policies = self.discriminator_policies(structural.key)
        if not any(
            item["column"] == discriminator and item["approved_values"] == approved_values
            for item in policies
        ):
            raise PermissionError("Discriminator values were not explicitly approved")
        if structural.key not in self._resolved:
            self.describe(structural.key)
        catalog, schema, name = self._resolved[structural.key]

        def ident(value: str) -> str:
            return '"' + value.replace('"', '""') + '"'

        table_sql = ".".join(ident(part) for part in (catalog, schema, name) if part)
        discriminator_sql = ident(discriminator)
        grain_sql = ", ".join(ident(column) for column in columns)
        placeholders = ", ".join("?" for _ in approved_values)
        query = f"""
            WITH filtered AS (
                SELECT CAST({discriminator_sql} AS VARCHAR) AS slice, {grain_sql}
                FROM {table_sql}
                WHERE CAST({discriminator_sql} AS VARCHAR) IN ({placeholders})
            ), row_counts AS (
                SELECT slice, COUNT(*) AS rows FROM filtered GROUP BY slice
            ), grain_groups AS (
                SELECT slice, {grain_sql} FROM filtered GROUP BY slice, {grain_sql}
            ), grain_counts AS (
                SELECT slice, COUNT(*) AS distinct_count FROM grain_groups GROUP BY slice
            )
            SELECT r.slice, r.rows, COALESCE(g.distinct_count, 0) AS distinct_count
            FROM row_counts AS r
            LEFT JOIN grain_counts AS g ON r.slice = g.slice
            ORDER BY r.slice
        """
        statements = parse(query, read="duckdb")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Generated discriminator grain query is invalid")
        result = self.connection.execute(query, approved_values).fetchall()
        by_slice = {
            row[0]: {"slice": row[0], "rows": int(row[1]), "distinct": int(row[2])}
            for row in result
        }
        return [
            by_slice.get(value, {"slice": value, "rows": 0, "distinct": 0})
            for value in sorted(approved_values)
        ]

    def profile_json_keys(self, key: str, *, profile_index: int = 0) -> dict:
        """Return approved-slice JSON path/type/count evidence, never leaf values.

        Profiling is disabled unless the allowlist entry contains a validated
        `json_profiles` policy. Depth and distinct paths are capped by policy;
        approved discriminator values are SQL parameters.
        """
        if key not in self._objects:
            raise KeyError("JSON profile object is outside the source allowlist")
        profiles = self._objects[key]["_json_profiles"]
        if isinstance(profile_index, bool) or not isinstance(profile_index, int):
            raise ValueError("JSON profile index must be an integer")
        if not 0 <= profile_index < len(profiles):
            raise PermissionError("JSON profile was not explicitly approved")
        policy = profiles[profile_index]
        structural = self.describe(key)
        json_column = policy["column"]
        discriminator = policy["discriminator_column"]
        if json_column not in structural["columns"] or discriminator not in structural["columns"]:
            raise ValueError("JSON profile references a missing structural column")
        if key not in self._resolved:
            raise KeyError("JSON profile object could not be resolved")
        catalog, schema, name = self._resolved[key]

        def ident(value: str) -> str:
            return '"' + value.replace('"', '""') + '"'

        table_sql = ".".join(ident(part) for part in (catalog, schema, name) if part)
        json_sql = ident(json_column)
        discriminator_sql = ident(discriminator)
        slices = policy["approved_values"]
        placeholders = ", ".join("?" for _ in slices)
        max_keys = policy["max_keys"]
        max_depth = policy["max_depth"]
        query = f"""
            WITH RECURSIVE
            filtered AS (
                SELECT ROW_NUMBER() OVER () AS doc_id,
                       CAST({discriminator_sql} AS VARCHAR) AS slice,
                       TRY_CAST({json_sql} AS JSON) AS doc
                FROM {table_sql}
                WHERE CAST({discriminator_sql} AS VARCHAR) IN ({placeholders})
            ),
            slice_counts AS (
                SELECT slice, COUNT(*) AS rows,
                       COUNT(*) FILTER (WHERE doc IS NULL) AS invalid_json_rows
                FROM filtered GROUP BY slice
            ),
            tree AS (
                SELECT f.doc_id, f.slice, j.id, j.parent, j.key, j.fullkey, j.type
                FROM filtered AS f
                CROSS JOIN LATERAL json_tree(f.doc) AS j
            ),
            tree_depth AS (
                SELECT doc_id, slice, id, parent, key, fullkey, type, 0 AS depth
                FROM tree WHERE parent IS NULL
                UNION ALL
                SELECT child.doc_id, child.slice, child.id, child.parent,
                       child.key, child.fullkey, child.type, parent.depth + 1
                FROM tree_depth AS parent
                JOIN tree AS child ON child.doc_id = parent.doc_id AND child.parent = parent.id
                WHERE parent.depth < {max_depth}
            ),
            key_counts AS (
                SELECT slice,
                       CASE WHEN depth = 1 THEN key
                            ELSE regexp_replace(fullkey, '\\[[0-9]+\\]', '[*]', 'g')
                       END AS json_key,
                       type AS value_type, COUNT(*) AS present
                FROM tree_depth
                WHERE depth BETWEEN 1 AND {max_depth}
                GROUP BY slice, json_key, value_type
            ),
            key_names AS (
                SELECT DISTINCT json_key FROM key_counts
                ORDER BY json_key LIMIT {max_keys + 1}
            )
            SELECT s.slice, s.rows, s.invalid_json_rows,
                   k.json_key, k.value_type, k.present
            FROM slice_counts AS s
            LEFT JOIN key_counts AS k ON k.slice = s.slice
            LEFT JOIN key_names AS n ON n.json_key = k.json_key
            WHERE k.json_key IS NULL OR n.json_key IS NOT NULL
            ORDER BY s.slice, k.json_key, k.value_type
        """
        # Identifiers are selected only from the validated policy and resolved
        # allowlist. Values remain parameters. Parse before execution to reject
        # malformed/multi-statement SQL; the query returns only aggregate rows.
        from sqlglot import exp, parse

        statements = parse(query, read="duckdb")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Generated JSON profile query is invalid")
        rows = self.connection.execute(query, slices).fetchall()
        discovered = sorted({row[3] for row in rows if row[3] is not None})
        partial = len(discovered) > max_keys
        permitted_keys = set(discovered[:max_keys])
        per_slice: dict[str, dict] = {}
        for slice_value, row_count, invalid_count, json_key, value_type, present in rows:
            entry = per_slice.setdefault(
                slice_value,
                {
                    "value": slice_value,
                    "rows": int(row_count),
                    "invalid_json_rows": int(invalid_count),
                    "keys": [],
                },
            )
            if json_key is not None and json_key in permitted_keys:
                entry["keys"].append(
                    {"key": json_key, "value_type": value_type, "present": int(present)}
                )
        return {
            "status": "partial" if partial else "complete",
            "column": json_column,
            "discriminator": discriminator,
            "slices": [per_slice[value] for value in sorted(per_slice)],
            "max_depth": max_depth,
            "limitations": ["bounded_json_paths", "leaf_values_not_returned"],
        }

    def sample_values(
        self,
        structural,
        columns: list[str],
        *,
        mode: str,
        max_rows: int,
        max_values: int,
        max_queries: int,
    ) -> dict:
        """Return explicitly selected values for transient prompt context only.

        Callers must enforce a column allowlist and redact before model use.
        Sampling is never persisted by this adapter. Each SELECT is bounded by
        LIMIT; the method reports its exact statement count.
        """
        if structural.key not in self._objects or structural.key not in self._resolved:
            self.describe(structural.key)
        if mode not in {"rows", "distinct"}:
            raise ValueError("Unsupported sample mode")
        if not columns or len(columns) > 32 or len(set(columns)) != len(columns):
            raise ValueError("Sampling requires 1 to 32 unique columns")
        if any(column not in structural.columns for column in columns):
            raise ValueError("Sampling references a missing structural column")
        if not 0 <= max_rows <= 100 or not 0 <= max_values <= 100:
            raise ValueError("Sampling limits are outside supported bounds")
        required_queries = 1 if mode == "rows" else len(columns)
        if isinstance(max_queries, bool) or max_queries < required_queries:
            raise ValueError("Sampling query budget is insufficient")
        catalog, schema, table = self._resolved[structural.key]

        def ident(value: str) -> str:
            return '"' + value.replace('"', '""') + '"'

        table_sql = ".".join(ident(part) for part in (catalog, schema, table) if part)
        queries = 0
        values: Any
        if mode == "rows":
            limit = max_rows
            query = (
                f"SELECT {', '.join(ident(column) for column in columns)} "
                f"FROM {table_sql} LIMIT {limit}"
            )
            from sqlglot import exp, parse

            parsed = parse(query, read="duckdb")
            if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
                raise ValueError("Generated sampling query is invalid")
            queries = 1
            rows = self.connection.execute(query).fetchmany(limit)
            values = [dict(zip(columns, row, strict=True)) for row in rows]
        else:
            values = {}
            from sqlglot import exp, parse

            for column in columns:
                query = (
                    f"SELECT DISTINCT {ident(column)} FROM {table_sql} "
                    f"WHERE {ident(column)} IS NOT NULL LIMIT {max_values}"
                )
                parsed = parse(query, read="duckdb")
                if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
                    raise ValueError("Generated sampling query is invalid")
                queries += 1
                values[column] = [row[0] for row in self.connection.execute(query).fetchall()]
        return {"status": "sampled", "mode": mode, "values": values, "query_count": queries}

    def profile_column_statistics(self, structural, columns: list[str]) -> dict:
        """Return bounded aggregate counts only; no profile values leave DuckDB."""
        if structural.key not in self._objects or structural.key not in self._resolved:
            self.describe(structural.key)
        if not columns or len(columns) > 32 or len(set(columns)) != len(columns):
            raise ValueError("Profiling requires 1 to 32 unique columns")
        if any(column not in structural.columns for column in columns):
            raise ValueError("Profiling references a missing structural column")
        catalog, schema, table = self._resolved[structural.key]

        def ident(value: str) -> str:
            return '"' + value.replace('"', '""') + '"'

        table_sql = ".".join(ident(part) for part in (catalog, schema, table) if part)
        projections = ["COUNT(*) AS row_count"]
        for index, column in enumerate(columns):
            col = ident(column)
            projections.extend(
                [f"COUNT({col}) AS non_null_{index}", f"COUNT(DISTINCT {col}) AS distinct_{index}"]
            )
        query = f"SELECT {', '.join(projections)} FROM {table_sql}"
        from sqlglot import exp, parse

        statements = parse(query, read="duckdb")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Generated profile query is invalid")
        row = self.connection.execute(query).fetchone()
        statistics = {
            column: {
                "rows": int(row[0]),
                "non_null": int(row[1 + index * 2]),
                "distinct": int(row[2 + index * 2]),
            }
            for index, column in enumerate(columns)
        }
        return {"status": "measured", "statistics": statistics, "query_count": 1}

    def hierarchy_dependency(self, structural, parent_column: str, child_column: str) -> dict:
        """Measure child -> parent functional dependency using aggregate counts only."""
        if structural.key not in self._objects:
            raise KeyError("Hierarchy object is outside the source allowlist")
        if parent_column not in structural.columns or child_column not in structural.columns:
            raise ValueError("Hierarchy columns must exist in the structural snapshot")
        if parent_column == child_column:
            raise ValueError("Hierarchy parent and child columns must differ")
        if structural.key not in self._resolved:
            self.describe(structural.key)
        catalog, schema, name = self._resolved[structural.key]
        table_sql = ".".join(
            '"' + part.replace('"', '""') + '"' for part in (catalog, schema, name) if part
        )
        parent_sql = '"' + parent_column.replace('"', '""') + '"'
        child_sql = '"' + child_column.replace('"', '""') + '"'
        query = f"""
            WITH mapped AS (
                SELECT {child_sql} AS child_value,
                       COUNT(DISTINCT {parent_sql}) +
                       CASE WHEN COUNT(*) FILTER (WHERE {parent_sql} IS NULL) > 0 THEN 1 ELSE 0 END
                           AS parent_values
                FROM {table_sql}
                GROUP BY {child_sql}
            )
            SELECT (SELECT COUNT(*) FROM {table_sql}) AS row_count,
                   COUNT(*) AS child_groups,
                   COUNT(*) FILTER (WHERE parent_values > 1) AS violating_groups,
                   COUNT(*) FILTER (WHERE child_value IS NULL) AS null_child_groups,
                   (SELECT COUNT(DISTINCT {parent_sql}) +
                       CASE WHEN COUNT(*) FILTER (WHERE {parent_sql} IS NULL) > 0 THEN 1 ELSE 0 END
                    FROM {table_sql}) AS parent_values
            FROM mapped
        """
        from sqlglot import exp, parse

        statements = parse(query, read="duckdb")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Generated hierarchy aggregate query is invalid")
        row = self.connection.execute(query).fetchone()
        if row is None:
            raise RuntimeError("Hierarchy aggregate returned no result")
        rows, groups, violations, null_groups, parent_values = (int(value or 0) for value in row)
        status = (
            "unverified"
            if rows == 0 or groups <= 1 or parent_values <= 1
            else "failed"
            if violations > 0
            else "verified"
        )
        return {
            "status": status,
            "rows": rows,
            "child_groups": groups,
            "parent_values": parent_values,
            "violating_child_groups": violations,
            "null_child_groups": null_groups,
            "nulls_count_as_a_mapping_value": True,
        }

    def relationship_metrics(
        self,
        left,
        right,
        left_keys: list[str],
        right_keys: list[str],
        *,
        conditions: list[dict] | None = None,
        key_transforms: list[dict] | None = None,
    ) -> dict:
        """One aggregate query. Match rate = matched normalized distinct keys / all
        normalized distinct keys (a NULL group counts once and never matches).
        Directional fanout is joined rows / matched rows on that side; legacy
        ``fanout`` remains joined rows / all source rows for compatibility.
        """
        from sqlglot import exp, parse_one

        if left.key not in self._objects or right.key not in self._objects:
            raise KeyError("Relationship objects must both be in the DuckDB allowlist")
        if left.key not in self._resolved:
            self.describe(left.key)
        if right.key not in self._resolved:
            self.describe(right.key)
        if (
            not left_keys
            or len(left_keys) != len(right_keys)
            or any(k not in left.columns for k in left_keys)
            or any(k not in right.columns for k in right_keys)
        ):
            raise ValueError(
                "Relationship keys must be non-empty existing columns with matching arity"
            )
        key_transforms = key_transforms or [
            {"source_transform": "identity", "target_transform": "identity"} for _ in left_keys
        ]
        if len(key_transforms) != len(left_keys):
            raise ValueError("Relationship transformations must match key arity")

        def category(dtype):
            upper = dtype.upper()
            if "DATE" in upper or "TIME" in upper:
                return "temporal"
            if any(t in upper for t in ("INT", "DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL")):
                return "numeric"
            if any(t in upper for t in ("CHAR", "TEXT", "STRING", "VARCHAR")):
                return "text"
            return "other"

        def effective_category(structural, column, transform, path):
            if transform in {"date", "month"}:
                return "temporal"
            if transform != "json_path":
                return category(structural.columns[column].data_type)
            for evidence in getattr(structural, "variant_keys", []):
                evidence_path = (
                    evidence.key if evidence.key.startswith("$.") else "$." + evidence.key
                )
                if evidence.column == column and evidence_path == path:
                    return category(evidence.value_type)
            return "other"

        for index, (left_key, right_key) in enumerate(zip(left_keys, right_keys)):
            transform = key_transforms[index]
            if effective_category(
                left,
                left_key,
                transform.get("source_transform", "identity"),
                transform.get("source_path"),
            ) != effective_category(
                right,
                right_key,
                transform.get("target_transform", "identity"),
                transform.get("target_path"),
            ):
                raise ValueError(
                    "Relationship key types are incompatible; explicit normalization is required"
                )

        def physical_table(key: str) -> exp.Table:
            catalog, schema, name = self._resolved[key]
            parts = [part for part in (catalog, schema, name) if part]
            value: exp.Expression = exp.to_identifier(parts[-1], quoted=True)
            for part in reversed(parts[:-1]):
                value = exp.Dot(this=exp.to_identifier(part, quoted=True), expression=value)
            return exp.Table(this=value)

        condition_params: list[Any] = []
        filter_ctes: dict[str, exp.Select] = {}
        for side, structural in (("source", left), ("target", right)):
            side_conditions = [item for item in (conditions or []) if item.get("side") == side]
            if not side_conditions:
                continue
            projection = exp.select(exp.Star()).from_(physical_table(structural.key))
            predicates: list[exp.Expression] = []
            for item in side_conditions:
                column = item["column"]
                if column not in (left.columns if side == "source" else right.columns):
                    raise ValueError("Relationship condition references a missing column")
                col = exp.Cast(
                    this=exp.column(column, quoted=True),
                    to=exp.DataType.build("VARCHAR", dialect="duckdb"),
                )
                operator = item["operator"]
                if operator == "eq":
                    condition_params.append(item["value"])
                    predicates.append(exp.EQ(this=col, expression=exp.Placeholder()))
                elif operator == "in":
                    condition_params.extend(item["value"])
                    values = [exp.Placeholder() for _ in item["value"]]
                    predicates.append(exp.In(this=col, expressions=values))
                elif operator == "is_null":
                    predicates.append(exp.Is(this=col, expression=exp.Null()))
                elif operator == "not_null":
                    predicates.append(exp.Not(this=exp.Is(this=col, expression=exp.Null())))
                else:
                    raise ValueError("Unsupported relationship condition")
            for predicate in predicates:
                projection = projection.where(predicate)
            filter_ctes[f"{side}_filtered"] = projection

        def table(key: str, side: str) -> exp.Expression:
            if any(item.get("side") == side for item in (conditions or [])):
                return exp.Table(this=exp.to_identifier(f"{side}_filtered"))
            return physical_table(key)

        def ident(value):
            return '"' + value.replace('"', '""') + '"'

        def transform_expression(alias, structural, key, index, side):
            column = f"{alias}.{ident(key)}"
            policy = key_transforms[index]
            kind = policy.get(f"{side}_transform", "identity")
            if kind == "identity":
                return column
            if kind == "date":
                return f"CAST({column} AS DATE)"
            if kind == "month":
                return f"CAST(DATE_TRUNC('month', CAST({column} AS TIMESTAMP)) AS DATE)"
            if kind == "json_path":
                path = policy[f"{side}_path"]
                path_sql = exp.Literal.string(path).sql(dialect="duckdb")
                json_value = f"JSON_EXTRACT({column}, {path_sql})"
                value_category = effective_category(structural, key, kind, path)
                if value_category == "numeric":
                    return f"TRY_CAST({json_value} AS DECIMAL(38, 10))"
                if value_category == "text":
                    return f"JSON_EXTRACT_STRING({column}, {path_sql})"
                raise ValueError("JSON path relationship value type is unsupported")
            raise ValueError("Relationship transform is unsupported")

        def normalized_key(alias, structural, keys, side):
            pieces = []
            empty_tests = []
            null_tests = []
            for index, key in enumerate(keys):
                transform = key_transforms[index].get(f"{side}_transform", "identity")
                dtype = effective_category(
                    structural,
                    key,
                    transform,
                    key_transforms[index].get(f"{side}_path"),
                )
                col = transform_expression(alias, structural, key, index, side)
                null_tests.append(f"{col} IS NULL")
                if dtype == "temporal":
                    pieces.append(f"CAST({col} AS DATE)::VARCHAR")
                elif dtype == "numeric":
                    pieces.append(f"CAST(CAST({col} AS DECIMAL(38, 10)) AS VARCHAR)")
                else:
                    normalized = (
                        f"REGEXP_REPLACE(UPPER(TRIM(CAST({col} AS VARCHAR))), '[^A-Z0-9]', '', 'g')"
                    )
                    pieces.append(normalized)
                    empty_tests.append(f"{normalized} = ''")
            empty_test = " OR ".join(empty_tests) or "FALSE"
            return (
                f"CASE WHEN ({' OR '.join(null_tests)}) OR ({empty_test}) THEN NULL "
                f"ELSE CONCAT_WS('|', {', '.join(pieces)}) END"
            )

        def null_test(alias, structural, keys, side):
            return " OR ".join(
                f"{transform_expression(alias, structural, key, index, side)} IS NULL"
                for index, key in enumerate(keys)
            )

        def empty_test(alias, structural, keys, side):
            tests = []
            for index, key in enumerate(keys):
                dtype = effective_category(
                    structural,
                    key,
                    key_transforms[index].get(f"{side}_transform", "identity"),
                    key_transforms[index].get(f"{side}_path"),
                )
                if dtype in {"temporal", "numeric"}:
                    continue
                col = transform_expression(alias, structural, key, index, side)
                tests.append(
                    f"REGEXP_REPLACE(UPPER(TRIM(CAST({col} AS VARCHAR))), '[^A-Z0-9]', '', 'g') = ''"
                )
            return " OR ".join(tests) or "FALSE"

        def raw_tuple(alias, structural, keys, side):
            values = []
            for index, key in enumerate(keys):
                col = transform_expression(alias, structural, key, index, side)
                dtype = effective_category(
                    structural,
                    key,
                    key_transforms[index].get(f"{side}_transform", "identity"),
                    key_transforms[index].get(f"{side}_path"),
                )
                values.append(
                    f"CAST({col} AS DECIMAL(38, 10))"
                    if dtype == "numeric"
                    else f"CAST({col} AS VARCHAR)"
                )
            return "(" + ", ".join(values) + ")"

        def parsed_expression(sql, alias=None):
            node = parse_one(sql, read="duckdb")
            return node.as_(alias) if alias else node

        lkeys = (
            exp.select(
                parsed_expression(normalized_key("l", left, left_keys, "source"), "k"),
                parsed_expression("COUNT(*)", "n"),
                parsed_expression(
                    f"COUNT(DISTINCT {raw_tuple('l', left, left_keys, 'source')})", "raw_variants"
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {null_test('l', left, left_keys, 'source')} THEN 1 ELSE 0 END)",
                    "null_rows",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {empty_test('l', left, left_keys, 'source')} THEN 1 ELSE 0 END)",
                    "empty_rows",
                ),
            )
            .from_(table(left.key, "source").as_("l"))
            .group_by(exp.Literal.number(1))
        )
        rkeys = (
            exp.select(
                parsed_expression(normalized_key("r", right, right_keys, "target"), "k"),
                parsed_expression("COUNT(*)", "n"),
                parsed_expression(
                    f"COUNT(DISTINCT {raw_tuple('r', right, right_keys, 'target')})",
                    "raw_variants",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {null_test('r', right, right_keys, 'target')} THEN 1 ELSE 0 END)",
                    "null_rows",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {empty_test('r', right, right_keys, 'target')} THEN 1 ELSE 0 END)",
                    "empty_rows",
                ),
            )
            .from_(table(right.key, "target").as_("r"))
            .group_by(exp.Literal.number(1))
        )
        matched = exp.select(
            parsed_expression("l.k"),
            parsed_expression("l.n").as_("ln"),
            parsed_expression("r.n").as_("rn"),
            parsed_expression("l.raw_variants").as_("lv"),
            parsed_expression("r.raw_variants").as_("rv"),
        ).from_(exp.Table(this=exp.to_identifier("lkeys")).as_("l"))
        matched = matched.join(
            exp.Table(this=exp.to_identifier("rkeys")).as_("r"),
            on=parsed_expression("l.k = r.k"),
        )

        def scalar_count(source):
            return exp.Subquery(this=exp.select(exp.Count(this=exp.Star())).from_(source))

        def scalar_sum(cte, field):
            select = exp.select(parsed_expression(f"COALESCE(SUM({field}), 0)"))
            select = select.from_(exp.Table(this=exp.to_identifier(cte)))
            return exp.Subquery(this=select.where(parsed_expression("k IS NULL")))

        agg = exp.select(
            scalar_count(table(left.key, "source")).as_("left_rows"),
            scalar_count(table(right.key, "target")).as_("right_rows"),
            scalar_count(exp.Table(this=exp.to_identifier("lkeys"))).as_("left_keys"),
            scalar_count(exp.Table(this=exp.to_identifier("rkeys"))).as_("right_keys"),
            scalar_sum("lkeys", "null_rows").as_("left_null_rows"),
            scalar_sum("rkeys", "null_rows").as_("right_null_rows"),
            scalar_sum("lkeys", "empty_rows").as_("left_empty_rows"),
            scalar_sum("rkeys", "empty_rows").as_("right_empty_rows"),
            parsed_expression("COUNT(*)", "matched_keys"),
            parsed_expression("COALESCE(SUM(m.ln), 0)", "matched_left_keys"),
            parsed_expression("COALESCE(SUM(m.rn), 0)", "matched_right_keys"),
            parsed_expression("COALESCE(SUM(m.ln * m.rn), 0)", "joined_rows"),
            parsed_expression("COALESCE(BOOL_OR(m.ln > 1), FALSE)", "left_dupes"),
            parsed_expression("COALESCE(BOOL_OR(m.rn > 1), FALSE)", "right_dupes"),
            parsed_expression("COALESCE(BOOL_OR(m.lv > 1), FALSE)", "left_normalization_collision"),
            parsed_expression(
                "COALESCE(BOOL_OR(m.rv > 1), FALSE)", "right_normalization_collision"
            ),
        ).from_(exp.Table(this=exp.to_identifier("matched")).as_("m"))
        query = exp.select(exp.Star()).from_(exp.Table(this=exp.to_identifier("agg")))
        for alias, cte in filter_ctes.items():
            query = query.with_(alias, as_=cte)
        query = (
            query.with_("lkeys", as_=lkeys)
            .with_("rkeys", as_=rkeys)
            .with_("matched", as_=matched)
            .with_("agg", as_=agg)
        )
        sql = query.sql(dialect="duckdb")
        assert_aggregate_only_query(query, dialect="duckdb")
        row = self.connection.execute(sql, condition_params).fetchone()
        if row is None or len(row) != 16:
            raise RuntimeError("DuckDB relationship aggregate returned invalid result")
        (
            left_rows,
            right_rows,
            left_count,
            right_count,
            left_null_rows,
            right_null_rows,
            left_empty_rows,
            right_empty_rows,
            matched_count,
            matched_left,
            matched_right,
            joined_rows,
            left_dupes,
            right_dupes,
            left_collision,
            right_collision,
        ) = row
        left_rate = matched_count / left_count if left_count else 0.0
        right_rate = matched_count / right_count if right_count else 0.0
        cardinality = (
            "unknown"
            if not matched_count
            else "1:1"
            if not left_dupes and not right_dupes
            else "N:1"
            if left_dupes and not right_dupes
            else "1:N"
            if not left_dupes
            else "N:N"
        )
        fanout = joined_rows / left_rows if left_rows else 0.0
        source_fanout = joined_rows / matched_left if matched_left else 0.0
        target_fanout = joined_rows / matched_right if matched_right else 0.0
        return {
            "source_match_rate": left_rate,
            "target_match_rate": right_rate,
            "cardinality": cardinality,
            "fanout": fanout,
            "left_rows": int(left_rows),
            "right_rows": int(right_rows),
            "joined_rows": int(joined_rows),
            "matched_keys": int(matched_count),
            "source_distinct_keys": int(left_count),
            "target_distinct_keys": int(right_count),
            "source_null_key_rows": int(left_null_rows),
            "target_null_key_rows": int(right_null_rows),
            "source_empty_key_rows": int(left_empty_rows),
            "target_empty_key_rows": int(right_empty_rows),
            "matched_source_rows": int(matched_left),
            "matched_target_rows": int(matched_right),
            "source_fanout": source_fanout,
            "target_fanout": target_fanout,
            "source_side_preserved": source_fanout <= 1.0,
            "target_side_preserved": target_fanout <= 1.0,
            "normalization_collision": bool(left_collision or right_collision),
        }
