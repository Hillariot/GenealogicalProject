"""Readable quality and common-cohort comparison, without invented measurements."""

import json


def cell(value):
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace("|", "&#124;")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def rates(summary):
    metrics = (summary.get("metrics") or {}).get("diplomatic")
    return [
        metrics[key]["rate"] if metrics and metrics[key]["rate"] is not None else "unavailable"
        for key in ("cer", "wer")
    ]


def quality_markdown(report):
    lines = [
        "# OCR quality report",
        "",
        f"Status: {report['status']}. Rates are ratios, not percentages; unavailable means no defined measurement.",
        f"Dataset pages: {report.get('dataset_pages_total', 'unavailable')} (before cohort/approval selection).",
        "",
        "Synthetic cohorts contain artificial test fixtures, never measurements of historical OCR quality.",
        "",
        "Error categories overlap across character/word levels; prereform and line-break tags overlap with edits. Do not sum categories as a total error count.",
    ]
    for model in report["models"]:
        name = model.get("alias", model["model_id"])
        lines += [
            "",
            f"## {cell(name)} / {cell(model.get('variant', 'saved'))}",
            "",
            f"Provider: {cell(model['engine'])}; version: {cell(model['model_version'])}; cohort: {model['cohort']}; group: {model['group_id']}",
            "",
            "Configuration: "
            + cell(json.dumps(model.get("configuration", {}), ensure_ascii=False)),
            "",
            "| Document | Pages | Recognized | Evaluated | Skipped | CER | WER |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for category, summary in [
            ("__all__", model["summary"]),
            *model["by_document_type"].items(),
        ]:
            cer, wer = rates(summary)
            lines.append(
                f"| {category} | {summary['pages_total']} | {summary['pages_recognized']} | {summary['pages_evaluated']} | {summary['pages_skipped']} | {cer} | {wer} |"
            )
        for category, summary in [
            ("__all__", model["summary"]),
            *model["by_document_type"].items(),
        ]:
            reasons = summary["not_evaluated_reasons"]
            if reasons:
                lines += [
                    "",
                    f"Skip reasons ({category}, counts by unit, may overlap): {cell(json.dumps(reasons, ensure_ascii=False))}",
                    "",
                ]
        lines += ["", "Error counts by document (overlapping categories):", ""]
        skipped = [
            r
            for r in report["units"]
            if r["model_group_id"] == model["group_id"] and r["status"] != "EVALUATED"
        ]
        if skipped:
            lines += ["", "Skipped units:", ""]
            lines.extend(
                f"- {cell(row['image_id'])}/{cell(row['unit_id'])}: {cell(', '.join(row['reasons']))}"
                for row in skipped
            )
            lines.append("")
        for category, summary in [
            ("__all__", model["summary"]),
            *model["by_document_type"].items(),
        ]:
            analysis = summary["error_analysis"]
            lines.append(
                f"- {category}: "
                + (
                    cell(json.dumps(analysis["counts"], ensure_ascii=False))
                    if analysis["units_analyzed"]
                    else "not evaluated"
                )
            )
        lines += ["", "Examples (reference → OCR):", ""]
        for category, examples in model["summary"]["error_analysis"]["examples"].items():
            for example in examples:
                lines.append(
                    f"- {category}, {cell(example['image_id'])}: {cell(json.dumps(example['reference'], ensure_ascii=False))} → {cell(json.dumps(example['hypothesis'], ensure_ascii=False))}"
                )
        failures = [
            {"image_id": e["image_id"], "status": e["status"], "errors": e["errors"]}
            for e in model.get("executions", [])
            if e["status"] != "success"
        ]
        if failures:
            lines += ["", "Execution issues: " + cell(json.dumps(failures, ensure_ascii=False))]
    lines += ["", "## Comparison on common evaluated units", ""]
    by_id = {m["group_id"]: m for m in report["models"]}
    pairs = report.get("quality_comparisons", [])
    if not pairs:
        lines.append("No model pairs available; comparison not performed.")
    for pair in pairs:
        names = [
            by_id[key].get("alias", by_id[key]["model_id"])
            + " / "
            + by_id[key].get("variant", "saved")
            for key in pair["groups"]
        ]
        lines += [
            f"- {cell(' vs '.join(names))}, {pair['document_type']}: shared units={len(pair['shared_units'])}; evaluated={pair['evaluated_units']}; same evaluated set={pair['same_evaluated_units']}."
        ]
        lines.append(
            "  Processed page sets: "
            + cell(json.dumps(pair["processed_pages"], ensure_ascii=False))
        )
        for name, summary in zip(names, pair["scores"], strict=True):
            cer, wer = rates(summary)
            lines.append(
                f"  {cell(name)}: CER={cer}; WER={wer}; errors={cell(json.dumps(summary['error_analysis']['counts']))}."
            )
        if not pair["same_evaluated_units"]:
            lines.append(
                "  Coverage differs; exclusive units: "
                + cell(
                    json.dumps(
                        {"left": pair["only_left"], "right": pair["only_right"]}, ensure_ascii=False
                    )
                )
            )
    if report.get("input_errors"):
        lines += ["", "## Input issues", ""]
        lines.extend(
            "- " + cell(json.dumps(issue, ensure_ascii=False)) for issue in report["input_errors"]
        )
    lines += [
        "",
        "Detailed units, hashes, normalization configuration and soft metrics: report.json and CSV exports.",
    ]
    return "\n".join(lines) + "\n"
