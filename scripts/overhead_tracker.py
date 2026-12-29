"""overhead_tracker.py — Reboot-safe rolling overhead regression tracking.

Shared between tau_regression.py (remote worker) and runtests.py (controller).
Pure Python standard library; zero external database dependencies.

Flow:
  1. programs/overhead_bench emits lines of the form:
         TAU_OVERHEAD_SAMPLE={"mode":"...","base_ns":...,"inst_ns":...,
                              "overhead_ns":...,"overhead_4t_ns":...,
                              "scaling_4t":...,"max_rss_kb":...}
  2. tau_regression.py collects all samples for a run, checks no-history hard
     invariants (e.g., 4-thread hot-path lock contention), renders a summary
     table in the platform HTML log, and emits a single machine-readable marker:
         <!-- TAU_OVERHEAD_JSON: {...} -->
  3. runtests.py parses that marker from each platform HTML log, compares it
     against the controlling host's persistent JSONL history file
     (<REPO_ROOT>/overhead_history/<platform>.jsonl — immune to remote /tmp
     reboots and shared-NFS write collisions), reports regressions in the log
     and email summary, and appends clean runs to the history file.
"""

from __future__ import annotations

import datetime
import html as _html
import json
import pathlib
import re
import statistics

SAMPLE_LINE_PREFIX = "TAU_OVERHEAD_SAMPLE="
HTML_MARKER_RE = re.compile(r"<!--\s*TAU_OVERHEAD_JSON:\s*(\{.*?\})\s*-->")

# Immediate no-history safety ceilings (catches catastrophic lock/overhead bugs
# on the very first run even before a rolling baseline exists).
SCALING_4T_HARD_LIMIT = 3.5        # flat / papi hot paths (~1.0-1.2x normally)
SCALING_4T_TRACE_HARD_LIMIT = 6.5  # callpath / trace paths (~2.5-3.5x normally)
FLAT_OVERHEAD_NS_HARD_LIMIT = 5000.0

# Rolling-median regression thresholds (compared against last ROLLING_WINDOW
# clean runs on the same platform).
ROLLING_WINDOW = 7
REL_NS_THRESHOLD = 0.35       # +35% over rolling median
ABS_NS_FLOOR = 25.0           # ignore tiny <25 ns fluctuations
REL_RSS_THRESHOLD = 0.50      # +50% over rolling median
ABS_RSS_FLOOR_KB = 32768      # ignore <32 MiB RSS fluctuations


def parse_sample_line(line: str) -> dict | None:
    """Parse a single TAU_OVERHEAD_SAMPLE={...} line into a dict, or None."""
    idx = line.find(SAMPLE_LINE_PREFIX)
    if idx < 0:
        return None
    payload = line[idx + len(SAMPLE_LINE_PREFIX):].strip()
    try:
        obj = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(obj, dict) or "mode" not in obj:
        return None
    return obj


def check_immediate_invariants(samples: dict[str, dict]) -> list[str]:
    """Check hardware-independent invariants that need no historical baseline."""
    warnings: list[str] = []
    for mode, data in sorted(samples.items()):
        scaling = data.get("scaling_4t", -1.0)
        oh_ns = data.get("overhead_ns", 0.0)
        oh_4t = data.get("overhead_4t_ns", -1.0)
        mlow = mode.lower()
        is_contended_mode = any(k in mlow for k in ("callpath", "otf2", "perfetto", "trace"))
        scale_limit = SCALING_4T_TRACE_HARD_LIMIT if is_contended_mode else SCALING_4T_HARD_LIMIT
        if scaling is not None and scaling > scale_limit:
            warnings.append(
                f"overhead [{mode}]: 4-thread scaling {scaling:.2f}x exceeds "
                f"{scale_limit:.1f}x limit "
                f"(1t={oh_ns:.1f} ns/call vs 4t={oh_4t:.1f} ns/call — "
                "possible hot-path lock contention)"
            )
        if "flat" in mlow and oh_ns > FLAT_OVERHEAD_NS_HARD_LIMIT:
            warnings.append(
                f"overhead [{mode}]: flat timer overhead {oh_ns:.1f} ns/call "
                f"exceeds {FLAT_OVERHEAD_NS_HARD_LIMIT:.0f} ns sanity ceiling"
            )
    return warnings


