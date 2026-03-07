from __future__ import annotations

from typing import Any

from shinydex_agent.core.artifacts import write_json, write_text
from shinydex_agent.core.run_context import RunContext


def render_probe_report(summary: dict[str, Any]) -> str:
    probe = summary["probe"]
    lines = [
        "# Probe Report",
        "",
        f"- Run ID: {summary.get('run_id') or 'n/a'}",
        f"- Timestamp: {summary['timestamp']}",
        f"- Base URL: {probe['base_url']}",
        f"- Platform: {probe.get('platform') or 'unknown'}",
        f"- Game title: {probe.get('game_title') or 'unavailable'}",
        f"- Game code: {probe.get('game_code') or 'unavailable'}",
        f"- Current frame: {probe.get('current_frame') if probe.get('current_frame') is not None else 'unavailable'}",
        f"- Memory domains: {', '.join(probe.get('memory_domains') or []) or 'unavailable'}",
    ]

    if summary.get("rom_path"):
        lines.append(f"- ROM path: {summary['rom_path']}")
    if summary.get("state_path"):
        lines.append(f"- State path: {summary['state_path']}")
    if summary.get("screenshot_path"):
        lines.append(f"- Screenshot path: {summary['screenshot_path']}")

    return "\n".join(lines) + "\n"


def write_probe_report(run_context: RunContext, summary: dict[str, Any]) -> None:
    write_json(run_context.summary_path, summary)
    write_text(run_context.report_path, render_probe_report(summary))


def render_run_report(summary: dict[str, Any]) -> str:
    lines = [
        "# Run Report",
        "",
        f"- Run ID: {summary['run_id']}",
        f"- Timestamp: {summary['timestamp']}",
        f"- Status: {summary.get('status', 'completed')}",
        f"- Method: {summary['method_kind']}",
        f"- Game ID: {summary['game_id']}",
        f"- Attempt limit: {summary['attempt_limit']}",
        f"- Attempts total: {summary['attempts_total']}",
        f"- Attempts succeeded: {summary.get('attempts_succeeded_total', summary['attempts_total'])}",
        f"- Attempts failed: {summary.get('failed_attempts_total', 0)}",
        f"- Runtime seconds: {summary['runtime_seconds']}",
        f"- Attempt rate per minute: {summary['attempt_rate_per_min']}",
        f"- Attempt failure rate: {summary.get('attempt_failure_rate', 0.0)}",
        f"- Recoveries total: {summary.get('recoveries_total', 0)}",
        f"- Max consecutive failed attempts: {summary.get('consecutive_failed_attempts_max', 0)}",
        f"- High-level recoveries total: {summary.get('high_level_recoveries_total', 0)}",
        f"- Progress stalls total: {summary.get('progress_stalls_total', 0)}",
        f"- Emulator disconnects total: {summary.get('emulator_disconnects_total', 0)}",
        f"- Shiny found: {summary['shiny_found']}",
        f"- Jitter range: {summary.get('jitter_frames_min', 0)}-{summary.get('jitter_frames_max', 0)} frames",
        f"- Distinct PIDs: {summary.get('distinct_pid_count', 0)}",
        f"- Duplicate PIDs: {summary.get('duplicate_pid_count', 0)}",
    ]
    if summary.get("runtime_limit_hours") is not None:
        lines.append(f"- Runtime limit hours: {summary['runtime_limit_hours']}")
    lines.append(f"- Attempt failure recovery limit: {summary.get('attempt_failure_recovery_limit', 0)}")
    lines.append(f"- Progress stall timeout seconds: {summary.get('progress_stall_timeout_seconds', 0)}")
    lines.append(f"- High-level recovery limit: {summary.get('high_level_recovery_limit', 0)}")
    if summary.get("error_message"):
        lines.append(f"- Error: {summary['error_message']}")
    if summary.get("target_label"):
        lines.append(f"- Target label: {summary['target_label']}")
    if summary.get("state_path"):
        lines.append(f"- State path: {summary['state_path']}")
    if summary.get("last_attempt"):
        last_attempt = summary["last_attempt"]
        lines.extend(
            [
                "",
                "## Last Attempt",
                "",
                f"- Attempt: {last_attempt['attempt']}",
                f"- Species ID: {last_attempt['species']}",
                f"- Level: {last_attempt['level']}",
                f"- Shiny: {last_attempt['is_shiny']}",
                f"- Shiny value: {last_attempt['shiny_value']}",
                f"- Jitter frames: {last_attempt['jitter_frames']}",
                f"- PID: {last_attempt['pid']}",
            ]
        )
    if summary.get("last_failed_attempt"):
        last_failed_attempt = summary["last_failed_attempt"]
        lines.extend(
            [
                "",
                "## Last Failed Attempt",
                "",
                f"- Attempt: {last_failed_attempt['attempt']}",
                f"- Error: {last_failed_attempt['error_message']}",
                f"- Jitter frames: {last_failed_attempt['jitter_frames']}",
                f"- Consecutive failures: {last_failed_attempt.get('consecutive_failures', 0)}",
            ]
        )
        if last_failed_attempt.get("artifact_path"):
            lines.append(f"- Artifact path: {last_failed_attempt['artifact_path']}")
        if last_failed_attempt.get("last_successful_artifact_path"):
            lines.append(f"- Last successful artifact path: {last_failed_attempt['last_successful_artifact_path']}")
    if summary.get("last_high_level_failure"):
        last_high_level_failure = summary["last_high_level_failure"]
        lines.extend(
            [
                "",
                "## Last High-Level Failure",
                "",
                f"- Reason: {last_high_level_failure['reason']}",
                f"- Recovery count: {last_high_level_failure['recovery_count']}",
            ]
        )
        if last_high_level_failure.get("artifact_path"):
            lines.append(f"- Artifact path: {last_high_level_failure['artifact_path']}")
        if last_high_level_failure.get("diagnostic_path"):
            lines.append(f"- Diagnostic path: {last_high_level_failure['diagnostic_path']}")
    if summary.get("shiny_attempt"):
        shiny_attempt = summary["shiny_attempt"]
        lines.extend(
            [
                "",
                "## Shiny Attempt",
                "",
                f"- Attempt: {shiny_attempt['attempt']}",
                f"- Species ID: {shiny_attempt['species']}",
                f"- PID: {shiny_attempt['pid']}",
                f"- Personality: {shiny_attempt['personality']}",
                f"- OT ID: {shiny_attempt['ot_id']}",
            ]
        )
    return "\n".join(lines) + "\n"


