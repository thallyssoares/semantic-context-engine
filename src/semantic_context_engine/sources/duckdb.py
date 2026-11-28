"""Read-only metadata adapter for a consumer-owned DuckDB DB-API connection."""

from __future__ import annotations

import re
from typing import Dict, Iterable, Tuple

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

    @property
    def dialect(self) -> str:
        return "duckdb"

    @property
    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(ddl=True, grain_aggregate=True, relationship_aggregate=True)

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
            "declared_constraints": declared_constraints,
            "constraint_diagnostics": list(self._constraint_diagnostics.get(key, [])),
        }

    def describe_many(self, keys=None):
        """Refresh per-read constraint diagnostics and describe only requested allowlisted objects."""
        self._constraint_diagnostics = {}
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

    def relationship_metrics(
        self, left, right, left_keys: list[str], right_keys: list[str]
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

        def category(dtype):
            upper = dtype.upper()
            if "DATE" in upper or "TIME" in upper:
                return "temporal"
            if any(t in upper for t in ("INT", "DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL")):
                return "numeric"
            if any(t in upper for t in ("CHAR", "TEXT", "STRING", "VARCHAR")):
                return "text"
            return "other"

        for left_key, right_key in zip(left_keys, right_keys):
            if category(left.columns[left_key].data_type) != category(
                right.columns[right_key].data_type
            ):
                raise ValueError(
                    "Relationship key types are incompatible; explicit normalization is required"
                )

        def table(key: str) -> exp.Table:
            catalog, schema, name = self._resolved[key]
            parts = [part for part in (catalog, schema, name) if part]
            value: exp.Expression = exp.to_identifier(parts[-1], quoted=True)
            for part in reversed(parts[:-1]):
                value = exp.Dot(this=exp.to_identifier(part, quoted=True), expression=value)
            return exp.Table(this=value)

        def ident(value):
            return '"' + value.replace('"', '""') + '"'

        def normalized_key(alias, structural, keys):
            pieces = []
            empty_tests = []
            null_tests = []
            for key in keys:
                dtype = structural.columns[key].data_type.upper()
                col = f"{alias}.{ident(key)}"
                null_tests.append(f"{col} IS NULL")
                if "DATE" in dtype or "TIME" in dtype:
                    pieces.append(f"CAST({col} AS DATE)::VARCHAR")
                elif category(dtype) == "numeric":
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

        def null_test(alias, keys):
            return " OR ".join(f"{alias}.{ident(k)} IS NULL" for k in keys)

        def empty_test(alias, structural, keys):
            tests = []
            for key in keys:
                if category(structural.columns[key].data_type) in {
                    "temporal",
                    "numeric",
                }:
                    continue
                col = f"{alias}.{ident(key)}"
                tests.append(
                    f"REGEXP_REPLACE(UPPER(TRIM(CAST({col} AS VARCHAR))), '[^A-Z0-9]', '', 'g') = ''"
                )
            return " OR ".join(tests) or "FALSE"

        def raw_tuple(alias, structural, keys):
            values = []
            for key in keys:
                col = f"{alias}.{ident(key)}"
                values.append(
                    f"CAST({col} AS DECIMAL(38, 10))"
                    if category(structural.columns[key].data_type) == "numeric"
                    else f"CAST({col} AS VARCHAR)"
                )
            return "(" + ", ".join(values) + ")"

        def parsed_expression(sql, alias=None):
            node = parse_one(sql, read="duckdb")
            return node.as_(alias) if alias else node

        lkeys = (
            exp.select(
                parsed_expression(normalized_key("l", left, left_keys), "k"),
                parsed_expression("COUNT(*)", "n"),
                parsed_expression(
                    f"COUNT(DISTINCT {raw_tuple('l', left, left_keys)})", "raw_variants"
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {null_test('l', left_keys)} THEN 1 ELSE 0 END)",
                    "null_rows",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {empty_test('l', left, left_keys)} THEN 1 ELSE 0 END)",
                    "empty_rows",
                ),
            )
            .from_(table(left.key).as_("l"))
            .group_by(exp.Literal.number(1))
        )
        rkeys = (
            exp.select(
                parsed_expression(normalized_key("r", right, right_keys), "k"),
                parsed_expression("COUNT(*)", "n"),
                parsed_expression(
                    f"COUNT(DISTINCT {raw_tuple('r', right, right_keys)})",
                    "raw_variants",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {null_test('r', right_keys)} THEN 1 ELSE 0 END)",
                    "null_rows",
                ),
                parsed_expression(
                    f"SUM(CASE WHEN {empty_test('r', right, right_keys)} THEN 1 ELSE 0 END)",
                    "empty_rows",
                ),
            )
            .from_(table(right.key).as_("r"))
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
            scalar_count(table(left.key)).as_("left_rows"),
            scalar_count(table(right.key)).as_("right_rows"),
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
        query = (
            exp.select(exp.Star())
            .from_(exp.Table(this=exp.to_identifier("agg")))
            .with_("lkeys", as_=lkeys)
            .with_("rkeys", as_=rkeys)
            .with_("matched", as_=matched)
            .with_("agg", as_=agg)
        )
        sql = query.sql(dialect="duckdb")
        assert_aggregate_only_query(query, dialect="duckdb")
        row = self.connection.execute(sql).fetchone()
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