def build_overhead_record(
    platform: str,
    git_hash: str,
    samples: dict[str, dict],
    timestamp: str | None = None,
    host: str = "",
) -> dict:
    """Construct a JSON-serializable overhead summary record for one run."""
    if timestamp is None:
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    if isinstance(git_hash, bytes):
        git_hash = git_hash.decode("utf-8", errors="replace")
    rec = {
        "platform": platform,
        "timestamp": timestamp,
        "git": (git_hash or "unknown")[:12],
        "samples": samples,
    }
    host = (host or "").strip()
    if host:
        rec["host"] = host
    return rec


def format_overhead_html(record: dict) -> str:
    """Render an HTML summary table plus the machine-readable JSON marker."""
    samples = record.get("samples", {})
    host = (record.get("host") or "").strip()
    host_suffix = f" ({_html.escape(host)})" if host else ""
    rows = [
        f"<details open><summary><b>TAU Measurement Overhead Summary{host_suffix}</b></summary>",
        "<pre>",
        f"{'Mode':<26} {'Base (ns)':>10} {'Inst (ns)':>10} {'OH 1T (ns)':>11} "
        f"{'OH 4T (ns)':>11} {'4T Scale':>9} {'RSS (KB)':>10}",
        "-" * 93,
    ]
    for mode, d in sorted(samples.items()):
        base = float(d.get("base_ns", 0.0))
        inst = float(d.get("inst_ns", 0.0))
        oh1 = float(d.get("overhead_ns", 0.0))
        oh4 = float(d.get("overhead_4t_ns", -1.0))
        sc4 = float(d.get("scaling_4t", -1.0))
        rss = int(d.get("max_rss_kb", 0))
        oh4_s = f"{oh4:11.2f}" if oh4 >= 0 else f"{'n/a':>11}"
        sc4_s = f"{sc4:8.2f}x" if sc4 >= 0 else f"{'n/a':>9}"
        rows.append(
            f"{_html.escape(mode):<26} {base:10.2f} {inst:10.2f} {oh1:11.2f} "
            f"{oh4_s} {sc4_s} {rss:10d}"
        )
    rows.append("</pre></details>")
    marker = "<!-- TAU_OVERHEAD_JSON: " + json.dumps(record, sort_keys=True) + " -->"
    rows.append(marker)
    return "\n".join(rows)


def extract_record_from_html(html_text: str) -> dict | None:
    """Extract the last TAU_OVERHEAD_JSON record embedded in a platform HTML log."""
    matches = HTML_MARKER_RE.findall(html_text)
    if not matches:
        return None
    try:
        obj = json.loads(matches[-1])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def load_history(history_path: pathlib.Path) -> list[dict]:
    """Read all historical JSONL records for one platform."""
    if not history_path.is_file():
        return []
    records: list[dict] = []
    try:
        for line in history_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
            except ValueError:
                continue
    except OSError:
        return []
    return records