def render_compare_report(summary_a: dict[str, Any], summary_b: dict[str, Any]) -> str:
    metric_keys = [
        "status",
        "attempts_total",
        "attempts_succeeded_total",
        "failed_attempts_total",
        "attempt_failure_rate",
        "attempt_rate_per_min",
        "runtime_seconds",
        "shiny_found",
        "distinct_pid_count",
        "duplicate_pid_count",
    ]

    run_id_a = str(summary_a.get("run_id", "run_a"))
    run_id_b = str(summary_b.get("run_id", "run_b"))
    lines = [
        "# Run Comparison",
        "",
        f"- Run A: {run_id_a}",
        f"- Run B: {run_id_b}",
        "",
        "| Metric | Run A | Run B | Delta (B-A) |",
        "| --- | ---: | ---: | ---: |",
    ]

    for key in metric_keys:
        value_a = summary_a.get(key)
        value_b = summary_b.get(key)
        delta_text = "-"
        if isinstance(value_a, bool) and isinstance(value_b, bool):
            delta_text = "changed" if value_a != value_b else "same"
        elif isinstance(value_a, str) and isinstance(value_b, str):
            delta_text = "changed" if value_a != value_b else "same"
        elif isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
            delta_text = str(round(float(value_b) - float(value_a), 4))
        lines.append(f"| {key} | {value_a} | {value_b} | {delta_text} |")

    return "\n".join(lines) + "\n"


def write_run_report(run_context: RunContext, summary: dict[str, Any]) -> None:
    write_json(run_context.summary_path, summary)
    write_text(run_context.report_path, render_run_report(summary))
