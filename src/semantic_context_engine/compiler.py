"""Structural compilation from an allowlisted source against a pinned baseline."""

from typing import Any, Callable, Dict, List, Set

from semantic_context_engine.registry import Registry
from semantic_context_engine.sources.base import Source
from semantic_context_engine.models import ObjectSnapshot, VariantKey

from semantic_context_engine.normalization import normalize_object_metadata
from semantic_context_engine.errors import SourceError, StorageError, safe_error_label


class StructuralCompiler:
    """Build a validated structural candidate against one pinned baseline.

    Dependencies are explicit; this stage never reaches through an engine facade.
    """

    def __init__(
        self,
        *,
        config: Any,
        source: Source,
        registry: Registry,
        failure_report: Callable[[str], dict],
        first_sync_report: Callable[..., dict],
        subsequent_sync_report: Callable[..., dict],
    ):
        self.config = config
        self.source = source
        self.registry = registry
        self.failure_report = failure_report
        self.first_sync_report = first_sync_report
        self.subsequent_sync_report = subsequent_sync_report

    def compile(self, publish=False, expected_baseline=None):
        # 1. Carregar allowlist e descrever objetos (apenas keys da allowlist)
        allowlist = self.config.object_keys
        # Fail closed even when a config object is mutated after validation.
        if not allowlist:
            return {
                "early_report": self.failure_report(
                    "Explicit non-empty object allowlist is required"
                )
            }
        # Pin a single immutable baseline before source inspection or compilation.
        # A caller may pass a previously captured token to model a long-running
        # compile; publication must still compare against that exact token.
        try:
            baseline_pointer = (
                self.registry.read_active_pointer()
                if expected_baseline is None
                else expected_baseline
            )
            baseline = self.registry.load_active(pointer=baseline_pointer)
            override_revision = self.registry.override_revision()
        except Exception as exc:
            label = safe_error_label(exc)
            if label == "operation_failed":
                storage_error = StorageError("Catalog storage read failed")
                storage_error.__cause__ = exc
                label = safe_error_label(storage_error)
            return {"early_report": self.failure_report(f"Catalog baseline unavailable ({label})")}
        try:
            raw_objects = self.source.describe_many(list(allowlist))
            if not isinstance(raw_objects, dict):
                raise TypeError("Source.describe_many() must return a mapping")
        except KeyError:
            # A missing requested key is a per-object failure, while other
            # source exceptions remain a source-level failure.
            try:
                available = set(self.source.allowlist())
            except Exception:
                return {
                    "early_report": self.failure_report(
                        f"Source metadata unavailable ({safe_error_label(SourceError())})"
                    )
                }
            missing = set(allowlist) - available
            if not missing:
                return {
                    "early_report": self.failure_report(
                        f"Source metadata unavailable ({safe_error_label(SourceError())})"
                    )
                }
            try:
                present = [key for key in allowlist if key in available]
                raw_objects = self.source.describe_many(present) if present else {}
            except Exception:
                return {
                    "early_report": self.failure_report(
                        f"Source metadata unavailable ({safe_error_label(SourceError())})"
                    )
                }
        except Exception as e:
            source_error = SourceError("Source metadata read failed")
            source_error.__cause__ = e
            return {
                "early_report": self.failure_report(
                    f"Source metadata unavailable ({safe_error_label(source_error)})"
                )
            }

        extras = set(raw_objects) - set(allowlist)
        if extras:
            return {
                "early_report": self.failure_report(
                    "Source returned non-allowlisted objects: "
                    + ", ".join(sorted(map(str, extras)))
                )
            }
        for key, raw in raw_objects.items():
            if not isinstance(raw, dict) or raw.get("key") != key:
                return {
                    "early_report": self.failure_report(
                        f"Source returned invalid metadata identity for allowlisted key {key!r}"
                    )
                }
            configured = self.config.object_fqns.get(key)
            returned = raw.get("fqn")
            if not isinstance(returned, str) or not isinstance(configured, str):
                return {
                    "early_report": self.failure_report(
                        f"Source physical identity is missing for allowlisted key {key!r}"
                    )
                }

            def canonical(value):
                return tuple(part.strip().strip('"`[]').casefold() for part in value.split("."))

            if canonical(returned) != canonical(configured):
                return {
                    "early_report": self.failure_report(
                        f"Source physical identity mismatch for allowlisted key {key!r}"
                    )
                }
        # 2. Normalizar cada objeto
        snapshots_objects: Dict[str, ObjectSnapshot] = {}
        ddl_unavailable: List[Dict[str, str]] = []
        # Chaves da allowlist que faltam no description do source
        missing_keys: Set[str] = set()
        for key in allowlist or []:
            if key not in raw_objects:
                missing_keys.add(key)

        # Separar missing keys que estavam no baseline (remoção) de ones que sao realmente novos (falha).
        # A distincao considera se a key ainda esta no object_keys do config:
        # - se object_keys NÃO inclui a key -> e remocao intencional (teste 1.3)
        # - se object_keys INCLUI a key -> e falha de source incompleta (teste 1.6)
        removed_via_missing: Set[str] = set()
        truly_missing_keys: Set[str] = set()
        object_keys_set = set(self.config.object_keys) if self.config.object_keys else set()
        for key in sorted(missing_keys):
            in_object_keys = key in object_keys_set
            baseline_obj = None
            try:
                base_registry = self.registry
                base_baseline = base_registry.load_active()
                baseline_obj = base_baseline.objects.get(key) if base_baseline else None
            except Exception:
                baseline_obj = None
            if baseline_obj is not None and not in_object_keys:
                removed_via_missing.add(key)
            else:
                truly_missing_keys.add(key)

        # Initialize failed dict for truly missing keys and normalization errors
        failed: Dict[str, str] = {}
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        for key, raw in raw_objects.items():
            try:
                if not isinstance(raw, dict):
                    raise TypeError("metadata must be a mapping")
                if raw.get("key") != key:
                    raise ValueError(
                        f"metadata key {raw.get('key')!r} does not match returned key {key!r}"
                    )
                obj = normalize_object_metadata(
                    raw, dialect=getattr(self.source, "dialect", "generic")
                )
                # Opt-in JSON evidence is folded into the structural variant
                # contract before diffing so a new approved key/type invalidates
                # dependent semantic work. Only key/type/slice metadata survives.
                policies = raw.get("json_profiles", [])
                profile_reader = getattr(self.source, "profile_json_keys", None)
                if policies and callable(profile_reader):
                    observed = []
                    for profile_index in range(len(policies)):
                        profile = profile_reader(key, profile_index=profile_index)
                        for slice_item in profile.get("slices", []):
                            for key_item in slice_item.get("keys", []):
                                observed.append(
                                    {
                                        "column": profile["column"],
                                        "discriminator": f"{profile['discriminator']}={slice_item['value']}",
                                        "key": key_item["key"],
                                        "value_type": key_item["value_type"],
                                        "rows": slice_item["rows"],
                                        "present": key_item["present"],
                                        "status": profile["status"],
                                    }
                                )
                    observed.sort(
                        key=lambda item: (
                            item["column"],
                            item["discriminator"],
                            item["key"],
                            item["value_type"],
                        )
                    )
                    obj.variant_keys = [VariantKey(**item) for item in observed]
                    from semantic_context_engine.normalization import compute_fingerprint

                    obj.fingerprint = compute_fingerprint(
                        fqn=obj.fqn,
                        object_type=obj.object_type,
                        description=obj.description,
                        hint=obj.hint,
                        table_comment=obj.table_comment,
                        columns={
                            name: {
                                "data_type": col.data_type,
                                "nullable": col.nullable,
                                "comment": col.comment,
                            }
                            for name, col in obj.columns.items()
                        },
                        ddl_canonical=obj.ddl_canonical,
                        variant_keys=observed,
                        declared_constraints=obj.declared_constraints,
                    )
                snapshots_objects[key] = obj
                if obj.ddl_error:
                    ddl_unavailable.append({"key": key, "error": "ddl_unavailable"})
            except Exception:
                failed[key] = "metadata_validation_failed"

        # 3. Construir candidate snapshot
        from semantic_context_engine.models import StructuralSnapshot as SS

        candidate = SS(
            version=__import__("datetime")
            .datetime.now(__import__("datetime").timezone.utc)
            .strftime("%Y%m%dT%H%M%S.%fZ"),
            objects=snapshots_objects,
        )

        # 4. Use the baseline captured before compilation.
        registry = self.registry
        if baseline is not None:
            # Freeze unchanged objects so a later semantic-only publish does not
            # refresh structural timestamps or rewrite stable metadata.
            for key, obj in list(candidate.objects.items()):
                old = baseline.objects.get(key)
                if old is not None and old.fingerprint == obj.fingerprint:
                    candidate.objects[key] = old

        # 5. Calcular diff e report
        if not baseline:
            report = self.first_sync_report(candidate, publish=publish)
        else:
            report = self.subsequent_sync_report(baseline, candidate, publish=publish)

        # Connector diagnostics are an allowlisted projection, not free-form
        # source text: expose only known codes and the already authorized object
        # key. In particular, never echo a referenced non-allowlisted FQN.
        safe_constraint_codes = {
            "constraint_target_not_allowlisted",
            "constraint_target_ambiguous_in_allowlist",
        }
        constraint_diagnostics = []
        for key, raw in raw_objects.items():
            if not isinstance(raw, dict):
                continue
            codes = raw.get("constraint_diagnostics", [])
            if isinstance(codes, list):
                for code in codes:
                    if isinstance(code, str) and code in safe_constraint_codes:
                        constraint_diagnostics.append({"object": key, "code": code})
        if constraint_diagnostics:
            report["constraint_diagnostics"] = constraint_diagnostics

        # Update report with removal info for keys that were in baseline but missing from source
        for key in removed_via_missing:
            if key in report.get("removed", []):
                pass  # already there
            else:
                report.setdefault("removed", []).append(key)
        # Report truly missing keys in failed
        for key in truly_missing_keys:
            failed[key] = "Allowlisted object was not found in source"

        # Never publish an incomplete candidate after a missing or invalid
        # allowlisted object. Only treat as failure if there are truly missing keys
        # (not previously active ones that are being removed).
        if truly_missing_keys or failed:
            report["status"] = "failed"
            report.setdefault("failed", {}).update(failed)
            return {"early_report": report}
        return {
            "allowlist": allowlist,
            "baseline_pointer": baseline_pointer,
            "baseline": baseline,
            "override_revision": override_revision,
            "raw_objects": raw_objects,
            "snapshots_objects": snapshots_objects,
            "ddl_unavailable": ddl_unavailable,
            "removed_via_missing": removed_via_missing,
            "truly_missing_keys": truly_missing_keys,
            "failed": failed,
            "candidate": candidate,
            "registry": registry,
            "report": report,
        }