def append_history(history_path: pathlib.Path, record: dict) -> None:
    """Append one clean overhead record to the platform's JSONL history file."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    with history_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")


def evaluate_against_history(
    record: dict,
    history: list[dict],
    window: int = ROLLING_WINDOW,
    primary_host: str = "",
) -> tuple[list[str], list[str]]:
    """Compare record against the rolling median of the last `window` clean runs.

    When `record` carries a `"host"` field, history is filtered to matching
    hosts so heterogeneous failover nodes (e.g., Zen 2 vs Zen 3 vs Zen 4) each
    maintain an independent rolling baseline inside the same JSONL file.
    Legacy records without `"host"` are treated as belonging to `primary_host`
    (or matched when `primary_host` is unspecified).

    Returns (regression_warnings, summary_lines).
    """
    platform = record.get("platform", "unknown")
    cur_host = (record.get("host") or "").strip()
    primary_host = (primary_host or "").strip()
    is_fallback_host = bool(cur_host and primary_host and cur_host != primary_host)
    label = f"{platform}@{cur_host}" if is_fallback_host else platform
    samples = record.get("samples", {})

    if cur_host:
        filtered = []
        for r in history:
            rh = (r.get("host") or "").strip()
            if rh == cur_host:
                filtered.append(r)
            elif not rh and (not primary_host or cur_host == primary_host):
                filtered.append(r)
        recent = filtered[-window:] if window > 0 else filtered
    else:
        recent = history[-window:] if window > 0 else history

    warnings: list[str] = []
    summary_lines: list[str] = []

    # Always apply immediate no-history checks too.
    for w in check_immediate_invariants(samples):
        warnings.append(f"{label}: {w}")

    if not recent:
        summary_lines.append(f"{label}: establishing initial overhead baseline ({len(samples)} mode(s))")
        return warnings, summary_lines

    for mode, cur in sorted(samples.items()):
        hist_1t = [
            float(r["samples"][mode]["overhead_ns"])
            for r in recent
            if mode in r.get("samples", {}) and "overhead_ns" in r["samples"][mode]
        ]
        hist_4t = [
            float(r["samples"][mode]["overhead_4t_ns"])
            for r in recent
            if mode in r.get("samples", {})
            and float(r["samples"][mode].get("overhead_4t_ns", -1.0)) >= 0.0
        ]
        hist_rss = [
            int(r["samples"][mode]["max_rss_kb"])
            for r in recent
            if mode in r.get("samples", {}) and int(r["samples"][mode].get("max_rss_kb", 0)) > 0
        ]

        cur_1t = float(cur.get("overhead_ns", 0.0))
        cur_4t = float(cur.get("overhead_4t_ns", -1.0))
        cur_rss = int(cur.get("max_rss_kb", 0))

        if hist_1t:
            med_1t = statistics.median(hist_1t)
            delta = cur_1t - med_1t
            pct = (delta / med_1t * 100.0) if med_1t > 0 else 0.0
            summary_lines.append(
                f"{label} [{mode}]: 1T={cur_1t:.1f} ns (med={med_1t:.1f} ns, {pct:+.1f}%)"
            )
            if delta > ABS_NS_FLOOR and med_1t > 0 and (delta / med_1t) > REL_NS_THRESHOLD:
                warnings.append(
                    f"{label} [{mode}]: 1T overhead regression: "
                    f"{cur_1t:.1f} ns vs {len(hist_1t)}-run median {med_1t:.1f} ns ({pct:+.1f}%)"
                )

        if hist_4t and cur_4t >= 0.0:
            med_4t = statistics.median(hist_4t)
            delta4 = cur_4t - med_4t
            pct4 = (delta4 / med_4t * 100.0) if med_4t > 0 else 0.0
            if delta4 > ABS_NS_FLOOR and med_4t > 0 and (delta4 / med_4t) > REL_NS_THRESHOLD:
                warnings.append(
                    f"{label} [{mode}]: 4T overhead regression: "
                    f"{cur_4t:.1f} ns vs {len(hist_4t)}-run median {med_4t:.1f} ns ({pct4:+.1f}%)"
                )

        if hist_rss and cur_rss > 0:
            med_rss = statistics.median(hist_rss)
            delta_rss = cur_rss - med_rss
            pct_rss = (delta_rss / med_rss * 100.0) if med_rss > 0 else 0.0
            if delta_rss > ABS_RSS_FLOOR_KB and med_rss > 0 and (delta_rss / med_rss) > REL_RSS_THRESHOLD:
                warnings.append(
                    f"{label} [{mode}]: peak RSS regression: "
                    f"{cur_rss} KB vs {len(hist_rss)}-run median {med_rss:.0f} KB ({pct_rss:+.1f}%)"
                )

    return warnings, summary_lines
