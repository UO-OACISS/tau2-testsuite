"""
Deterministic measurement correctness validators for tau2-testsuite.

All validators are pure-Python (stdlib only) and return a 4-tuple:
    (ok: bool, summary: str, failures: list[str], warnings: list[str])
so scripts/tau_regression.py can report them via its HTML output/error/warning
protocol and unit tests can exercise them directly without running TAU.
"""

import glob
import gzip
import html
import math
import os
import re
import subprocess
import xml.etree.ElementTree as ET


# ---------------------------------------------------------------------------
# Shared profile parsing helpers
# ---------------------------------------------------------------------------

_USEREVENT_ROW_RE = re.compile(
    r'^"([^"]+)"\s+(\d+)\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$'
)
_FUNC_FULL_ROW_RE = re.compile(
    r'^"([^"]+)"\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+\S+(?:\s+GROUP="([^"]*)")?'
)
_NON_FLAT_PREFIXES = ("[SAMPLE]", "[UNWIND]", "[CONTEXT]", "[SUMMARY]")
_NON_FLAT_GROUPS = frozenset({"TAU_CALLPATH", "TAU_SAMPLE", "TAU_UNWIND"})


def _is_flat_row(name, group=""):
    if " => " in name or name.startswith(_NON_FLAT_PREFIXES):
        return False
    if group:
        gparts = {g.strip() for g in group.split("|") if g.strip()}
        if gparts & _NON_FLAT_GROUPS:
            return False
    return True


