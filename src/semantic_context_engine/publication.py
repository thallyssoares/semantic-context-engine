"""Versioned publication and final sync report assembly."""


def publish_or_report(
    registry,
    candidate,
    semantic_data,
    baseline_pointer,
    override_revision,
    report,
    ddl_unavailable,
    enrichment_report,
    publish,
):
    """Publish the prepared candidate once, or return its dry-run report.

    The registry remains the sole owner of baseline/override CAS and rollback.
    """
    if publish:
        try:
            publish_report = registry.publish(
                candidate,
                semantic_data=semantic_data,
                expected_pointer=baseline_pointer,
                expected_override_revision=override_revision,
            )
        except Exception as exc:
            from semantic_context_engine.errors import PublicationConflictError

            if not isinstance(exc, PublicationConflictError):
                from semantic_context_engine.errors import (
                    StorageError,
                    safe_error_label,
                )

                wrapped = StorageError("Catalog publication storage operation failed")
                wrapped.__cause__ = exc
                report["status"] = "failed"
                report.setdefault("failed", {})["publish"] = safe_error_label(wrapped)
                return report
            # Another publisher may win after this sync computed its preview.
            # Return an explicit conflict and do not expose the stale preview
            # as if it described the published state.
            try:
                active_after_conflict = registry.load_active()
                current_baseline = active_after_conflict.version if active_after_conflict else None
            except Exception:
                current_baseline = None
                # Keep the conflict result stable; do not expose backend details.
            return {
                "status": "failed",
                "baseline": current_baseline,
                "compiled_against": baseline_pointer.get("version")
                if isinstance(baseline_pointer, dict)
                else None,
                "active_at_failure": current_baseline,
                "candidate": candidate.version,
                "added": [],
                "changed": {},
                "removed": [],
                "unchanged": [],
                "failed": {
                    "publish": (
                        "Overrides changed during compilation; publish aborted"
                        if "Overrides changed" in str(exc)
                        else "Concurrent publication conflict (publication_conflict)"
                    )
                },
                "ddl_unavailable": ddl_unavailable,
                "override_conflicts": report.get("override_conflicts", []),
                "constraint_diagnostics": report.get("constraint_diagnostics", []),
            }
        # Merge reports: prefer report values, override with publish_report where available
        merged = {
            "status": publish_report.get("status", report.get("status", "unknown")),
            "baseline": publish_report.get("baseline", report.get("baseline")),
            "candidate": publish_report.get("candidate", report.get("candidate")),
            "added": publish_report.get("added", report.get("added", [])),
            "changed": publish_report.get("changed", report.get("changed", {})),
            "removed": publish_report.get("removed", report.get("removed", [])),
            "unchanged": publish_report.get("unchanged", report.get("unchanged", [])),
            "failed": publish_report.get("failed", report.get("failed", {})),
            "ddl_unavailable": report["ddl_unavailable"],
            "override_conflicts": publish_report.get(
                "override_conflicts", report.get("override_conflicts", [])
            ),
        }
        if "relations" in report:
            merged["relations"] = report["relations"]
        if "constraint_diagnostics" in report:
            merged["constraint_diagnostics"] = report["constraint_diagnostics"]
        if enrichment_report is not None:
            merged["enrichment"] = enrichment_report
        return merged

    if enrichment_report is not None:
        report["enrichment"] = enrichment_report
    return report