def parse_profile_full(profile_path):
    """Parse a single TAU profile.*.*.* file into (timers, userevents).

    timers: list of dicts {name, calls, subrs, excl, incl, group, flat}
    userevents: dict[event_name -> {num, max, min, mean, total}]
    """
    timers = []
    userevents = {}
    in_userevents = False
    with open(profile_path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if re.match(r"^\d+\s+userevents\b", line):
                in_userevents = True
                continue
            if re.match(r"^\d+\s+aggregates\b", line):
                in_userevents = False
                continue
            if in_userevents:
                m = _USEREVENT_ROW_RE.match(line)
                if m:
                    ename = m.group(1)
                    num = int(m.group(2))
                    mx = float(m.group(3))
                    mn = float(m.group(4))
                    mean = float(m.group(5))
                    userevents[ename] = {
                        "num": num,
                        "max": mx,
                        "min": mn,
                        "mean": mean,
                        "total": num * mean,
                    }
            else:
                m = _FUNC_FULL_ROW_RE.match(line)
                if m:
                    fname = m.group(1)
                    try:
                        calls = float(m.group(2))
                        subrs = float(m.group(3))
                        excl = float(m.group(4))
                        incl = float(m.group(5))
                    except ValueError:
                        continue
                    grp = m.group(6) or ""
                    timers.append({
                        "name": fname,
                        "calls": calls,
                        "subrs": subrs,
                        "excl": excl,
                        "incl": incl,
                        "group": grp,
                        "flat": _is_flat_row(fname, grp),
                    })
    return timers, userevents


def parse_merged_xml_profiles(xml_path="tauprofile.xml"):
    """Parse tauprofile.xml into a structured dict for validation.

    Returns dict with keys:
      metrics: dict[mid_str -> metric_name]
      events: dict[eid_str -> (name, group)]
      userevents_def: dict[ueid_str -> name]
      threads: dict[thread_id_str -> {
          'rank': int, 'ctx': int, 'thr': int,
          'timers_by_metric': dict[metric_name -> list[dict]],
          'userevents': dict[ename -> {num, max, min, mean, total}]
      }]
    """
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        raw_xml = fh.read()
    # TAU's tauprofile.xml concatenates multiple top-level <profile_xml> blocks
    # (one for <definitions>, one per rank/thread). Strip XML declarations and
    # wrap in a synthetic root for strict ElementTree XML parsing.
    cleaned = re.sub(r"<\?xml[^?]*\?>", "", raw_xml)
    root = ET.fromstring(f"<tau_merged_root>\n{cleaned}\n</tau_merged_root>")

    metrics = {}
    events = {}
    userevents_def = {}
    threads = {}

    for m_el in root.iter("metric"):
        mid = m_el.attrib.get("id", "").strip()
        n_el = m_el.find("name")
        if mid and n_el is not None and n_el.text:
            metrics[mid] = n_el.text.strip()

    for ev_el in root.iter("event"):
        eid = ev_el.attrib.get("id", "").strip()
        n_el = ev_el.find("name")
        g_el = ev_el.find("group")
        if eid and n_el is not None and n_el.text:
            events[eid] = (
                n_el.text.strip(),
                g_el.text.strip() if (g_el is not None and g_el.text) else "",
            )

    for ue_el in root.iter("userevent"):
        uid = ue_el.attrib.get("id", "").strip()
        n_el = ue_el.find("name")
        if uid and n_el is not None and n_el.text:
            userevents_def[uid] = n_el.text.strip()

    for prof_el in root.iter("profile"):
        tid_str = prof_el.attrib.get("thread", "0.0.0").strip()
        parts = tid_str.split(".")
        try:
            rank = int(parts[0])
            ctx = int(parts[1]) if len(parts) > 1 else 0
            thr = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            rank, ctx, thr = 0, 0, 0

        t_entry = {
            "rank": rank,
            "ctx": ctx,
            "thr": thr,
            "timers_by_metric": {},
            "userevents": {},
        }

        for idata in prof_el.findall("interval_data"):
            m_list = (idata.attrib.get("metrics") or "").split()
            if not idata.text:
                continue
            for line in idata.text.splitlines():
                toks = line.split()
                if len(toks) < 3 + 2 * len(m_list):
                    continue
                eid = toks[0]
                ename, egrp = events.get(eid, (f"event_{eid}", ""))
                try:
                    calls = float(toks[1])
                    subrs = float(toks[2])
                except ValueError:
                    continue
                is_flat = _is_flat_row(ename, egrp)
                for idx, mid in enumerate(m_list):
                    mname = metrics.get(mid, f"metric_{mid}")
                    try:
                        excl = float(toks[3 + 2 * idx])
                        incl = float(toks[4 + 2 * idx])
                    except ValueError:
                        continue
                    t_entry["timers_by_metric"].setdefault(mname, []).append({
                        "name": ename,
                        "calls": calls,
                        "subrs": subrs,
                        "excl": excl,
                        "incl": incl,
                        "group": egrp,
                        "flat": is_flat,
                    })

        for adata in prof_el.findall("atomic_data"):
            if not adata.text:
                continue
            for line in adata.text.splitlines():
                toks = line.split()
                if len(toks) < 6:
                    continue
                uid = toks[0]
                uname = userevents_def.get(uid, f"userevent_{uid}")
                try:
                    num = int(float(toks[1]))
                    mx = float(toks[2])
                    mn = float(toks[3])
                    mean = float(toks[4])
                except ValueError:
                    continue
                t_entry["userevents"][uname] = {
                    "num": num,
                    "max": mx,
                    "min": mn,
                    "mean": mean,
                    "total": num * mean,
                }

        threads[tid_str] = t_entry

    return {
        "metrics": metrics,
        "events": events,
        "userevents_def": userevents_def,
        "threads": threads,
    }


def _find_time_or_default_profiles():
    """Return sorted profile.*.*.* paths from cwd, MULTI__TIME, MULTI__TAUGPU_TIME, or first MULTI_*."""
    candidates = sorted(glob.glob("profile.*.*.*"))
    if candidates:
        return candidates
    for time_dir in ("MULTI__TIME", "MULTI__TAUGPU_TIME"):
        if os.path.isdir(time_dir):
            candidates = sorted(glob.glob(os.path.join(time_dir, "profile.*.*.*")))
            if candidates:
                return candidates
    for md in sorted(glob.glob("MULTI_*")):
        if os.path.isdir(md):
            candidates = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
            if candidates:
                return candidates
    return []


def _merge_ue(ev_list):
    if not ev_list:
        return None
    total_num = sum(e["num"] for e in ev_list)
    if total_num <= 0:
        return None
    total_val = sum(e["total"] for e in ev_list)
    return {
        "num": total_num,
        "max": max(e["max"] for e in ev_list),
        "min": min(e["min"] for e in ev_list),
        "total": total_val,
        "mean": total_val / total_num,
    }


def _rank_ctx_thr(profile_path):
    parts = os.path.basename(profile_path).split(".")
    try:
        return int(parts[1]), int(parts[2]), int(parts[3])
    except (IndexError, ValueError):
        return 0, 0, 0


def _approx_eq(actual, expected, tol=1.0):
    return abs(actual - expected) <= tol


# ---------------------------------------------------------------------------
# 1. Pure-Python Perfetto Trace Semantic Validator
# ---------------------------------------------------------------------------

def _read_varint(buf, pos, end):
    """Decode a protobuf base-128 varint starting at buf[pos:end]."""
    val = 0
    shift = 0
    while pos < end:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint exceeds 64 bits")
    raise ValueError("truncated varint")


def _iter_proto_fields(buf, pos, end):
    """Yield (field_num, wire_type, value_or_slice_bounds) for a protobuf message.

    For wire_type == 2 (length-delimited), value is (start_idx, end_idx) into buf.
    For wire_type == 0 (varint), value is int.
    For wire_type == 1 (64-bit), value is (start_idx, end_idx).
    For wire_type == 5 (32-bit), value is (start_idx, end_idx).
    """
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num == 0:
            raise ValueError("invalid protobuf field number 0")
        if wire_type == 0:
            v, pos = _read_varint(buf, pos, end)
            yield field_num, wire_type, v
        elif wire_type == 1:
            if pos + 8 > end:
                raise ValueError("truncated 64-bit field")
            yield field_num, wire_type, (pos, pos + 8)
            pos += 8
        elif wire_type == 2:
            ln, pos = _read_varint(buf, pos, end)
            if pos + ln > end:
                raise ValueError(f"truncated length-delimited field {field_num} (need {ln})")
            yield field_num, wire_type, (pos, pos + ln)
            pos += ln
        elif wire_type == 5:
            if pos + 4 > end:
                raise ValueError("truncated 32-bit field")
            yield field_num, wire_type, (pos, pos + 4)
            pos += 4
        else:
            raise ValueError(f"unsupported/invalid protobuf wire type {wire_type}")


def validate_perfetto_trace(
    path="tau.perfetto.gz",
    expect_mpi=False,
    expected_funcs=None,
    max_decompressed_bytes=128 * 1024 * 1024,
):
    """Validate Perfetto protobuf trace structure, monotonicity, balance, and symbols.

    Zero external dependencies: decodes gzip + Perfetto Trace/TracePacket wire
    format directly in Python.
    """
    failures = []
    warnings = []
    expected_funcs = list(expected_funcs or [])

    if not os.path.isfile(path):
        return False, "", [f"Perfetto trace file '{path}' not found"], warnings
    if os.path.getsize(path) == 0:
        return False, "", [f"Perfetto trace file '{path}' is empty"], warnings

    try:
        with gzip.open(path, "rb") as gz:
            data = gz.read(max_decompressed_bytes + 1)
    except (OSError, EOFError) as exc:
        return False, "", [f"Perfetto gzip decompression failed on '{path}': {exc}"], warnings

    if not data:
        return False, "", [f"Perfetto trace '{path}' decompressed to 0 bytes"], warnings

    truncated_for_size = False
    if len(data) > max_decompressed_bytes:
        truncated_for_size = True
        warnings.append(
            f"Perfetto trace '{path}' exceeds {max_decompressed_bytes // (1024*1024)} MiB; "
            f"skipping full semantic parse"
        )
        return True, f"Perfetto trace valid gzip (>{max_decompressed_bytes // (1024*1024)} MiB)", failures, warnings

    mv = memoryview(data)
    total_len = len(data)

    packet_count = 0
    track_descriptors = {}  # uuid -> name
    process_tracks = set()
    process_pids = {}       # uuid -> pid (int)
    seq_event_names = {}    # seq_id -> {iid: name}
    seq_default_track = {}  # seq_id -> default track_uuid

    # Per-track event timeline: track_uuid -> list of (ts, ev_type)
    track_last_ts = {}
    track_depth = {}
    track_begins = {}
    track_ends = {}
    ts_regressions = []
    underflows = []
    unresolved_iids = 0
    slice_begins = 0
    slice_ends = 0
    counter_events = 0
    instant_events = 0
    flow_events = 0
    observed_names = set()

    try:
        for fnum, wtype, val in _iter_proto_fields(mv, 0, total_len):
            if fnum != 1 or wtype != 2:
                # Top-level Trace only has repeated TracePacket packet = 1.
                continue
            packet_count += 1
            p_start, p_end = val

            ts = None
            seq_id = 0
            seq_flags = 0
            inc_cleared = False
            track_event_span = None
            interned_span = None
            td_span = None
            defaults_span = None

            for pf, pw, pv in _iter_proto_fields(mv, p_start, p_end):
                if pf == 8 and pw == 0:
                    ts = pv
                elif pf == 10 and pw == 0:
                    seq_id = pv
                elif pf == 13 and pw == 0:
                    seq_flags = pv
                elif pf == 41 and pw == 0:
                    inc_cleared = bool(pv)
                elif pf == 11 and pw == 2:
                    track_event_span = pv
                elif pf == 12 and pw == 2:
                    interned_span = pv
                elif pf == 60 and pw == 2:
                    td_span = pv
                elif pf == 59 and pw == 2:
                    defaults_span = pv

            if inc_cleared or (seq_flags & 1):
                seq_event_names[seq_id] = {}
                seq_default_track.pop(seq_id, None)

            if defaults_span is not None:
                for df, dw, dv in _iter_proto_fields(mv, defaults_span[0], defaults_span[1]):
                    if df == 11 and dw == 2:  # TrackEventDefaults
                        for tef, tew, tev in _iter_proto_fields(mv, dv[0], dv[1]):
                            if tef == 11 and tew == 0:
                                seq_default_track[seq_id] = tev

            if td_span is not None:
                td_uuid = None
                td_name = ""
                is_proc = False
                proc_pid = None
                for tdf, tdw, tdv in _iter_proto_fields(mv, td_span[0], td_span[1]):
                    if tdf == 1 and tdw == 0:
                        td_uuid = tdv
                    elif tdf in (2, 10) and tdw == 2:
                        td_name = bytes(mv[tdv[0]:tdv[1]]).decode("utf-8", errors="replace")
                    elif tdf == 3 and tdw == 2:
                        is_proc = True
                        for prf, prw, prv in _iter_proto_fields(mv, tdv[0], tdv[1]):
                            if prf == 1 and prw == 0:
                                proc_pid = prv
                            elif prf == 6 and prw == 2 and not td_name:
                                td_name = bytes(mv[prv[0]:prv[1]]).decode("utf-8", errors="replace")
                    elif tdf == 4 and tdw == 2:
                        for thf, thw, thv in _iter_proto_fields(mv, tdv[0], tdv[1]):
                            if thf == 5 and thw == 2 and not td_name:
                                td_name = bytes(mv[thv[0]:thv[1]]).decode("utf-8", errors="replace")
                if td_uuid is not None:
                    track_descriptors[td_uuid] = td_name
                    if is_proc:
                        process_tracks.add(td_uuid)
                        if proc_pid is not None:
                            process_pids[td_uuid] = proc_pid

            if interned_span is not None:
                ev_map = seq_event_names.setdefault(seq_id, {})
                for inf, inw, inv in _iter_proto_fields(mv, interned_span[0], interned_span[1]):
                    if inf == 2 and inw == 2:  # InternedData.event_names
                        iid = None
                        ename = ""
                        for enf, enw, env in _iter_proto_fields(mv, inv[0], inv[1]):
                            if enf == 1 and enw == 0:
                                iid = env
                            elif enf == 2 and enw == 2:
                                ename = bytes(mv[env[0]:env[1]]).decode("utf-8", errors="replace")
                        if iid is not None:
                            ev_map[iid] = ename

            if track_event_span is not None:
                ev_type = 0
                name_iid = None
                inline_name = None
                track_uuid = None
                has_flow = False
                for tef, tew, tev in _iter_proto_fields(mv, track_event_span[0], track_event_span[1]):
                    if tef == 9 and tew == 0:
                        ev_type = tev
                    elif tef == 10 and tew == 0:
                        name_iid = tev
                    elif tef == 23 and tew == 2:
                        inline_name = bytes(mv[tev[0]:tev[1]]).decode("utf-8", errors="replace")
                    elif tef == 11 and tew == 0:
                        track_uuid = tev
                    elif tef in (36, 42, 47, 48):
                        has_flow = True

                if has_flow:
                    flow_events += 1

                if track_uuid is None:
                    track_uuid = seq_default_track.get(seq_id, seq_id)

                if ts is not None and ev_type in (1, 2, 3, 4):
                    prev_ts = track_last_ts.get(track_uuid)
                    if prev_ts is not None and ts < prev_ts:
                        if len(ts_regressions) < 5:
                            ts_regressions.append(
                                f"track={track_uuid} ts={ts} < prev={prev_ts}"
                            )
                    track_last_ts[track_uuid] = ts

                if ev_type == 1:  # SLICE_BEGIN
                    slice_begins += 1
                    track_begins[track_uuid] = track_begins.get(track_uuid, 0) + 1
                    track_depth[track_uuid] = track_depth.get(track_uuid, 0) + 1
                    resolved_name = inline_name
                    if resolved_name is None and name_iid is not None:
                        resolved_name = seq_event_names.get(seq_id, {}).get(name_iid)
                        if resolved_name is None:
                            unresolved_iids += 1
                    if resolved_name:
                        observed_names.add(resolved_name)
                elif ev_type == 2:  # SLICE_END
                    slice_ends += 1
                    track_ends[track_uuid] = track_ends.get(track_uuid, 0) + 1
                    d = track_depth.get(track_uuid, 0) - 1
                    track_depth[track_uuid] = d
                    if d < 0 and len(underflows) < 5:
                        underflows.append(f"track={track_uuid} depth={d}")
                elif ev_type == 3:
                    instant_events += 1
                elif ev_type == 4:
                    counter_events += 1
    except ValueError as exc:
        failures.append(f"Perfetto protobuf framing error in '{path}': {exc}")
        return False, "", failures, warnings

    if packet_count == 0:
        failures.append("Perfetto trace contains 0 TracePackets")
    if not track_descriptors:
        failures.append("Perfetto trace contains 0 TrackDescriptors")
    if slice_begins == 0 or slice_ends == 0:
        failures.append(
            f"Perfetto trace has empty slice events (SLICE_BEGIN={slice_begins}, SLICE_END={slice_ends})"
        )
    if unresolved_iids > 0:
        failures.append(
            f"Perfetto trace has {unresolved_iids} SLICE_BEGIN event(s) with unresolved InternedData name_iid"
        )
    if ts_regressions:
        failures.append(
            f"Perfetto non-monotonic per-track timestamps: {'; '.join(ts_regressions)}"
        )
    if underflows:
        failures.append(
            f"Perfetto SLICE_END stack underflow(s): {'; '.join(underflows)}"
        )

    unbalanced = []
    for tuuid in sorted(set(track_begins.keys()) | set(track_ends.keys())):
        b = track_begins.get(tuuid, 0)
        e = track_ends.get(tuuid, 0)
        if b != e:
            tlabel = track_descriptors.get(tuuid, str(tuuid))
            unbalanced.append(f"{tlabel}(begin={b},end={e})")
    if unbalanced:
        failures.append(
            f"Perfetto unbalanced SLICE_BEGIN/SLICE_END on {len(unbalanced)} track(s): "
            f"{', '.join(unbalanced[:5])}"
        )

    for func_sub in expected_funcs:
        if not any(func_sub in n for n in observed_names):
            failures.append(
                f"Perfetto trace missing expected function/event '{func_sub}'"
            )

    if process_pids:
        kthreadd_tracks = [
            f"{track_descriptors.get(u, str(u))}(pid={p})"
            for u, p in sorted(process_pids.items())
            if p == 2
        ]
        if kthreadd_tracks:
            failures.append(
                f"Perfetto ProcessDescriptor uses pid=2 (kthreadd hijack): "
                f"{', '.join(kthreadd_tracks[:5])}"
            )
        if expect_mpi and len(process_pids) >= 2:
            pid_vals = list(process_pids.values())
            if len(set(pid_vals)) != len(pid_vals):
                failures.append(
                    f"Perfetto MPI trace has duplicate ProcessDescriptor PIDs: {sorted(pid_vals)}"
                )
            bad_pids = [p for p in pid_vals if p <= 2]
            if bad_pids:
                failures.append(
                    f"Perfetto MPI trace has reserved/invalid ProcessDescriptor PID(s) <= 2: {bad_pids}"
                )

    if expect_mpi:
        has_mpi_slice = any("MPI_" in n for n in observed_names)
        if not has_mpi_slice:
            failures.append("Perfetto MPI trace contains no MPI_* slice events")
        if len(process_tracks) < 2 and len(track_begins) < 2:
            failures.append(
                f"Perfetto MPI trace expected >=2 rank/process tracks, found "
                f"process_tracks={len(process_tracks)} active_tracks={len(track_begins)}"
            )

    summary = (
        f"Perfetto trace semantic OK: {packet_count} packets, "
        f"{len(track_descriptors)} tracks ({len(process_tracks)} proc), "
        f"{slice_begins} balanced slices, {counter_events} counters"
        + (f", {flow_events} flows" if flow_events else "")
        + f", {len(observed_names)} unique regions"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 2. OTF2 Trace Semantic Validator
# ---------------------------------------------------------------------------

_OTF2_EVENT_LINE_RE = re.compile(r"^([A-Z0-9_]+)\s+(\d+)\s+(\d+)\s*(.*)$")
_OTF2_REGION_RE = re.compile(r'Region:\s*"([^"]+)"')


def validate_otf2_trace(
    otf2_print_bin,
    trace_path="traces.otf2",
    expect_mpi=False,
    expected_funcs=None,
    timeout=120,
    shell_prefix="",
):
    """Stream and validate otf2-print output for monotonicity, balance, and events."""
    failures = []
    warnings = []
    expected_funcs = list(expected_funcs or [])

    if not otf2_print_bin:
        warnings.append("otf2-print not found; skipping OTF2 semantic validation")
        return True, "OTF2 files present (otf2-print unavailable)", failures, warnings

    cmd = f'{shell_prefix}"{otf2_print_bin}" "{trace_path}"'
    try:
        proc = subprocess.Popen(
            ["bash", "-c", cmd],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
    except OSError as exc:
        return False, "", [f"Failed to launch otf2-print ({otf2_print_bin}): {exc}"], warnings

    loc_last_ts = {}
    loc_depth = {}
    loc_enters = {}
    loc_leaves = {}
    ts_regressions = []
    underflows = []
    observed_regions = set()
    mpi_event_count = 0
    total_events = 0
    enter_count = 0
    leave_count = 0
    in_events = False
    timed_out = False

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not in_events:
                if line.startswith("----"):
                    in_events = True
                continue
            m = _OTF2_EVENT_LINE_RE.match(line)
            if not m:
                continue
            ev_type = m.group(1)
            loc = int(m.group(2))
            ts = int(m.group(3))
            attrs = m.group(4)
            total_events += 1

            prev_ts = loc_last_ts.get(loc)
            if prev_ts is not None and ts < prev_ts:
                if len(ts_regressions) < 5:
                    ts_regressions.append(f"loc={loc} ts={ts} < prev={prev_ts}")
            loc_last_ts[loc] = ts

            if ev_type == "ENTER":
                enter_count += 1
                loc_enters[loc] = loc_enters.get(loc, 0) + 1
                loc_depth[loc] = loc_depth.get(loc, 0) + 1
                rm = _OTF2_REGION_RE.search(attrs)
                if rm:
                    rname = rm.group(1)
                    observed_regions.add(rname)
                    if "MPI_" in rname:
                        mpi_event_count += 1
            elif ev_type == "LEAVE":
                leave_count += 1
                loc_leaves[loc] = loc_leaves.get(loc, 0) + 1
                d = loc_depth.get(loc, 0) - 1
                loc_depth[loc] = d
                if d < 0 and len(underflows) < 5:
                    underflows.append(f"loc={loc} depth={d}")
            elif ev_type.startswith("MPI_"):
                mpi_event_count += 1

        stderr_txt = proc.stderr.read() if proc.stderr else ""
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            timed_out = True
            rc = 124
    except Exception as exc:
        try:
            proc.kill()
            proc.wait()
        except Exception:
            pass
        return False, "", [f"Error parsing otf2-print output: {exc}"], warnings

    if timed_out:
        failures.append(f"otf2-print timed out after {timeout}s on {trace_path}")
        return False, "", failures, warnings
    if rc != 0:
        err_snippet = (stderr_txt or "").strip()[:300]
        failures.append(f"otf2-print exited with rc={rc}: {err_snippet}")
        return False, "", failures, warnings

    if total_events == 0 or enter_count == 0 or leave_count == 0:
        failures.append(
            f"OTF2 trace contains no ENTER/LEAVE events (total={total_events}, ENTER={enter_count}, LEAVE={leave_count})"
        )
    if ts_regressions:
        failures.append(f"OTF2 non-monotonic timestamps: {'; '.join(ts_regressions)}")
    if underflows:
        failures.append(f"OTF2 LEAVE stack underflow(s): {'; '.join(underflows)}")

    unbalanced = []
    for loc in sorted(set(loc_enters.keys()) | set(loc_leaves.keys())):
        en = loc_enters.get(loc, 0)
        lv = loc_leaves.get(loc, 0)
        if en != lv:
            unbalanced.append(f"loc={loc}(ENTER={en},LEAVE={lv})")
    if unbalanced:
        failures.append(
            f"OTF2 unbalanced ENTER/LEAVE on {len(unbalanced)} location(s): "
            f"{', '.join(unbalanced[:5])}"
        )

    for func_sub in expected_funcs:
        if not any(func_sub in r for r in observed_regions):
            failures.append(f"OTF2 trace missing expected region '{func_sub}'")

    if expect_mpi:
        if mpi_event_count == 0:
            failures.append("OTF2 MPI trace contains 0 MPI events/regions")
        if len(loc_enters) < 2:
            failures.append(
                f"OTF2 MPI trace expected >=2 active locations, found {len(loc_enters)}"
            )

    summary = (
        f"OTF2 trace semantic OK: {total_events} events across {len(loc_last_ts)} location(s), "
        f"{enter_count} balanced ENTER/LEAVE pairs, {len(observed_regions)} unique regions"
        + (f", {mpi_event_count} MPI events" if expect_mpi else "")
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 3. Deterministic PAPI Counter Accuracy Validator (programs/papi_check/)
# ---------------------------------------------------------------------------

def _find_flat_timer(timers, substr):
    for t in timers:
        if t["flat"] and substr in t["name"]:
            return t
    return None


def validate_papi_accuracy(
    mode,
    papi_metrics,
    metric_profile_map,
    multiplexed=False,
):
    """Validate scaling laws, differential contrasts, Incl/Excl conservation,
    and per-thread isolation for programs/papi_check/.

    metric_profile_map: dict[metric_name -> list[(label, rank, thr, timers_list)]]
    """
    failures = []
    warnings = []
    checked = []

    if not papi_metrics:
        return True, "PAPI accuracy check skipped (no active PAPI metrics)", failures, warnings

    r4_lo, r4_hi = (3.2, 4.8) if multiplexed else (3.8, 4.2)
    r3_lo, r3_hi = (2.25, 3.75) if multiplexed else (2.7, 3.3)
    cons_rel = 0.05 if multiplexed else 0.01
    cons_floor = 10000.0 if multiplexed else 1000.0

    for metric in papi_metrics:
        m_up = metric.upper()
        entries = metric_profile_map.get(metric, [])
        if not entries:
            failures.append(f"no profile entries loaded for metric '{metric}'")
            continue

        if mode in ("serial", "fp"):
            # Pick thread 0 (or first profile)
            label, _r, _t, timers = entries[0]

            if m_up in ("PAPI_TOT_INS", "PAPI_BR_INS"):
                t1 = _find_flat_timer(timers, "papi_work_1x")
                t4 = _find_flat_timer(timers, "papi_work_4x")
                if not t1 or not t4:
                    failures.append(f"[{metric}] missing papi_work_1x or papi_work_4x in {label}")
                else:
                    min_4x = 3.2 * 2_000_000.0 if multiplexed else 4.0 * 2_000_000.0
                    if t4["excl"] < min_4x:
                        failures.append(
                            f"[{metric}] Excl(papi_work_4x)={t4['excl']:.6g} < floor {min_4x:.6g}"
                        )
                    if t1["excl"] <= 0.0:
                        failures.append(f"[{metric}] Excl(papi_work_1x) <= 0 ({t1['excl']})")
                    else:
                        ratio = t4["excl"] / t1["excl"]
                        if not (r4_lo <= ratio <= r4_hi):
                            failures.append(
                                f"[{metric}] 4x scaling ratio Excl(4x)/Excl(1x)={ratio:.4f} "
                                f"outside [{r4_lo}, {r4_hi}] "
                                f"(1x={t1['excl']:.6g}, 4x={t4['excl']:.6g})"
                            )
                        else:
                            checked.append(f"{metric} 4x={ratio:.3f}")

                # Nested Incl/Excl conservation + 3x inner/outer ratio
                to = _find_flat_timer(timers, "papi_outer")
                ti = _find_flat_timer(timers, "papi_inner")
                if not to or not ti:
                    failures.append(f"[{metric}] missing papi_outer or papi_inner in {label}")
                else:
                    expected_incl = to["excl"] + ti["incl"]
                    tol = max(cons_floor, cons_rel * abs(to["incl"]))
                    if abs(to["incl"] - expected_incl) > tol:
                        failures.append(
                            f"[{metric}] nested conservation failed: "
                            f"Incl(outer)={to['incl']:.6g} vs Excl(outer)+Incl(inner)="
                            f"{expected_incl:.6g} (tol={tol:.4g})"
                        )
                    if to["excl"] <= 0.0:
                        failures.append(f"[{metric}] Excl(papi_outer) <= 0 ({to['excl']})")
                    else:
                        r3 = ti["incl"] / to["excl"]
                        if not (r3_lo <= r3 <= r3_hi):
                            failures.append(
                                f"[{metric}] nested ratio Incl(inner)/Excl(outer)={r3:.4f} "
                                f"outside [{r3_lo}, {r3_hi}]"
                            )
                        else:
                            checked.append(f"{metric} nested3x={r3:.3f}")

            elif m_up == "PAPI_TOT_CYC" and not multiplexed:
                to = _find_flat_timer(timers, "papi_outer")
                ti = _find_flat_timer(timers, "papi_inner")
                if to and ti and to["incl"] > 0:
                    expected_incl = to["excl"] + ti["incl"]
                    tol = max(cons_floor, cons_rel * abs(to["incl"]))
                    if abs(to["incl"] - expected_incl) > tol:
                        failures.append(
                            f"[{metric}] nested conservation failed: "
                            f"Incl(outer)={to['incl']:.6g} vs Excl(outer)+Incl(inner)="
                            f"{expected_incl:.6g}"
                        )
                    else:
                        checked.append(f"{metric} cons=OK")

            elif m_up in ("PAPI_L1_DCM", "PAPI_L2_DCM") and not multiplexed:
                thot = _find_flat_timer(timers, "papi_cache_hot")
                tcold = _find_flat_timer(timers, "papi_cache_cold")
                if not thot or not tcold:
                    failures.append(f"[{metric}] missing papi_cache_hot or papi_cache_cold in {label}")
                else:
                    min_hops = 0.20 * 524288.0  # >=20% of 524,288 32MiB random hops
                    hot_floor = max(thot["excl"], 1.0)
                    ratio = tcold["excl"] / hot_floor
                    if tcold["excl"] < min_hops:
                        failures.append(
                            f"[{metric}] Excl(papi_cache_cold)={tcold['excl']:.6g} < {min_hops:.0f} "
                            f"(32 MiB random chase should cause substantial cache misses)"
                        )
                    if ratio < 10.0:
                        failures.append(
                            f"[{metric}] cache contrast Excl(cold)/Excl(hot)={ratio:.2f} < 10.0 "
                            f"(cold={tcold['excl']:.6g}, hot={thot['excl']:.6g})"
                        )
                    else:
                        checked.append(f"{metric} cold/hot={ratio:.1f}x")

            elif m_up == "PAPI_BR_MSP" and not multiplexed:
                tpred = _find_flat_timer(timers, "papi_branch_predictable")
                tunp = _find_flat_timer(timers, "papi_branch_unpredictable")
                if not tpred or not tunp:
                    failures.append(
                        f"[{metric}] missing papi_branch_predictable or papi_branch_unpredictable in {label}"
                    )
                else:
                    min_msp = 0.25 * 1_000_000.0
                    pred_floor = max(tpred["excl"], 1.0)
                    ratio = tunp["excl"] / pred_floor
                    if tunp["excl"] < min_msp:
                        failures.append(
                            f"[{metric}] Excl(papi_branch_unpredictable)={tunp['excl']:.6g} < {min_msp:.0f}"
                        )
                    if ratio < 10.0:
                        failures.append(
                            f"[{metric}] branch contrast Excl(unpred)/Excl(pred)={ratio:.2f} < 10.0 "
                            f"(unpred={tunp['excl']:.6g}, pred={tpred['excl']:.6g})"
                        )
                    else:
                        checked.append(f"{metric} unpred/pred={ratio:.1f}x")

            elif m_up in ("PAPI_DP_OPS", "PAPI_FP_OPS"):
                tf1 = _find_flat_timer(timers, "papi_fp_1x")
                tf4 = _find_flat_timer(timers, "papi_fp_4x")
                if not tf1 or not tf4:
                    failures.append(f"[{metric}] missing papi_fp_1x or papi_fp_4x in {label}")
                else:
                    if tf4["excl"] < 3_000_000.0:
                        failures.append(
                            f"[{metric}] Excl(papi_fp_4x)={tf4['excl']:.6g} < 3e6"
                        )
                    if tf1["excl"] <= 0.0:
                        failures.append(f"[{metric}] Excl(papi_fp_1x) <= 0 ({tf1['excl']})")
                    else:
                        ratio = tf4["excl"] / tf1["excl"]
                        if not (r4_lo <= ratio <= r4_hi):
                            failures.append(
                                f"[{metric}] FP 4x scaling ratio={ratio:.4f} outside [{r4_lo}, {r4_hi}]"
                            )
                        else:
                            checked.append(f"{metric} fp4x={ratio:.3f}")

        elif mode == "pthread":
            if m_up not in ("PAPI_TOT_INS", "PAPI_BR_INS"):
                continue
            worker_entries = []
            for label, _r, _t, timers in entries:
                t1 = _find_flat_timer(timers, "papi_work_1x")
                t4 = _find_flat_timer(timers, "papi_work_4x")
                ta = _find_flat_timer(timers, "papi_thread_asym")
                if t1 and t4 and ta:
                    worker_entries.append((label, t1, t4, ta))

            if len(worker_entries) != 4:
                failures.append(
                    f"[{metric}] expected 4 pthread worker profiles with papi_work_1x/4x/asym, "
                    f"found {len(worker_entries)} across {len(entries)} total profiles"
                )
                continue

            asym_vals = []
            for label, t1, t4, ta in worker_entries:
                if t1["excl"] <= 0.0:
                    failures.append(f"[{metric}] {label}: Excl(papi_work_1x) <= 0")
                    continue
                ratio = t4["excl"] / t1["excl"]
                if not (r4_lo <= ratio <= r4_hi):
                    failures.append(
                        f"[{metric}] {label}: per-thread 4x ratio={ratio:.4f} "
                        f"outside [{r4_lo}, {r4_hi}]"
                    )
                asym_vals.append(ta["excl"])

            if len(asym_vals) == 4:
                asym_vals.sort()
                low_mean = 0.5 * (asym_vals[0] + asym_vals[1])
                high_mean = 0.5 * (asym_vals[2] + asym_vals[3])
                if asym_vals[0] <= 0.0 or low_mean <= 0.0:
                    failures.append(f"[{metric}] pthread asym light thread count <= 0: {asym_vals}")
                else:
                    cross_ratio = high_mean / low_mean
                    if not (r4_lo <= cross_ratio <= r4_hi):
                        failures.append(
                            f"[{metric}] pthread cross-thread 4x/1x ratio={cross_ratio:.4f} "
                            f"outside [{r4_lo}, {r4_hi}] (sorted={asym_vals})"
                        )
                    elif (asym_vals[1] / asym_vals[0]) > 1.15 or (asym_vals[3] / asym_vals[2]) > 1.15:
                        failures.append(
                            f"[{metric}] pthread sibling pair imbalance (sorted={asym_vals})"
                        )
                    else:
                        checked.append(f"{metric} 4T-iso={cross_ratio:.3f}")

    if not checked and not failures:
        warnings.append(
            f"PAPI accuracy check ({mode}): none of the expected accuracy metrics were active "
            f"(active={papi_metrics})"
        )

    summary = (
        f"PAPI accuracy check OK ({mode}"
        + (", multiplexed" if multiplexed else "")
        + f"): {', '.join(checked)}"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 4. Deterministic GPU Activity, PC Sampling, and Multi-Rank Validators
# ---------------------------------------------------------------------------

def _is_gpu_kernel_row(backend, timer, thr):
    name = timer["name"]
    grp = timer["group"]
    if not timer["flat"]:
        return False
    if backend == "rocm":
        return name.startswith("[ROCm kernel]")
    if backend == "cuda":
        if name.startswith(("cudaLaunch", "cuLaunch", "cudaMemcpy", "cudaStream", "cudaMalloc")):
            return False
        return thr > 0 or ("TAU_GPU_KERNEL" in grp)
    if backend == "l0":
        if name.startswith("zeCommandList") or name.startswith("zeModule"):
            return False
        return thr > 0 or ("TAU_GPU" in grp)
    return thr > 0


def validate_gpu_accuracy(
    backend,
    extra_args="",
    resolved_env=None,
    use_xml=False,
):
    """Validate deterministic kernel counts, durations, memcpy bytes, annotations,
    and optional Unified Memory for programs/gpu_check/{cuda,hip,l0}."""
    failures = []
    warnings = []
    resolved_env = resolved_env or {}

    if use_xml:
        return True, "GPU accuracy check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["GPU accuracy check failed: no profile files found"], warnings

    expect_um = (
        backend == "cuda"
        and "--um" in (extra_args or "").split()
        and str(resolved_env.get("TAU_TRACK_UNIFIED_MEMORY", "0")) == "1"
    )

    per_thread = []  # (path, rank, thr, timers, ues)
    all_ues = {}
    all_timers = []
    host_app_incl = 0.0

    for pf in candidates:
        rank, _ctx, thr = _rank_ctx_thr(pf)
        try:
            timers, ues = parse_profile_full(pf)
        except OSError as exc:
            return False, "", [f"unreadable profile {pf}: {exc}"], warnings
        per_thread.append((pf, rank, thr, timers, ues))
        for t in timers:
            all_timers.append((thr, t))
            if thr == 0 and t["name"] == ".TAU application":
                host_app_incl = max(host_app_incl, t["incl"])
        for ename, stats in ues.items():
            all_ues.setdefault(ename, []).append(stats)

    # 1. Virtual GPU thread profile existence
    gpu_threads = [thr for _pf, _r, thr, _t, _u in per_thread if thr > 0]
    if not gpu_threads:
        failures.append(
            f"no GPU virtual thread profile (profile.0.0.1+) created alongside host profile.0.0.0"
        )

    # 2. Exact kernel launch counts & relative durations
    short_calls = 0.0
    short_excl = 0.0
    long_calls = 0.0
    long_excl = 0.0
    for thr, t in all_timers:
        if not _is_gpu_kernel_row(backend, t, thr):
            continue
        if "gpu_kernel_short" in t["name"]:
            short_calls += t["calls"]
            short_excl += t["excl"]
        elif "gpu_kernel_long" in t["name"]:
            long_calls += t["calls"]
            long_excl += t["excl"]

    if int(round(short_calls)) != 5:
        failures.append(
            f"gpu_kernel_short GPU call count={short_calls:.0f} (expected exactly 5)"
        )
    if int(round(long_calls)) != 3:
        failures.append(
            f"gpu_kernel_long GPU call count={long_calls:.0f} (expected exactly 3)"
        )
    if short_excl <= 0.0:
        failures.append(f"gpu_kernel_short GPU Excl time <= 0 ({short_excl})")
    if long_excl <= 0.0:
        failures.append(f"gpu_kernel_long GPU Excl time <= 0 ({long_excl})")
    if short_excl > 0.0 and long_excl > 0.0:
        mean_short = short_excl / max(short_calls, 1.0)
        mean_long = long_excl / max(long_calls, 1.0)
        if not (mean_short < mean_long and short_excl < long_excl):
            failures.append(
                f"GPU kernel duration ordering violated: short(total={short_excl:.4g}, "
                f"mean={mean_short:.4g}) >= long(total={long_excl:.4g}, mean={mean_long:.4g})"
            )
    if host_app_incl > 0.0 and long_excl > 10.0 * host_app_incl:
        failures.append(
            f"GPU kernel Excl ({long_excl:.4g}) exceeds 10x host '.TAU application' "
            f"Incl ({host_app_incl:.4g}) — possible ns/us unit mismatch!"
        )

    # 3. Exact Memcpy byte totals & directions
    ONE_MIB = 1048576.0
    TWO_MIB = 2097152.0
    THREE_MIB = 3145728.0
    FOUR_MIB = 4194304.0

    def _sum_matching_ue(pred):
        ev_list = []
        for ename, slist in all_ues.items():
            if pred(ename):
                ev_list.extend(slist)
        return _merge_ue(ev_list)

    if backend == "cuda":
        # TauGpu.cpp records H2D/D2H on BOTH the virtual GPU stream threads
        # (thr > 0, alongside D2D) and the initiating host thread (thr == 0,
        # for callsite attribution). Aggregate per-side so we never double-count
        # while still verifying both sides strictly.
        gpu_ues = {}
        host_ues = {}
        for _pf, _r, thr, _t, ues in per_thread:
            target = gpu_ues if thr > 0 else host_ues
            for ename, stats in ues.items():
                target.setdefault(ename, []).append(stats)

        h2d = _merge_ue(gpu_ues.get("Bytes copied from Host to Device", []))
        d2d = _merge_ue(gpu_ues.get("Bytes copied from Device to Device", []))
        d2h = _merge_ue(gpu_ues.get("Bytes copied from Device to Host", []))
        if h2d is None:
            failures.append("missing CUDA GPU-thread 'Bytes copied from Host to Device' user event")
        elif (
            h2d["num"] != 2
            or not _approx_eq(h2d["min"], ONE_MIB)
            or not _approx_eq(h2d["max"], THREE_MIB)
            or not _approx_eq(h2d["total"], FOUR_MIB)
        ):
            failures.append(
                f"CUDA GPU-thread H2D mismatch: got n={h2d['num']} min={h2d['min']:.0f} "
                f"max={h2d['max']:.0f} total={h2d['total']:.0f} "
                f"(expected n=2 min=1048576 max=3145728 total=4194304)"
            )
        if d2d is None:
            failures.append("missing CUDA GPU-thread 'Bytes copied from Device to Device' user event")
        elif d2d["num"] != 1 or not _approx_eq(d2d["total"], TWO_MIB):
            failures.append(
                f"CUDA GPU-thread D2D mismatch: got n={d2d['num']} total={d2d['total']:.0f} "
                f"(expected n=1 total=2097152)"
            )
        if d2h is None:
            failures.append("missing CUDA GPU-thread 'Bytes copied from Device to Host' user event")
        elif d2h["num"] != 1 or not _approx_eq(d2h["total"], FOUR_MIB):
            failures.append(
                f"CUDA GPU-thread D2H mismatch: got n={d2h['num']} total={d2h['total']:.0f} "
                f"(expected n=1 total=4194304)"
            )

        # Also validate host-thread attribution when present.
        host_h2d = _merge_ue(host_ues.get("Bytes copied from Host to Device", []))
        if host_h2d is not None and (
            host_h2d["num"] != 2
            or not _approx_eq(host_h2d["min"], ONE_MIB)
            or not _approx_eq(host_h2d["max"], THREE_MIB)
            or not _approx_eq(host_h2d["total"], FOUR_MIB)
        ):
            failures.append(
                f"CUDA host-thread H2D mismatch: got n={host_h2d['num']} min={host_h2d['min']:.0f} "
                f"max={host_h2d['max']:.0f} total={host_h2d['total']:.0f} "
                f"(expected n=2 min=1048576 max=3145728 total=4194304)"
            )
        host_d2h = _merge_ue(host_ues.get("Bytes copied from Device to Host", []))
        if host_d2h is not None and (
            host_d2h["num"] != 1 or not _approx_eq(host_d2h["total"], FOUR_MIB)
        ):
            failures.append(
                f"CUDA host-thread D2H mismatch: got n={host_d2h['num']} total={host_d2h['total']:.0f} "
                f"(expected n=1 total=4194304)"
            )

    elif backend == "rocm":
        # TauRocProfilerSDK.cpp records context event "Memory copy <kind>" (base event
        # without " : " suffix holds the aggregate, or match exact base name).
        def _rocm_base_ue(substr):
            return _sum_matching_ue(
                lambda n: n.startswith("Memory copy ")
                and " : " not in n
                and substr.lower() in n.lower()
            )
        h2d = _rocm_base_ue("HostToDevice")
        d2d = _rocm_base_ue("DeviceToDevice")
        d2h = _rocm_base_ue("DeviceToHost")
        if h2d is None or h2d["num"] != 2 or not _approx_eq(h2d["total"], FOUR_MIB):
            failures.append(
                f"ROCm H2D memcpy mismatch: got {h2d} (expected n=2 total=4194304)"
            )
        if d2d is None or d2d["num"] != 1 or not _approx_eq(d2d["total"], TWO_MIB):
            failures.append(
                f"ROCm D2D memcpy mismatch: got {d2d} (expected n=1 total=2097152)"
            )
        if d2h is None or d2h["num"] != 1 or not _approx_eq(d2h["total"], FOUR_MIB):
            failures.append(
                f"ROCm D2H memcpy mismatch: got {d2h} (expected n=1 total=4194304)"
            )

    elif backend == "l0":
        # TauLevelZero_new.cpp records "Memory Copy Size [<op>]"
        l0_mc = _sum_matching_ue(
            lambda n: n.startswith("Memory Copy Size [") and " : " not in n
        )
        expected_total = FOUR_MIB + TWO_MIB + FOUR_MIB  # 10 MiB
        if l0_mc is None:
            failures.append("missing Level Zero 'Memory Copy Size [...]' user events")
        elif l0_mc["num"] < 4 or l0_mc["total"] < expected_total - 1.0:
            failures.append(
                f"Level Zero memcpy total too low: got n={l0_mc['num']} "
                f"total={l0_mc['total']:.0f} (expected n>=4 total>={expected_total:.0f})"
            )

    # 4. Annotation ranges (NVTX / ROCTX)
    if backend in ("cuda", "rocm"):
        ann_calls = sum(
            t["calls"]
            for _thr, t in all_timers
            if t["flat"] and "GPU_CHECK_PHASE" in t["name"]
        )
        if int(round(ann_calls)) != 2:
            tag = "NVTX" if backend == "cuda" else "ROCTX"
            failures.append(
                f"{tag} annotation range 'GPU_CHECK_PHASE' calls={ann_calls:.0f} (expected 2)"
            )

    # 5. Optional Unified Memory check (CUDA --um)
    if expect_um:
        um_h2d = _merge_ue(all_ues.get("Unified Memory Bytes copied from Host to Device", []))
        um_d2h = _merge_ue(all_ues.get("Unified Memory Bytes copied from Device to Host", []))
        um_pf = _merge_ue(all_ues.get("Unified Memory CPU Page Faults", []))
        um_total = (um_h2d["total"] if um_h2d else 0.0) + (um_d2h["total"] if um_d2h else 0.0)
        um_pf_n = um_pf["num"] if um_pf else 0
        if um_total <= 0.0 and um_pf_n <= 0:
            failures.append(
                "CUDA Unified Memory check failed: 0 bytes recorded for "
                "'Unified Memory Bytes copied from Host to Device'/'Device to Host' "
                "and 0 'Unified Memory CPU Page Faults'"
            )

    summary = (
        f"GPU accuracy check OK ({backend}): {len(gpu_threads)} virtual GPU thread(s), "
        f"short=5x ({short_excl:.4g}us) < long=3x ({long_excl:.4g}us), "
        f"memcpy totals verified"
        + (" + UM verified" if expect_um else "")
    )
    return len(failures) == 0, summary, failures, warnings


def validate_gpu_pc_samples(backend, use_xml=False):
    """Verify PC sampling (-cupti_pc or -rocm_pc) produced non-zero sample records."""
    failures = []
    warnings = []

    sample_count = 0
    if use_xml and os.path.isfile("tauprofile.xml"):
        try:
            with open("tauprofile.xml", "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as exc:
            return False, "", [f"GPU PC sample check failed: unreadable tauprofile.xml: {exc}"], warnings
        marker = "[cupti sample]" if backend == "cuda" else "[rocm sample]"
        sample_count = content.count(marker)
        if backend == "rocm" and sample_count == 0:
            sample_count = content.count("Active waves")
    else:
        candidates = _find_time_or_default_profiles()
        if not candidates:
            return False, "", ["GPU PC sample check failed: no profile files found"], warnings
        for pf in candidates:
            try:
                timers, ues = parse_profile_full(pf)
            except OSError:
                continue
            if backend == "cuda":
                for ename, st in ues.items():
                    if "[cupti sample]" in ename and st["num"] > 0 and st["total"] > 0:
                        sample_count += st["num"]
            elif backend == "rocm":
                for t in timers:
                    if "[rocm sample]" in t["name"] and t["calls"] > 0:
                        sample_count += int(t["calls"])
                if sample_count == 0:
                    aw = ues.get("Active waves")
                    if aw and aw["num"] > 0:
                        sample_count += aw["num"]

    if sample_count <= 0:
        flag = "-cupti_pc" if backend == "cuda" else "-rocm_pc"
        failures.append(
            f"GPU PC sampling check failed ({backend}/{flag}): 0 PC sample records found — "
            f"sampling may have silently failed (check driver/permissions/RmProfilingAdminOnly)"
        )
        return False, "", failures, warnings

    return True, f"GPU PC sampling check OK ({backend}): {sample_count} sample record(s) found", failures, warnings


def validate_gpu_multirank(backend, use_xml=False):
    """Verify every MPI rank recorded GPU virtual threads / kernel activity."""
    failures = []
    warnings = []
    ranks_seen = set()
    ranks_with_gpu = set()

    if use_xml and os.path.isfile("tauprofile.xml"):
        try:
            parsed = parse_merged_xml_profiles("tauprofile.xml")
        except Exception as exc:
            return False, "", [f"GPU multi-rank XML parse failed: {exc}"], warnings
        for _tid, td in parsed["threads"].items():
            r = td["rank"]
            ranks_seen.add(r)
            if td["thr"] > 0:
                ranks_with_gpu.add(r)
            for tlist in td["timers_by_metric"].values():
                for t in tlist:
                    if "TAU_GPU_KERNEL" in t["group"] or "[ROCm kernel]" in t["name"]:
                        ranks_with_gpu.add(r)
    else:
        candidates = _find_time_or_default_profiles()
        if not candidates:
            return False, "", ["GPU multi-rank check failed: no profile files found"], warnings
        for pf in candidates:
            r, _c, thr = _rank_ctx_thr(pf)
            ranks_seen.add(r)
            if thr > 0:
                ranks_with_gpu.add(r)
            else:
                try:
                    timers, _ues = parse_profile_full(pf)
                except OSError:
                    continue
                for t in timers:
                    if "TAU_GPU_KERNEL" in t["group"] or "[ROCm kernel]" in t["name"]:
                        ranks_with_gpu.add(r)
                        break

    if len(ranks_seen) < 2:
        failures.append(
            f"GPU multi-rank check expected >=2 MPI ranks, found {sorted(ranks_seen)}"
        )
    missing = sorted(ranks_seen - ranks_with_gpu)
    if missing:
        failures.append(
            f"GPU activity missing on MPI rank(s) {missing} "
            f"(only present on rank(s) {sorted(ranks_with_gpu)})"
        )
    summary = (
        f"GPU multi-rank check OK ({backend}): GPU profiles present on all "
        f"{len(ranks_seen)} MPI rank(s)"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 5. MPI Message Volume & Communication Matrix Validator (programs/mpi_modern/)
# ---------------------------------------------------------------------------

def validate_mpi_message_accuracy(resolved_env=None, use_xml=False):
    """Verify exact MPI_Send/Recv/Allreduce call counts, message sizes, and comm-matrix
    entries across all ranks for programs/mpi_modern/."""
    failures = []
    warnings = []
    resolved_env = resolved_env or {}

    track_msg = str(resolved_env.get("TAU_TRACK_MESSAGE", "0")) == "1"
    comm_mat = str(resolved_env.get("TAU_COMM_MATRIX", "0")) == "1"

    # Build per-rank (timers, userevents) map
    rank_data = {}  # rank -> (timers_list, userevents_dict)

    if use_xml:
        if not os.path.isfile("tauprofile.xml"):
            return False, "", ["MPI message check failed: tauprofile.xml not found"], warnings
        try:
            parsed = parse_merged_xml_profiles("tauprofile.xml")
        except Exception as exc:
            return False, "", [f"MPI message check failed: XML parse error: {exc}"], warnings
        for _tid, td in parsed["threads"].items():
            if td["thr"] != 0:
                continue
            tlist = td["timers_by_metric"].get("TIME") or td["timers_by_metric"].get("TAUGPU_TIME")
            if tlist is None and td["timers_by_metric"]:
                tlist = next(iter(td["timers_by_metric"].values()))
            rank_data[td["rank"]] = (tlist or [], td["userevents"])
    else:
        candidates = _find_time_or_default_profiles()
        if not candidates:
            return False, "", ["MPI message check failed: no profile files found"], warnings
        for pf in candidates:
            r, _c, thr = _rank_ctx_thr(pf)
            if thr != 0:
                continue
            try:
                timers, ues = parse_profile_full(pf)
            except OSError as exc:
                return False, "", [f"MPI message check failed: unreadable {pf}: {exc}"], warnings
            rank_data[r] = (timers, ues)

    n_ranks = len(rank_data)
    if n_ranks < 2:
        return False, "", [f"MPI message check expected >=2 ranks, found {n_ranks}"], warnings

    for r in sorted(rank_data.keys()):
        timers, ues = rank_data[r]

        def _mpi_calls(exact_fn):
            total = 0.0
            for t in timers:
                if not t["flat"]:
                    continue
                nm = t["name"].strip()
                if nm == exact_fn or nm == f"{exact_fn}()" or nm.startswith(f"{exact_fn}("):
                    total += t["calls"]
            return int(round(total))

        for fn, exp_calls, exact_eq in (
            ("MPI_Send", 2, True),
            ("MPI_Recv", 2, True),
            ("MPI_Allreduce", 2, False),
            ("MPI_Ibcast", 1, True),
            ("MPI_Iallreduce", 1, True),
            ("MPI_Ibarrier", 1, True),
        ):
            got = _mpi_calls(fn)
            if exact_eq and got != exp_calls:
                failures.append(f"rank {r}: {fn}() calls={got} (expected {exp_calls})")
            elif not exact_eq and got < exp_calls:
                failures.append(f"rank {r}: {fn}() calls={got} (expected >={exp_calls})")

        if track_msg:
            sent_all = ues.get("Message size sent to all nodes")
            if sent_all is None:
                failures.append(f"rank {r}: missing 'Message size sent to all nodes'")
            elif (
                sent_all["num"] != 2
                or not _approx_eq(sent_all["min"], 1024.0)
                or not _approx_eq(sent_all["max"], 2048.0)
                or not _approx_eq(sent_all["total"], 3072.0)
            ):
                failures.append(
                    f"rank {r}: 'Message size sent to all nodes' mismatch: {sent_all} "
                    f"(expected n=2 min=1024 max=2048 total=3072)"
                )

            recv_all = ues.get("Message size received from all nodes")
            if recv_all is None:
                failures.append(f"rank {r}: missing 'Message size received from all nodes'")
            elif (
                recv_all["num"] != 2
                or not _approx_eq(recv_all["min"], 1024.0)
                or not _approx_eq(recv_all["max"], 2048.0)
                or not _approx_eq(recv_all["total"], 3072.0)
            ):
                failures.append(
                    f"rank {r}: 'Message size received from all nodes' mismatch: {recv_all} "
                    f"(expected n=2 min=1024 max=2048 total=3072)"
                )

            ar_ev = ues.get("Message size for all-reduce")
            if ar_ev is None or ar_ev["num"] < 2 or ar_ev["total"] < 128.0 - 1.0:
                failures.append(
                    f"rank {r}: 'Message size for all-reduce' too low or missing: {ar_ev} "
                    f"(expected n>=2 total>=128)"
                )

        if comm_mat:
            next_r = (r + 1) % n_ranks
            sent_peer = ues.get(f"Message size sent to node {next_r}")
            if sent_peer is None or sent_peer["num"] != 2 or not _approx_eq(sent_peer["total"], 3072.0):
                failures.append(
                    f"rank {r}: comm-matrix 'Message size sent to node {next_r}' mismatch: "
                    f"{sent_peer} (expected n=2 total=3072)"
                )
            # Also verify non-blocking collective message sizes recorded on all ranks
            ib_ev = ues.get("Message size for ibroadcast")
            if ib_ev is None or ib_ev["num"] < 1 or ib_ev["total"] < 4.0 - 0.5:
                failures.append(
                    f"rank {r}: 'Message size for ibroadcast' missing/too low: {ib_ev}"
                )
            iar_ev = ues.get("Message size for iall-reduce")
            if iar_ev is None or iar_ev["num"] < 1 or iar_ev["total"] < 4.0 - 0.5:
                failures.append(
                    f"rank {r}: 'Message size for iall-reduce' missing/too low: {iar_ev}"
                )

    summary = (
        f"MPI message accuracy OK: {n_ranks} ranks verified "
        f"(MPI_Send/Recv=2x, 3072B/rank ring"
        + (", comm-matrix exact" if comm_mat else "")
        + ")"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 6. Selective Instrumentation & Throttling Validators
# ---------------------------------------------------------------------------

def validate_select_accuracy(
    builder_name,
    resolved_env=None,
    use_xml=False,
    compiler_supports_gnu_exclude=True,
):
    """Validate programs/select_check/ inclusion/exclusion rules."""
    failures = []
    warnings = []
    resolved_env = resolved_env or {}

    if use_xml:
        return True, "Select check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Selective instrumentation check failed: no profile files found"], warnings

    all_flat = []
    for pf in candidates:
        try:
            timers, _ues = parse_profile_full(pf)
        except OSError as exc:
            return False, "", [f"unreadable profile {pf}: {exc}"], warnings
        all_flat.extend(t for t in timers if t["flat"])

    has_runtime_select = bool(resolved_env.get("TAU_SELECT_FILE"))
    is_compinst = (builder_name == "CompInstTauBuild")

    # Under CompInst without runtime TAU_SELECT_FILE on non-GCC compilers (Clang/icx/nvc),
    # tau_compiler.sh does not apply compile-time function lists.
    if is_compinst and not has_runtime_select and not compiler_supports_gnu_exclude:
        return (
            True,
            "Selective instrumentation compile-time check skipped on non-GCC CompInst "
            "(verified via selectRuntimeEnv)",
            failures,
            warnings,
        )

    def _calls_for(substr):
        return sum(t["calls"] for t in all_flat if substr in t["name"])

    inc_calls = int(round(_calls_for("sel_included_func")))
    if inc_calls != 7:
        failures.append(
            f"sel_included_func calls={inc_calls} (expected exactly 7)"
        )

    exc_calls = int(round(_calls_for("sel_excluded_func")))
    if exc_calls != 0:
        failures.append(
            f"sel_excluded_func was instrumented (calls={exc_calls}, expected 0 / absent)"
        )

    # Full selective instrumentation (wildcards + BEGIN_INCLUDE_LIST) applies to
    # PDT, SALT, LLVM plugin, and runtime TAU_SELECT_FILE (not GCC's compile-time
    # -finstrument-functions-exclude-function-list alone).
    full_select = (not is_compinst) or has_runtime_select
    if full_select:
        for hidden in ("sel_wildcard_hidden_1", "sel_wildcard_hidden_2", "sel_unlisted_func"):
            h_calls = int(round(_calls_for(hidden)))
            if h_calls != 0:
                failures.append(
                    f"{hidden} was instrumented (calls={h_calls}, expected 0 / absent)"
                )

    mode_desc = "runtime TAU_SELECT_FILE" if has_runtime_select else f"compile-time ({builder_name})"
    summary = (
        f"Selective instrumentation OK ({mode_desc}): sel_included_func=7x, "
        f"excluded{' + wildcard + unlisted' if full_select else ''} absent"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_throttle_accuracy(use_xml=False):
    """Validate that TAU throttling actually engaged on programs/throttle_check/."""
    failures = []
    warnings = []

    if use_xml:
        return True, "Throttle check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Throttle check failed: no profile files found"], warnings

    all_flat = []
    for pf in candidates:
        try:
            timers, _ues = parse_profile_full(pf)
        except OSError as exc:
            return False, "", [f"unreadable profile {pf}: {exc}"], warnings
        all_flat.extend(t for t in timers if t["flat"])

    hot_rows = [t for t in all_flat if "throttle_hot_tiny" in t["name"]]
    if not hot_rows:
        failures.append("throttle_hot_tiny missing from profile")
    else:
        throttled_hot = [t for t in hot_rows if "[THROTTLED]" in t["name"]]
        total_hot_calls = sum(t["calls"] for t in hot_rows)
        if not throttled_hot:
            failures.append(
                f"throttle_hot_tiny was NOT marked [THROTTLED] "
                f"(found: {[t['name'] for t in hot_rows]})"
            )
        if total_hot_calls <= 0 or total_hot_calls >= 250000:
            failures.append(
                f"throttle_hot_tiny calls={total_hot_calls:.0f} (expected 0 < calls < 250000 "
                f"proving throttling stopped recording)"
            )

    work_rows = [t for t in all_flat if "throttle_unthrottled_work" in t["name"]]
    if not work_rows:
        failures.append("throttle_unthrottled_work missing from profile")
    else:
        if any("[THROTTLED]" in t["name"] for t in work_rows):
            failures.append("throttle_unthrottled_work was erroneously marked [THROTTLED]")
        work_calls = int(round(sum(t["calls"] for t in work_rows)))
        if work_calls != 5:
            failures.append(
                f"throttle_unthrottled_work calls={work_calls} (expected exactly 5)"
            )

    hot_calls_disp = int(round(sum(t["calls"] for t in hot_rows))) if hot_rows else 0
    summary = (
        f"Throttling check OK: throttle_hot_tiny [THROTTLED] after {hot_calls_disp} calls "
        f"(<250000); throttle_unthrottled_work unthrottled (5 calls)"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 7. Low-Hanging Fruit Correctness Validators
# ---------------------------------------------------------------------------

def validate_merged_xml_invariants(xml_path="tauprofile.xml"):
    """Validate tauprofile.xml is well-formed XML with valid TIME Incl >= Excl >= 0."""
    failures = []
    warnings = []

    if not os.path.isfile(xml_path):
        return False, "", [f"merged XML profile '{xml_path}' not found"], warnings

    try:
        parsed = parse_merged_xml_profiles(xml_path)
    except ET.ParseError as exc:
        return False, "", [f"malformed merged XML '{xml_path}': {exc}"], warnings
    except OSError as exc:
        return False, "", [f"unreadable merged XML '{xml_path}': {exc}"], warnings

    if not parsed["threads"]:
        failures.append(f"merged XML '{xml_path}' contains 0 <profile> thread entries")
        return False, "", failures, warnings

    checked_rows = 0
    for tid_str, td in parsed["threads"].items():
        # Check TIME metric (or first wall-clock metric)
        time_rows = None
        for mname, rows in td["timers_by_metric"].items():
            if mname.upper() in ("TIME", "TAUGPU_TIME", "GET_TIME_OF_DAY", "WALL_CLOCK_TIME"):
                time_rows = rows
                break
        if time_rows is None:
            continue
        for t in time_rows:
            checked_rows += 1
            excl, incl, calls = t["excl"], t["incl"], t["calls"]
            if not (math.isfinite(excl) and math.isfinite(incl) and math.isfinite(calls)):
                failures.append(f"XML thread {tid_str} '{t['name']}': non-finite value")
                continue
            if calls < 0:
                failures.append(f"XML thread {tid_str} '{t['name']}': negative calls={calls}")
            if excl < -1.0 or incl < -1.0:
                failures.append(
                    f"XML thread {tid_str} '{t['name']}': negative TIME excl={excl} incl={incl}"
                )
            if incl + max(1.0, 1e-4 * abs(excl)) < excl:
                failures.append(
                    f"XML thread {tid_str} '{t['name']}': Incl ({incl}) < Excl ({excl})"
                )
            if len(failures) >= 10:
                break

    summary = (
        f"Merged XML invariants OK: {len(parsed['threads'])} thread(s), "
        f"{len(parsed['metrics'])} metric(s), {checked_rows} TIME rows verified"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_phase_profiles(use_xml=False):
    """Verify examples/phase/c++ produced [PHASE] timers for Iteration 0..4 and IO Phase."""
    failures = []
    warnings = []
    if use_xml:
        return True, "Phase check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Phase profile check failed: no profile files found"], warnings

    timers, _ues = parse_profile_full(candidates[0])
    flat = [t for t in timers if t["flat"]]

    for i in range(5):
        target = f"Iteration {i}"
        matches = [t for t in flat if target in t["name"] and "[PHASE]" in t["name"]]
        if not matches:
            # Some TAU builds omit "[PHASE]" suffix or format phase name directly
            matches = [t for t in flat if target in t["name"]]
        calls = int(round(sum(t["calls"] for t in matches)))
        if calls != 1:
            failures.append(f"phase timer '{target}' calls={calls} (expected 1)")

    io_matches = [t for t in flat if "IO Phase" in t["name"]]
    io_calls = int(round(sum(t["calls"] for t in io_matches)))
    if io_calls != 5:
        failures.append(f"phase timer 'IO Phase' calls={io_calls} (expected 5)")

    return (
        len(failures) == 0,
        "Phase profiling check OK: Iteration 0..4 (1x each) and IO Phase (5x) verified",
        failures,
        warnings,
    )


def validate_openmp_profiles(resolved_env=None, use_xml=False):
    """Verify OpenMP/OMPT/OPARI run recorded worker thread profiles and OpenMP events."""
    failures = []
    warnings = []
    if use_xml:
        return True, "OpenMP check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["OpenMP profile check failed: no profile files found"], warnings

    threads_seen = {_rank_ctx_thr(pf)[2] for pf in candidates}
    if len(threads_seen) < 2:
        failures.append(
            f"OpenMP profile check failed: expected >=2 thread profiles "
            f"(OMP_NUM_THREADS={(resolved_env or {}).get('OMP_NUM_THREADS', '4')}), "
            f"found only thread(s) {sorted(threads_seen)}"
        )

    omp_found = False
    for pf in candidates:
        try:
            timers, _ues = parse_profile_full(pf)
        except OSError:
            continue
        for t in timers:
            nm_lo = t["name"].lower()
            grp_lo = t["group"].lower()
            if (
                "openmp" in nm_lo
                or "omp " in nm_lo
                or "omp_" in nm_lo
                or "parallel" in nm_lo
                or "tau_openmp" in grp_lo
            ):
                omp_found = True
                break
        if omp_found:
            break

    if not omp_found:
        failures.append(
            "OpenMP profile check failed: no OpenMP/OMPT/OPARI region timers found in profiles"
        )

    return (
        len(failures) == 0,
        f"OpenMP profiling check OK: {len(threads_seen)} thread(s) + OpenMP regions verified",
        failures,
        warnings,
    )


def validate_python_profiles(test_name_key, use_xml=False):
    """Verify TAU Python instrumentation actually captured Python functions."""
    failures = []
    warnings = []
    if use_xml:
        return True, "Python check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Python profile check failed: no profile files found"], warnings

    all_names = set()
    for pf in candidates:
        try:
            timers, _ues = parse_profile_full(pf)
        except OSError:
            continue
        for t in timers:
            all_names.add(t["name"])

    if test_name_key == "python_auto":
        expected = ["OurMain", "f1", "f2"]
    elif test_name_key == "python_manual":
        expected = ["A Sleep for excl 5 secs", "B Sleep for excl 2 secs"]
    elif test_name_key == "python_tau_python":
        expected = ["firstPrimeAfter"]
    else:
        expected = []

    for sym in expected:
        if not any(sym in nm for nm in all_names):
            failures.append(
                f"Python profile missing expected Python function '{sym}' "
                f"(found {len(all_names)} timers)"
            )

    return (
        len(failures) == 0,
        f"Python profiling check OK ({test_name_key}): verified {', '.join(expected)}",
        failures,
        warnings,
    )


def validate_dyninst_profiles(use_xml=False):
    """Verify tau_run binary rewriting (programs/dyninst_check/) recorded exact call counts."""
    failures = []
    warnings = []
    if use_xml:
        return True, "Dyninst check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Dyninst profile check failed: no profile files found"], warnings

    prof0 = next((pf for pf in candidates if _rank_ctx_thr(pf) == (0, 0, 0)), candidates[0])
    try:
        timers, _ues = parse_profile_full(prof0)
    except OSError as exc:
        return False, "", [f"Dyninst profile check failed: unreadable {prof0}: {exc}"], warnings

    flat = [t for t in timers if t["flat"]]

    def _find_exact_or_sub(name_token):
        matches = [t for t in flat if re.search(rf"\b{re.escape(name_token)}\b", t["name"])]
        if not matches:
            return None
        return {
            "name": matches[0]["name"],
            "calls": sum(t["calls"] for t in matches),
            "excl": sum(t["excl"] for t in matches),
            "incl": sum(t["incl"] for t in matches),
        }

    expected_counts = [
        ("dyninst_leaf_work", 14, True),
        ("dyninst_outer_work", 2, False),
        ("dyninst_helper_work", 3, True),
        ("main", 1, False),
    ]
    found = {}
    for sym, exp_calls, require_excl_pos in expected_counts:
        row = _find_exact_or_sub(sym)
        if row is None:
            failures.append(f"Dyninst profile ({prof0}) missing expected function '{sym}'")
            continue
        found[sym] = row
        got_calls = int(round(row["calls"]))
        if got_calls != exp_calls:
            failures.append(
                f"Dyninst profile ({prof0}) '{sym}' calls={got_calls} (expected {exp_calls})"
            )
        if require_excl_pos and row["excl"] <= 0.0:
            failures.append(
                f"Dyninst profile ({prof0}) '{sym}' Excl={row['excl']} (expected > 0)"
            )
        if row["incl"] <= 0.0:
            failures.append(
                f"Dyninst profile ({prof0}) '{sym}' Incl={row['incl']} (expected > 0)"
            )

    if "dyninst_outer_work" in found and "dyninst_leaf_work" in found:
        if found["dyninst_outer_work"]["incl"] + 1.0 < found["dyninst_leaf_work"]["incl"]:
            failures.append(
                f"Dyninst profile ({prof0}) Incl(dyninst_outer_work)="
                f"{found['dyninst_outer_work']['incl']:.4g} < "
                f"Incl(dyninst_leaf_work)={found['dyninst_leaf_work']['incl']:.4g}"
            )

    summary = (
        f"Dyninst binary-rewriting check OK ({os.path.basename(prof0)}): "
        f"dyninst_leaf_work=14x, dyninst_outer_work=2x, dyninst_helper_work=3x, main=1x"
    )
    return len(failures) == 0, summary, failures, warnings


# ---------------------------------------------------------------------------
# 8. Runtime Lifecycle & Concurrency Correctness Validators
# ---------------------------------------------------------------------------

def validate_profile_metadata_xml(profiles=None):
    """Validate embedded <metadata>...</metadata> XML blocks across flat profile files.

    Broad invariant catching torn/truncated/malformed XML metadata caused by
    concurrent teardown or metadata serialization races.
    """
    failures = []
    warnings = []

    if profiles is None:
        profiles = sorted(glob.glob("profile.*.*.*"))
        if not profiles:
            for md in sorted(glob.glob("MULTI_*")):
                if os.path.isdir(md):
                    profiles.extend(sorted(glob.glob(os.path.join(md, "profile.*.*.*"))))

    if not profiles:
        return True, "", failures, warnings

    checked = 0
    for pf in profiles:
        try:
            with open(pf, "r", encoding="utf-8", errors="replace") as fh:
                # Metadata lives in the profile header (first few lines).
                header_chunks = []
                in_meta = False
                for idx, line in enumerate(fh):
                    if "<metadata>" in line:
                        in_meta = True
                    if in_meta:
                        header_chunks.append(line)
                        if "</metadata>" in line:
                            break
                    elif idx >= 10:
                        break
        except OSError as exc:
            failures.append(f"Profile XML metadata check failed: unreadable {pf}: {exc}")
            if len(failures) >= 5:
                break
            continue

        if not header_chunks:
            continue

        joined = "".join(header_chunks)
        start = joined.find("<metadata>")
        end = joined.find("</metadata>", start)
        if end < 0:
            failures.append(f"Profile '{pf}' has truncated <metadata> block (missing </metadata>)")
            if len(failures) >= 5:
                break
            continue

        snippet = joined[start : end + len("</metadata>")]
        if "\x00" in snippet:
            failures.append(f"Profile '{pf}' <metadata> contains embedded NUL byte(s)")
            if len(failures) >= 5:
                break
            continue

        try:
            root = ET.fromstring(snippet)
        except ET.ParseError as exc:
            failures.append(f"Profile '{pf}' has malformed <metadata> XML: {exc}")
            if len(failures) >= 5:
                break
            continue

        if len(root.findall("attribute")) == 0:
            failures.append(f"Profile '{pf}' <metadata> contains 0 <attribute> entries")
            if len(failures) >= 5:
                break
            continue

        checked += 1

    summary = (
        f"Flat profile XML metadata OK: {checked} profile(s) verified"
        if checked > 0
        else ""
    )
    return len(failures) == 0, summary, failures, warnings


def validate_mpi_thread_counts(
    expected_per_rank=3,
    required_worker_func="mpi_pthread_worker_work",
    use_xml=False,
):
    """Verify exact per-rank thread profile counts on MPI+pthread apps.

    Catches spurious OpenMPI/MPICH/PMIx/UCX daemon thread registration under
    tau_exec -io -memory as well as missing user worker thread profiles.
    """
    failures = []
    warnings = []

    rank_threads = {}  # rank -> set[thr]
    rank_worker_hits = {}  # rank -> set[thr] that recorded required_worker_func

    if use_xml:
        if not os.path.isfile("tauprofile.xml"):
            return False, "", ["MPI thread-count check failed: tauprofile.xml not found"], warnings
        try:
            parsed = parse_merged_xml_profiles("tauprofile.xml")
        except Exception as exc:
            return False, "", [f"MPI thread-count XML parse failed: {exc}"], warnings
        for _tid, td in parsed["threads"].items():
            r, thr = td["rank"], td["thr"]
            rank_threads.setdefault(r, set()).add(thr)
            tlist = td["timers_by_metric"].get("TIME") or td["timers_by_metric"].get("TAUGPU_TIME")
            if tlist is None and td["timers_by_metric"]:
                tlist = next(iter(td["timers_by_metric"].values()))
            for t in (tlist or []):
                if t["flat"] and required_worker_func in t["name"] and t["calls"] >= 1:
                    rank_worker_hits.setdefault(r, set()).add(thr)
                    break
    else:
        candidates = _find_time_or_default_profiles()
        if not candidates:
            return False, "", ["MPI thread-count check failed: no profile files found"], warnings
        for pf in candidates:
            r, _c, thr = _rank_ctx_thr(pf)
            rank_threads.setdefault(r, set()).add(thr)
            try:
                timers, _ues = parse_profile_full(pf)
            except OSError as exc:
                return False, "", [f"MPI thread-count check unreadable {pf}: {exc}"], warnings
            for t in timers:
                if t["flat"] and required_worker_func in t["name"] and t["calls"] >= 1:
                    rank_worker_hits.setdefault(r, set()).add(thr)
                    break

    if len(rank_threads) < 2:
        failures.append(
            f"MPI thread-count check expected >=2 MPI ranks, found {len(rank_threads)}"
        )

    expected_workers = max(expected_per_rank - 1, 0)
    for r in sorted(rank_threads.keys()):
        thrs = sorted(rank_threads[r])
        if len(thrs) != expected_per_rank:
            failures.append(
                f"rank {r}: found {len(thrs)} thread profile(s) {thrs} "
                f"(expected exactly {expected_per_rank}: main + {expected_workers} user workers; "
                f"extra profiles indicate spurious MPI/PMIx/UCX daemon thread registration)"
            )
        hits = sorted(rank_worker_hits.get(r, set()))
        if expected_workers > 0 and len(hits) < expected_workers:
            failures.append(
                f"rank {r}: '{required_worker_func}' seen on {len(hits)} thread(s) {hits} "
                f"(expected >= {expected_workers} worker threads)"
            )

    summary = (
        f"MPI thread-count check OK: {len(rank_threads)} ranks, "
        f"exactly {expected_per_rank} thread profiles/rank (no spurious daemon threads)"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_omp_cold_start(resolved_env=None, use_xml=False):
    """Verify concurrent OpenMP cold-start registration produced OMP_NUM_THREADS distinct profiles."""
    failures = []
    warnings = []
    if use_xml:
        return True, "OpenMP cold-start check skipped for merged XML", failures, warnings

    resolved_env = resolved_env or {}
    try:
        expected_threads = int(resolved_env.get("OMP_NUM_THREADS", "4"))
    except (TypeError, ValueError):
        expected_threads = 4

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["OpenMP cold-start check failed: no profile files found"], warnings

    threads_seen = {}
    for pf in candidates:
        _r, _c, thr = _rank_ctx_thr(pf)
        try:
            timers, _ues = parse_profile_full(pf)
        except OSError as exc:
            return False, "", [f"OpenMP cold-start check unreadable {pf}: {exc}"], warnings
        threads_seen[thr] = [t for t in timers if t["flat"]]

    if len(threads_seen) != expected_threads:
        failures.append(
            f"OpenMP cold-start check expected exactly {expected_threads} distinct thread "
            f"profiles (OMP_NUM_THREADS={expected_threads}), found {len(threads_seen)}: "
            f"{sorted(threads_seen.keys())}"
        )

    for thr in sorted(threads_seen.keys()):
        flat = threads_seen[thr]
        w_row = _find_flat_timer(flat, "omp_cold_worker")
        l_row = _find_flat_timer(flat, "omp_cold_leaf_work")
        if w_row is None:
            failures.append(f"thread {thr}: missing 'omp_cold_worker' timer")
        elif int(round(w_row["calls"])) != 1 or w_row["incl"] <= 0.0:
            failures.append(
                f"thread {thr}: 'omp_cold_worker' calls={w_row['calls']:.0f} "
                f"Incl={w_row['incl']:.4g} (expected calls=1, Incl>0)"
            )
        if l_row is None:
            failures.append(f"thread {thr}: missing 'omp_cold_leaf_work' timer")
        elif int(round(l_row["calls"])) != 5 or l_row["excl"] <= 0.0:
            failures.append(
                f"thread {thr}: 'omp_cold_leaf_work' calls={l_row['calls']:.0f} "
                f"Excl={l_row['excl']:.4g} (expected calls=5, Excl>0)"
            )

    summary = (
        f"OpenMP cold-start check OK: {len(threads_seen)}/{expected_threads} distinct thread "
        f"profiles, each with omp_cold_worker=1x and omp_cold_leaf_work=5x"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_lifecycle_mem_check(use_xml=False):
    """Verify programs/lifecycle_mem_check/ tracked user thread_local allocations
    without false-positive MEMORY LEAK! or Memory Error! reports from glibc
    __cxa_atexit / on_exit / __cxa_thread_atexit_impl bookkeeping."""
    failures = []
    warnings = []
    if use_xml:
        return True, "Lifecycle memory check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Lifecycle memory check failed: no profile files found"], warnings

    all_ues = {}
    worker_alloc_matches = []
    worker_free_matches = []

    for pf in candidates:
        try:
            _timers, ues = parse_profile_full(pf)
        except OSError as exc:
            return False, "", [f"Lifecycle memory check unreadable {pf}: {exc}"], warnings
        m_tid = re.search(r"profile\.\d+\.\d+\.(\d+)$", os.path.basename(pf))
        is_worker = bool(m_tid and int(m_tid.group(1)) > 0)
        for ename, stats in ues.items():
            all_ues.setdefault(ename, []).append(stats)
            if ename.startswith("Heap Allocate : ") and (
                "TlsBufferHolder" in ename or "tls_worker_body" in ename or "worker_thread_fn" in ename
            ):
                worker_alloc_matches.append(stats)
            elif ename.startswith("Heap Free : ") and (
                "TlsBufferHolder" in ename
                or "tls_worker_body" in ename
                or "worker_thread_fn" in ename
                or (is_worker and ename == "Heap Free : .TAU application")
            ):
                worker_free_matches.append(stats)

    for ename in sorted(all_ues.keys()):
        if ename.startswith("Memory Error!"):
            failures.append(f"unexpected memory error event: '{ename}'")
        elif ename.startswith("MEMORY LEAK!"):
            merged_leak = _merge_ue(all_ues[ename])
            failures.append(
                f"false-positive memory leak reported: '{ename}' ({merged_leak})"
            )

    # Confirm user thread_local 32768-byte allocations across 4 pthreads WERE measured
    # (guards against the memory wrapper being left suppressed/disabled).
    alloc_agg = _merge_ue(worker_alloc_matches)
    free_agg = _merge_ue(worker_free_matches)
    if alloc_agg is None or alloc_agg["num"] < 4 or alloc_agg["total"] < 4.0 * 32768.0 - 1.0:
        failures.append(
            f"expected >=4 user thread_local allocations totaling >=131072 B, got {alloc_agg}"
        )
    if free_agg is None or free_agg["num"] < 4 or free_agg["total"] < 4.0 * 32768.0 - 1.0:
        failures.append(
            f"expected >=4 user thread_local frees totaling >=131072 B, got {free_agg}"
        )

    summary = (
        "Lifecycle memory check OK: 0 false leaks across >32 atexit/on_exit + "
        "4 pthread thread_local destructors; user 4x32768 B alloc/free verified"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_shlib_bfd_profiles(use_xml=False):
    """Verify programs/shlib_bfd_check/ resolved exact function symbols and call
    counts across both DT_NEEDED and dlopen()-loaded shared libraries."""
    failures = []
    warnings = []
    if use_xml:
        return True, "Shared-library BFD check skipped for merged XML", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", ["Shared-library BFD check failed: no profile files found"], warnings

    prof0 = next((pf for pf in candidates if _rank_ctx_thr(pf) == (0, 0, 0)), candidates[0])
    try:
        timers, _ues = parse_profile_full(prof0)
    except OSError as exc:
        return False, "", [f"Shared-library BFD check unreadable {prof0}: {exc}"], warnings

    flat = [t for t in timers if t["flat"]]
    expected = [
        ("shlib_alpha_work", 5),
        ("shlib_beta_work", 7),
        ("shlib_dlopen_work", 3),
    ]
    for sym, exp_calls in expected:
        matches = [
            t for t in flat
            if re.search(rf"\b{re.escape(sym)}\b", t["name"]) and "UNRESOLVED" not in t["name"]
        ]
        if not matches:
            failures.append(
                f"Shared-library BFD check ({prof0}): missing resolved symbol '{sym}'"
            )
            continue
        got_calls = int(round(sum(t["calls"] for t in matches)))
        tot_excl = sum(t["excl"] for t in matches)
        if got_calls != exp_calls:
            failures.append(
                f"Shared-library BFD check ({prof0}): '{sym}' calls={got_calls} (expected {exp_calls})"
            )
        if tot_excl <= 0.0:
            failures.append(
                f"Shared-library BFD check ({prof0}): '{sym}' Excl={tot_excl} (expected > 0)"
            )

    summary = (
        f"Shared-library BFD check OK ({os.path.basename(prof0)}): "
        f"shlib_alpha_work=5x, shlib_beta_work=7x, shlib_dlopen_work=3x resolved"
    )
    return len(failures) == 0, summary, failures, warnings


def validate_runtime_feature_env(env_name, resolved_env=None, use_xml=False):
    """Verify targeted runtime feature environments actually produced their outputs."""
    failures = []
    warnings = []
    if use_xml:
        return True, "", failures, warnings

    if env_name not in ("callsiteEnv", "heapHeadroomEnv", "ebsUnwindEnv"):
        return True, "", failures, warnings

    candidates = _find_time_or_default_profiles()
    if not candidates:
        return False, "", [f"Runtime feature check ({env_name}): no profile files found"], warnings

    all_timers = []
    all_ues = {}
    for pf in candidates:
        try:
            timers, ues = parse_profile_full(pf)
        except OSError:
            continue
        all_timers.extend(timers)
        for k, v in ues.items():
            all_ues.setdefault(k, []).append(v)

    if env_name == "callsiteEnv":
        cs_count = sum(1 for t in all_timers if "[CALLSITE]" in t["name"])
        if cs_count == 0:
            failures.append(
                "callsiteEnv check failed: 0 [CALLSITE] entries found with TAU_CALLSITE=1"
            )
        return (
            len(failures) == 0,
            f"Callsite feature check OK: {cs_count} [CALLSITE] entries recorded",
            failures,
            warnings,
        )

    if env_name == "heapHeadroomEnv":
        heap_ev = _merge_ue([
            s for k, sl in all_ues.items() for s in sl
            if "heap memory used" in k.lower()
        ])
        rss_ev = _merge_ue([
            s for k, sl in all_ues.items() for s in sl
            if "memory footprint (vmrss)" in k.lower()
        ])
        hwm_ev = _merge_ue([
            s for k, sl in all_ues.items() for s in sl
            if "resident set size (vmhwm)" in k.lower()
        ])
        if heap_ev is None or heap_ev["num"] <= 0:
            failures.append(
                "heapHeadroomEnv check failed: missing 'Heap Memory Used (KB)' user event"
            )
        if rss_ev is None or rss_ev["num"] <= 0 or rss_ev["max"] <= 0.0:
            failures.append(
                "heapHeadroomEnv check failed: missing/zero 'Memory Footprint (VmRSS) (KB)' user event"
            )
        if hwm_ev is None or hwm_ev["num"] <= 0 or hwm_ev["max"] <= 0.0:
            failures.append(
                "heapHeadroomEnv check failed: missing/zero 'Peak Memory Usage Resident Set Size (VmHWM) (KB)' user event"
            )
        return (
            len(failures) == 0,
            "Heap & memory footprint feature check OK: Heap Memory Used + VmRSS + VmHWM recorded",
            failures,
            warnings,
        )

    if env_name == "ebsUnwindEnv":
        uw_count = sum(
            1 for t in all_timers
            if "[UNWIND]" in t["name"] or "TAU_UNWIND" in t["group"]
        )
        if uw_count == 0:
            failures.append(
                "ebsUnwindEnv check failed: 0 [UNWIND] entries found with TAU_EBS_UNWIND=1"
            )
        return (
            len(failures) == 0,
            f"EBS unwind feature check OK: {uw_count} [UNWIND] entries recorded",
            failures,
            warnings,
        )

    return True, "", failures, warnings


def validate_llvm_min_inst_check(mode, use_xml=False):
    """Validate explicit TAU_COMPILER_MIN_INSTRUCTION_COUNT overrides on
    programs/llvm_min_inst_check/ under LLVMTauBuild (TAU_Profiling.so).

    - mode == 'low'  (TAU_COMPILER_MIN_INSTRUCTION_COUNT=1):
        llvm_tiny_leaf (7), llvm_compact_loop (5), llvm_large_func (3) all present.
    - mode == 'high' (TAU_COMPILER_MIN_INSTRUCTION_COUNT=100):
        llvm_large_func (3) present; llvm_tiny_leaf and llvm_compact_loop absent.
    """
    failures = []
    warnings = []
    all_timers = []

    if use_xml and os.path.isfile("tauprofile.xml"):
        try:
            parsed = parse_merged_xml_profiles("tauprofile.xml")
            for tdata in parsed["threads"].values():
                tmap = tdata["timers_by_metric"]
                tlist = tmap.get("TIME") or tmap.get("TAUGPU_TIME") or (next(iter(tmap.values())) if tmap else [])
                all_timers.extend(tlist)
        except Exception as exc:
            return False, "", [f"Failed to parse tauprofile.xml: {exc}"], warnings
    else:
        for p in _find_time_or_default_profiles():
            timers, _ = parse_profile_full(p)
            all_timers.extend(timers)

    if not all_timers:
        return False, "", ["No profile timers found for llvm_min_inst_check"], warnings

    tiny = _find_flat_timer(all_timers, "llvm_tiny_leaf")
    loop = _find_flat_timer(all_timers, "llvm_compact_loop")
    large = _find_flat_timer(all_timers, "llvm_large_func")

    if mode == "low":
        for label, entry, exp_calls in [
            ("llvm_tiny_leaf", tiny, 7),
            ("llvm_compact_loop", loop, 5),
            ("llvm_large_func", large, 3),
        ]:
            if entry is None:
                failures.append(
                    f"TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 missing expected '{label}'"
                )
            elif not _approx_eq(entry["calls"], exp_calls, tol=0.5):
                failures.append(
                    f"TAU_COMPILER_MIN_INSTRUCTION_COUNT=1 '{label}' calls={entry['calls']} != {exp_calls}"
                )
        summary = (
            "LLVM min-instruction override OK (count=1): "
            "llvm_tiny_leaf=7x, llvm_compact_loop=5x, llvm_large_func=3x"
        )
    elif mode == "high":
        if large is None:
            failures.append(
                "TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 missing expected 'llvm_large_func'"
            )
        elif not _approx_eq(large["calls"], 3, tol=0.5):
            failures.append(
                f"TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 'llvm_large_func' calls={large['calls']} != 3"
            )
        if tiny is not None:
            failures.append(
                f"TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 unexpectedly instrumented 'llvm_tiny_leaf' (calls={tiny['calls']})"
            )
        if loop is not None:
            failures.append(
                f"TAU_COMPILER_MIN_INSTRUCTION_COUNT=100 unexpectedly instrumented 'llvm_compact_loop' (calls={loop['calls']})"
            )
        summary = (
            "LLVM min-instruction override OK (count=100): "
            "llvm_large_func=3x, llvm_tiny_leaf + llvm_compact_loop filtered"
        )
    else:
        return False, "", [f"Unknown llvm_min_inst_check mode '{mode}'"], warnings

    return len(failures) == 0, summary, failures, warnings
