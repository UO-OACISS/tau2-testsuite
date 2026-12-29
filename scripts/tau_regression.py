#!/usr/bin/env python3

import sys
import os
import argparse
import string
import glob
# import profile_diff
import datetime
import json
import fnmatch
import re
import shlex
import signal
import socket
#import cgi
import html
import math
import configs
import correctness_checks
import overhead_tracker
from tests import *
from subprocess import check_output
import subprocess
import shutil
import tempfile
import threading
import time

errorsFound = 0
warningsFound = 0
spackEnv=""
TEST_ROOT=""
TAU_ROOT=""
_OVERHEAD_SAMPLES = {}
_SALT_AVAILABLE = None
_PAPI_FP_PRESET_CACHE = {}
_OTF2_PRINT_CACHE = {}

# ---------------------------------------------------------------------------
# Profile comparison configuration
# ---------------------------------------------------------------------------

# Threshold (%) for cross-run timing comparison.  Differences above this
# level are reported as soft warnings.  Call count changes are always a hard
# error regardless of threshold.  200% is deliberately high: natural timing
# variance between runs on a loaded shared HPC machine can easily reach 50-100%,
# so a lower threshold produces far too many false warnings.
# Override at runtime with TAU_DIFF_TIMING_THRESHOLD=<float>.
_TIMING_THRESHOLD = float(os.environ.get("TAU_DIFF_TIMING_THRESHOLD", "200.0"))

# Threshold (%) for cross-builder (PDT vs CompInst vs LLVM vs SALT) timing
# comparison within a single run.  PDT instrumentation always adds measurable
# overhead relative to CompInst, so a high threshold avoids persistent false
# positives while still catching egregious regressions.
# Override at runtime with TAU_DIFF_BUILDER_THRESHOLD=<float>.
_BUILDER_THRESHOLD = float(os.environ.get("TAU_DIFF_BUILDER_THRESHOLD", "200.0"))

# Set TAU_UPDATE_BASELINE=1 to force a cache update even when the run had errors.
_FORCE_UPDATE_BASELINE = os.environ.get("TAU_UPDATE_BASELINE", "0").strip() == "1"

# Maximum number of function-diff entries printed per profile comparison.
# Prevents enormous HTML output for large GPU/MPI profiles with many EBS entries.
# Override with TAU_DIFF_MAX_DISPLAY=<int>.
_MAX_DIFF_DISPLAY = int(os.environ.get("TAU_DIFF_MAX_DISPLAY", "25"))

# Module-level cache for the lazily imported tau_diff module.
_tau_diff_module = None

# Enable profile value checking (cross-run baseline comparison, cross-builder
# comparison, and structural invariant checks).  Off by default so that
# unattended automatic runs are not flooded with expected false-positive warnings
# while baselines are still being established.  Set TAU_PROFILE_CHECKS=1, or
# pass --profile-checks to runtests.py, to enable.
_PROFILE_CHECKS = os.environ.get("TAU_PROFILE_CHECKS", "0").strip() == "1"

# Consecutive SLURM pending-queue timeouts allowed before tripping the
# circuit breaker and skipping remaining MPI tests for the rest of the run.
_SLURM_QUEUE_TIMEOUT_LIMIT = 3
_LAST_CMD_SLURM_QUEUE_TIMEOUT = False
_LAST_CMD_SLURM_QUEUE_REASON = ""

def printSysInfo(config):
    output("System Config")
    print(config.description)
    # system("env")
    system("hostname",reportTime=False)
    system("date",reportTime=False)
    system("uname -a",reportTime=False)
    system("module list 2>&1", reportError=False, reportTime=False)
    _seen_compilers = set()
    for _m in re.finditer(r'(?<![a-zA-Z0-9_])-(?:c\+\+|cc)=(\S+)', config.baseConfig):
        _cc = _m.group(1)
        if _cc not in _seen_compilers:
            _seen_compilers.add(_cc)
            system("which " + _cc, reportError=False,reportTime=False)
            system(_cc + " --version", reportError=False,reportTime=False)
    _f90m = re.search(r'-fortran=(\S+)', config.f90)
    if _f90m:
        _fc = _f90m.group(1)
        if _fc not in _seen_compilers:
            _seen_compilers.add(_fc)
            system("which " + _fc, reportError=False,reportTime=False)
            system(_fc + " --version", reportError=False,reportTime=False)
    system("which java",reportTime=False)
    if config.f90 == "-fortran=intel":
        systemq("which ifort ; which ifc; which efc")
        systemq("which icc ; which icpc; which ecc ; which ecpc; which icx; which icpx")
        systemq("ifort -V")
        systemq("ifc -V")
        systemq("icc -V")
        systemq("icpc -V")
        systemq("ecc -V")
        systemq("ecpc -V")
        systemq("efc -V")
        systemq("icpx -V")
        systemq("icx -V")

def output(message, headerLevel="3", color="green"):
    if not hasattr(output, "linkDex"):
        output.linkDex = 0
    print("<h"+headerLevel+" id=\"anchor-"+str(output.linkDex)+"\"><font color="+color+">\n" +
          message + "\n</font></h"+headerLevel+">")
    output.linkDex+=1;

def error(message):
    global errorsFound
    errorsFound = errorsFound + 1
    # print "</pre><h1><font color=red>\n BLUNDER: " + message + "\n</font></h1><pre>";
#    print "<h1><font color=red>\n BLUNDER: " + message + "\n</font></h1>";
    output("FEHLER: "+message, "1", "red")

def outputHeader(message):
    output(message, "2", "blue")

def warning(message):
    global warningsFound
    warningsFound = warningsFound + 1
    # print "</pre><h3><font color=darkorange>\n BEWARE: " + message + "\n</font></h3><pre>";
    # print "<h3><font color=darkorange>\n BEWARE: " + message + "\n</font></h3>";
    output("BEWARE: "+message, "3", "darkorange")

def end(code):
    if (errorsFound == 0):
        outputHeader("No Errors!")
    else:
        output("Failure: Encountered %d errors" % errorsFound, "1", "red")
        

    if (warningsFound == 0):
        outputHeader("No Warnings!")
    else:
        warning("Caution: Encountered %d warnings" % warningsFound)
    print("</body>\n</html>\n")  # <PRE>
    sys.exit(errorsFound)

def usage():
    print("Usage: tau_regression.py <configuration> [run_root] [--tests DIR ...]")
    sys.exit(-1)

def _all_descendant_pids(root_pid):
    """
    Walk /proc to find all live descendant PIDs of root_pid, recursively.
    No external dependencies -- reads /proc/<pid>/stat for each process's
    PPID and builds the tree in-memory, then does a BFS/DFS from root_pid.
    """
    children_of = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return [root_pid]

    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(f"/proc/{pid}/stat", "r") as f:
                stat_line = f.read()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue  # process exited mid-scan, or not ours to read

        try:
            after_comm = stat_line.rsplit(")", 1)[1]
            fields = after_comm.split()
            ppid = int(fields[1])  # state is fields[0], ppid is fields[1]
        except (IndexError, ValueError):
            continue

        children_of.setdefault(ppid, []).append(pid)

    result = []
    frontier = [root_pid]
    seen = set()
    while frontier:
        pid = frontier.pop()
        if pid in seen:
            continue
        seen.add(pid)
        result.append(pid)
        frontier.extend(children_of.get(pid, []))

    return result

def _proc_stat_info(pid):
    """Return (state, ppid, pgrp, sid, starttime) from /proc/<pid>/stat, or None."""
    try:
        with open(f"/proc/{pid}/stat", "r") as f:
            data = f.read()
        fields = data.rsplit(")", 1)[1].split()
        return (
            fields[0],
            int(fields[1]),
            int(fields[2]),
            int(fields[3]),
            int(fields[19]),
        )
    except Exception:
        return None


def _proc_state(pid):
    info = _proc_stat_info(pid)
    return info[0] if info is not None else None


def _session_or_group_pids(pgid):
    """Return [(pid, starttime), ...] for live non-zombie PIDs with pgrp or sid == pgid."""
    self_pid = os.getpid()
    matches = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return matches

    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == self_pid:
            continue
        info = _proc_stat_info(pid)
        if info is None:
            continue
        state, _ppid, pgrp, sid, starttime = info
        if state == "Z":
            continue
        if pgrp == pgid or sid == pgid:
            matches.append((pid, starttime))
    return matches


def _record_pids(seen_pids, pids):
    """Record current starttime for each live PID so later signals cannot hit reused PIDs."""
    self_pid = os.getpid()
    for pid in pids:
        if pid == self_pid or pid in seen_pids:
            continue
        info = _proc_stat_info(pid)
        if info is not None and info[0] != "Z":
            seen_pids[pid] = info[4]


def _live_tracked_pids(root_pid, pgid, seen_pids):
    """Discover and return leaf-first live PIDs in the process tree, group, or session.

    Because reparented orphans (PPID == 1) vanish from _all_descendant_pids(root_pid),
    combining PPID traversal with session/process-group scanning and previously seen
    (pid, starttime) pairs ensures surviving grandchildren are always found.
    """
    _record_pids(seen_pids, _all_descendant_pids(root_pid))
    for pid, starttime in _session_or_group_pids(pgid):
        if pid not in seen_pids:
            seen_pids[pid] = starttime

    self_pid = os.getpid()
    live = []
    for pid, expected_start in list(seen_pids.items()):
        if pid == self_pid:
            continue
        info = _proc_stat_info(pid)
        if info is None or info[0] == "Z" or info[4] != expected_start:
            continue
        live.append(pid)
    # Signal newer/leaf PIDs before older/wrapper PIDs.
    live.sort(reverse=True)
    return live


def _proc_comm(pid):
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except Exception:
        return ""


# Wrapper/launcher process names that must be left alive during Stage 1 of a
# timeout so that stdout/stderr forwarding stays open while TAU's in-process
# SIGQUIT backtrace handler resolves symbols and flushes stderr.
_LAUNCHER_COMMS = frozenset({
    "bash", "sh", "dash", "zsh", "time", "timeout", "env",
    "mpirun", "mpiexec", "mpiexec.hydra", "orterun", "prterun",
    "prted", "orted", "hydra_pmi_proxy", "pmi_proxy", "mpirun_rsh",
    "aprun", "jsrun", "srun", "tau_exec",
})

# Grace windows (seconds) during staged timeout teardown.
# Stage 1 lets TAU's tauBacktraceHandler resolve BFD symbols, echo the stack
# trace to stderr, and complete its built-in 5s exit delay.
_TIMEOUT_STAGE1_GRACE = 20
_TIMEOUT_STAGE2_GRACE = 5
# Short grace window after a non-timeout command exits before declaring a
# surviving process in its session/group a straggler (avoids exit-ordering races).
_STRAGGLER_GRACE = 2.0


def _select_app_pids(descendant_pids, root_pid=None):
    """Return leaf-first live application PIDs, excluding launchers/wrappers.

    Note: bash may exec-optimize a single sequential command so that root_pid
    itself is the application process; filtering by _LAUNCHER_COMMS handles
    both the wrapper-shell and direct-exec cases cleanly.
    """
    app_pids = []
    for pid in reversed(descendant_pids):
        state = _proc_state(pid)
        if state in (None, "Z"):
            continue
        if _proc_comm(pid) in _LAUNCHER_COMMS:
            continue
        app_pids.append(pid)
    return app_pids


def _prepare_srun_command(command):
    """Tag leading srun invocations with a unique --job-name for timeout inspection.

    Returns (exec_command, slurm_job_name).  Leaves non-srun commands unchanged.
    """
    if not re.match(r'^\s*srun\b', command):
        return command, None
    # Check if --job-name / -J is already present before the command payload.
    m_existing = re.search(r'(?:^|\s)(?:--job-name=|-J\s*)(\S+)', command)
    if m_existing:
        return command, m_existing.group(1)
    job_name = f"tau_{os.getpid()}_{int(time.time() * 1000) % 1000000}"
    tagged = re.sub(
        r'^(\s*srun\b)',
        lambda m: f"{m.group(1)} --job-name={job_name}",
        command,
        count=1,
    )
    return tagged, job_name


def _run_diag_cmd(args, timeout=5):
    """Run a bounded diagnostic command without raising. Returns (rc, output)."""
    try:
        res = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return res.returncode, (res.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return 124, f"<timed out after {timeout}s>"
    except FileNotFoundError:
        return 127, f"<command not found: {args[0]}>"
    except Exception as e:
        return -1, f"<error: {e}>"


def _query_slurm_job(job_name):
    """Query squeue for a tagged SLURM job. Returns a status dict or None."""
    if not job_name:
        return None
    rc, out = _run_diag_cmd(
        ["squeue", "-h", f"--name={job_name}", "-o", "%i|%t|%P|%M|%N|%R"],
        timeout=5,
    )
    if rc != 0 or not out:
        return None
    first_line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    if not first_line:
        return None
    parts = first_line.split("|", 5)
    if len(parts) < 6:
        return None
    return {
        "job_id": parts[0].strip(),
        "state": parts[1].strip(),
        "partition": parts[2].strip(),
        "elapsed": parts[3].strip(),
        "nodes": parts[4].strip(),
        "reason": parts[5].strip(),
    }


def _read_ptrace_scope():
    """Return Linux Yama ptrace_scope ('0' if unrestricted or Yama absent)."""
    try:
        with open("/proc/sys/kernel/yama/ptrace_scope", "r") as f:
            return f.read().strip()
    except OSError:
        return "0"


def _try_gdb_live_backtraces(pids, max_pids=4, per_pid_timeout=10):
    """Best-effort live gdb backtrace for surviving local app PIDs.

    Only runs when kernel.yama.ptrace_scope == '0' (sibling ptrace allowed)
    and gdb is installed; skips cleanly otherwise without EPERM noise.
    """
    scope = _read_ptrace_scope()
    if scope != "0":
        return [
            f"Live gdb attach skipped (kernel.yama.ptrace_scope={scope} blocks sibling ptrace)."
        ]
    if not shutil.which("gdb"):
        return ["Live gdb attach skipped (gdb not found in PATH)."]

    lines = []
    for pid in pids[:max_pids]:
        state = _proc_state(pid)
        if state in (None, "Z", "D"):
            lines.append(f"--- live gdb pid={pid} skipped (state={state}) ---")
            continue
        comm = _proc_comm(pid)
        rc, out = _run_diag_cmd(
            [
                "gdb", "--batch", "--quiet",
                "-ex", "set pagination off",
                "-ex", "thread apply all bt",
                "-p", str(pid),
            ],
            timeout=per_pid_timeout,
        )
        lines.append(f"--- live gdb pid={pid} ({comm}, state={state}, rc={rc}) ---")
        if out:
            lines.append(out)
    return lines


def _capture_timeout_context(descendant_pids, slurm_job_name=None, command=""):
    """Collect lightweight process, host, and SLURM diagnostics before signaling."""
    lines = []
    slurm_info = None

    # 1. Process tree snapshot (state, CPU%, RSS, wait channel, args)
    if descendant_pids:
        pid_csv = ",".join(str(p) for p in descendant_pids)
        rc, out = _run_diag_cmd(
            [
                "ps", "-o", "pid,ppid,stat,pcpu,pmem,rss,etime,wchan:24,args",
                "-p", pid_csv,
            ],
            timeout=5,
        )
        lines.append("=== Process Tree Snapshot (before signaling) ===")
        if rc == 0 and out:
            lines.append(out)
        else:
            for p in descendant_pids:
                lines.append(f"pid={p} comm={_proc_comm(p)} state={_proc_state(p)}")

    # 2. Host load, memory, and top CPU consumers (spots external contention)
    lines.append("=== Host Context ===")
    _, up_out = _run_diag_cmd(["uptime"], timeout=5)
    if up_out:
        lines.append(f"uptime: {up_out}")
    _, mem_out = _run_diag_cmd(["free", "-h"], timeout=5)
    if mem_out:
        lines.append(mem_out)
    rc_top, top_out = _run_diag_cmd(
        ["ps", "-eo", "pid,user,pcpu,pmem,stat,comm", "--sort=-pcpu"],
        timeout=5,
    )
    if rc_top == 0 and top_out:
        top_lines = top_out.splitlines()[:6]
        lines.append("Top CPU processes:")
        lines.extend(top_lines)

    # 3. SLURM context if srun is involved
    has_srun = bool(slurm_job_name) or any(
        _proc_comm(p) == "srun" for p in descendant_pids
    )
    if has_srun:
        lines.append("=== SLURM Status ===")
        slurm_info = _query_slurm_job(slurm_job_name)
        if slurm_info is not None:
            st = slurm_info["state"]
            jid = slurm_info["job_id"]
            part = slurm_info["partition"]
            nodes = slurm_info["nodes"]
            reason = slurm_info["reason"]
            elapsed = slurm_info["elapsed"]
            if st == "PD":
                lines.append(
                    f"SLURM diagnosis: job {jid} NEVER LAUNCHED — remained PENDING "
                    f"(state=PD) on partition '{part}' (reason: {reason})."
                )
                sinfo_cmd = ["sinfo", "-o", "%.12P %.6a %.10l %.5D %.8t %N"]
                if part:
                    sinfo_cmd[1:1] = ["-p", part]
                _, sinfo_out = _run_diag_cmd(sinfo_cmd, timeout=5)
                if sinfo_out:
                    lines.append("Partition sinfo:")
                    lines.append(sinfo_out)
                sq_cmd = [
                    "squeue", "-h", "-o",
                    "%.10i %.9P %.14j %.10u %.2t %.10M %.4D %R",
                ]
                if part:
                    sq_cmd[1:1] = ["-p", part]
                _, sq_out = _run_diag_cmd(sq_cmd, timeout=5)
                if sq_out:
                    lines.append("Partition squeue (first 15):")
                    lines.extend(sq_out.splitlines()[:15])
            elif st == "R":
                lines.append(
                    f"SLURM diagnosis: job {jid} IS RUNNING (state=R, elapsed={elapsed}) "
                    f"on node(s): {nodes or 'unknown'} (partition '{part}')."
                )
            else:
                lines.append(
                    f"SLURM diagnosis: job {jid} state={st} partition='{part}' "
                    f"elapsed={elapsed} nodes={nodes} reason={reason}."
                )
        else:
            user = os.environ.get("USER", "")
            lines.append(
                f"SLURM diagnosis: srun was active (job_name={slurm_job_name}), "
                "but no matching entry was found in squeue."
            )
            if user:
                _, sq_u = _run_diag_cmd(
                    [
                        "squeue", "-h", "-u", user, "-o",
                        "%.10i %.9P %.18j %.2t %.10M %.12N %R",
                    ],
                    timeout=5,
                )
                if sq_u:
                    lines.append(f"Current squeue for {user}:")
                    lines.extend(sq_u.splitlines()[:15])

    return lines, slurm_info


def _wait_for_proc(proc, grace_seconds, watch_pids=None):
    """Wait up to grace_seconds for proc to exit.

    If watch_pids is provided and all watched application PIDs exit before proc
    does, allow a short 2s drain for the launcher to flush pipes and exit.
    Returns proc's exit code or None if still running.
    """
    deadline = time.time() + grace_seconds
    drain_deadline = None
    while time.time() < deadline:
        step = min(0.5, max(0.05, deadline - time.time()))
        try:
            return proc.wait(timeout=step)
        except subprocess.TimeoutExpired:
            if watch_pids:
                any_alive = any(
                    _proc_state(p) not in (None, "Z") for p in watch_pids
                )
                if not any_alive:
                    if drain_deadline is None:
                        drain_deadline = min(deadline, time.time() + 2.0)
                    elif time.time() >= drain_deadline:
                        return proc.poll()
    return proc.poll()


def _signal_pids(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _signal_group_and_pids(pgid, pids, sig):
    """Send sig to the whole process group and individually to any tracked PIDs."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass
    _signal_pids(pids, sig)


def _wait_for_tree_exit(proc, grace_seconds, pgid, seen_pids):
    """Wait up to grace_seconds for both proc and all tracked/group PIDs to exit.

    Returns the list of still-live PIDs when the grace window expires (empty if clean).
    """
    deadline = time.time() + grace_seconds
    while True:
        if proc.poll() is None:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                proc.wait(timeout=min(0.1, remaining))
            except subprocess.TimeoutExpired:
                pass
        live = _live_tracked_pids(proc.pid, pgid, seen_pids)
        if proc.poll() is not None and not live:
            return []
        remaining = deadline - time.time()
        if remaining <= 0:
            return live
        if proc.poll() is not None:
            time.sleep(min(0.1, remaining))
    return _live_tracked_pids(proc.pid, pgid, seen_pids)


def _force_kill_remaining(proc, pgid, seen_pids, diag_lines, stage_label="Stage 3"):
    """Unconditionally SIGKILL any surviving process in proc's tree, group, or session."""
    surviving = _live_tracked_pids(proc.pid, pgid, seen_pids)
    if proc.poll() is None or surviving:
        diag_lines.append(
            f"{stage_label}: escalating to SIGKILL for remaining process(es) "
            f"{surviving} (pgid={pgid})..."
        )
        _signal_group_and_pids(pgid, surviving, signal.SIGKILL)
        leftover = _wait_for_tree_exit(proc, 5, pgid, seen_pids)
        if leftover:
            diag_lines.append(
                f"{stage_label}: WARNING — PID(s) {leftover} still present after SIGKILL "
                "(likely uninterruptible D-state)."
            )


def system(command, timeout=720, details=True, reportError=True, reportTime=True, warningCapture=None, reapStragglers=True):
    global _LAST_CMD_SLURM_QUEUE_TIMEOUT, _LAST_CMD_SLURM_QUEUE_REASON
    _LAST_CMD_SLURM_QUEUE_TIMEOUT = False
    _LAST_CMD_SLURM_QUEUE_REASON = ""
    detStart = ""
    detMid = ""
    detEnd = ""
    timeCmd = ""
    
    if details:
        detStart = "<details><summary>"
        detMid = "</summary>"
        detEnd = "</details>"
    if reportTime:
        timeCmd = " time "

    exec_command, slurm_job_name = _prepare_srun_command(command)
    custom_env = os.environ.copy()
    full_command = f"{spackEnv} {timeCmd} {exec_command}"
    
    print(detStart + "<b>" + html.escape(os.getcwd() + "> " + command) + "</b>" + detMid + "<pre>")
    sys.stdout.flush()
    
    # Launch process in its own session/group to prevent cross-contamination
    if warningCapture is not None:
        proc = subprocess.Popen(
            full_command,
            shell=True,
            executable="/bin/bash",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=custom_env,
            start_new_session=True
        )
        marker = warningCapture.get("marker", "")
        max_samples = warningCapture.get("max_samples", 5)
        expected_marker = warningCapture.get("expected_marker", "")
        capture_prefix = warningCapture.get("capture_prefix", "")
        need_scan = bool(marker or expected_marker or capture_prefix)

        def _process_line(ln):
            if marker and marker in ln:
                warningCapture["count"] = warningCapture.get("count", 0) + 1
                samples = warningCapture.setdefault("samples", [])
                if len(samples) < max_samples:
                    samples.append(ln.strip())
            if expected_marker and expected_marker in ln:
                warningCapture["expected_found"] = True
            if capture_prefix and capture_prefix in ln:
                warningCapture.setdefault("captured_lines", []).append(ln.strip())

        def _stream_and_scan(pipe):
            fd = pipe.fileno()
            buf = ""
            out_buf = getattr(sys.stdout, "buffer", None)
            try:
                while True:
                    chunk = os.read(fd, 8192)
                    if not chunk:
                        break
                    if out_buf is not None:
                        out_buf.write(chunk)
                        out_buf.flush()
                    else:
                        sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                        sys.stdout.flush()
                    if need_scan:
                        buf += chunk.decode("utf-8", errors="replace")
                        lines = buf.splitlines(keepends=True)
                        if lines and not lines[-1].endswith(("\n", "\r")):
                            buf = lines.pop()
                        else:
                            buf = ""
                        for ln in lines:
                            _process_line(ln)
                if need_scan and buf:
                    _process_line(buf)
            except OSError:
                pass

        reader_thread = threading.Thread(target=_stream_and_scan, args=(proc.stdout,), daemon=True)
        reader_thread.start()
    else:
        proc = subprocess.Popen(
            full_command, 
            shell=True,
            executable="/bin/bash",
            stdout=sys.stdout, 
            stderr=sys.stderr,
            env=custom_env,
            start_new_session=True 
        )
        reader_thread = None

    # start_new_session=True guarantees proc.pid is both the PGID and SID leader.
    pgid = proc.pid
    seen_pids = {}
    timed_out = False
    timeout_diag_lines = []
    timeout_label = "Application/Runtime Timeout"
    timeout_detail = ""
    straggler_diag_lines = []
    straggler_summary = ""
    try:
        retval = proc.wait(timeout=timeout if timeout > 0 else None)
        
    except subprocess.TimeoutExpired:
        timed_out = True
        descendant_pids = _all_descendant_pids(proc.pid)
        _record_pids(seen_pids, descendant_pids)
        for p, st in _session_or_group_pids(pgid):
            if p not in seen_pids:
                seen_pids[p] = st
            if p not in descendant_pids:
                descendant_pids.append(p)

        timeout_diag_lines, slurm_info = _capture_timeout_context(
            descendant_pids, slurm_job_name=slurm_job_name, command=command
        )
        timeout_diag_lines.append("=== Teardown ===")

        if slurm_info is not None and slurm_info["state"] == "PD":
            # Job never launched — sat in the SLURM queue for the full timeout.
            jid = slurm_info["job_id"]
            reason = slurm_info["reason"] or "Pending"
            _LAST_CMD_SLURM_QUEUE_TIMEOUT = True
            _LAST_CMD_SLURM_QUEUE_REASON = f"job {jid} pending: {reason}"
            timeout_label = f"SLURM Queue Timeout (job {jid} pending: {reason})"
            timeout_detail = f"in SLURM queue (job {jid} pending: {reason})"
            rc_c, out_c = _run_diag_cmd(["scancel", jid], timeout=5)
            timeout_diag_lines.append(
                f"Cancelled pending SLURM job {jid} (scancel rc={rc_c}"
                + (f": {out_c}" if out_c else "") + ")."
            )
            rem = _wait_for_tree_exit(proc, _TIMEOUT_STAGE2_GRACE, pgid, seen_pids)
            if proc.poll() is None or rem:
                timeout_diag_lines.append(
                    f"Escalating: SIGTERM to {rem} (pgid={pgid})"
                )
                _signal_group_and_pids(pgid, rem, signal.SIGTERM)
                _wait_for_tree_exit(proc, _TIMEOUT_STAGE2_GRACE, pgid, seen_pids)
            _force_kill_remaining(proc, pgid, seen_pids, timeout_diag_lines, stage_label="Escalating")

        elif slurm_info is not None and slurm_info["state"] == "R":
            # Running on remote compute node(s): deliver SIGQUIT via SLURM so
            # TAU's in-process signal handler fires on the remote ranks while
            # srun keeps stdout/stderr streaming.
            jid = slurm_info["job_id"]
            nodes = slurm_info["nodes"] or "unknown"
            timeout_label = f"SLURM Execution Timeout (job {jid} running on {nodes})"
            timeout_detail = f"while running on SLURM node(s) {nodes} (job {jid})"
            rc_q, out_q = _run_diag_cmd(["scancel", "--signal=QUIT", jid], timeout=5)
            timeout_diag_lines.append(
                f"Stage 1: sent SIGQUIT to running SLURM job {jid} via "
                f"'scancel --signal=QUIT' (rc={rc_q}"
                + (f": {out_q}" if out_q else "") + f"); waiting up to {_TIMEOUT_STAGE1_GRACE}s "
                "for remote TAU backtraces..."
            )
            if _wait_for_proc(proc, _TIMEOUT_STAGE1_GRACE) is None:
                rc_c, out_c = _run_diag_cmd(["scancel", jid], timeout=5)
                timeout_diag_lines.append(
                    f"Stage 2: job {jid} still active; running 'scancel {jid}' (rc={rc_c}"
                    + (f": {out_c}" if out_c else "") + ")."
                )
                _wait_for_tree_exit(proc, _TIMEOUT_STAGE2_GRACE, pgid, seen_pids)
            _force_kill_remaining(proc, pgid, seen_pids, timeout_diag_lines, stage_label="Stage 3")

        else:
            # Local execution (mpirun / sequential) or untrackable srun.
            app_pids = _select_app_pids(descendant_pids, proc.pid)
            if app_pids:
                timeout_diag_lines.append(
                    f"Stage 1: sending SIGQUIT to application PID(s) {app_pids} "
                    f"(leaving launcher alive up to {_TIMEOUT_STAGE1_GRACE}s for TAU backtraces)..."
                )
                _signal_pids(app_pids, signal.SIGQUIT)
                _wait_for_proc(proc, _TIMEOUT_STAGE1_GRACE, watch_pids=app_pids)

                surviving = [
                    p for p in app_pids
                    if _proc_state(p) not in (None, "Z", "D")
                ]
                if surviving:
                    timeout_diag_lines.append(
                        f"Stage 1b: application PID(s) {surviving} survived SIGQUIT; "
                        "attempting live gdb fallback..."
                    )
                    timeout_diag_lines.extend(_try_gdb_live_backtraces(surviving))
            else:
                timeout_diag_lines.append(
                    "Stage 1: no non-launcher application PIDs found in local process tree."
                )

            rem = _live_tracked_pids(proc.pid, pgid, seen_pids)
            if proc.poll() is None or rem:
                timeout_diag_lines.append(
                    f"Stage 2: sending SIGTERM to remaining process(es) {rem} (pgid={pgid})..."
                )
                _signal_group_and_pids(pgid, rem, signal.SIGTERM)
                _wait_for_tree_exit(proc, _TIMEOUT_STAGE2_GRACE, pgid, seen_pids)

            # Unconditionally reap any surviving grandchild/group member even if
            # the wrapper shell (proc) already exited on SIGTERM.
            _force_kill_remaining(proc, pgid, seen_pids, timeout_diag_lines, stage_label="Stage 3")

        # Always normalize timed-out commands to 124 so callers recognise timeout
        # even if a launcher exits 1 on SIGQUIT/scancel.
        retval = 124
    else:
        # Non-timeout exit: verify no straggler child outlived the command in its
        # session/process group.  For quiet utility calls (reportError=False),
        # use an O(1) killpg(pgid, 0) probe before scanning /proc.
        if reapStragglers:
            probe_needed = True
            if not reportError:
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    probe_needed = False
                except PermissionError:
                    pass
            if probe_needed:
                initial_stragglers = _session_or_group_pids(pgid)
                if initial_stragglers:
                    for p, st in initial_stragglers:
                        seen_pids[p] = st
                    stragglers = _wait_for_tree_exit(proc, _STRAGGLER_GRACE, pgid, seen_pids)
                    if stragglers:
                        straggler_summary = ", ".join(
                            f"{p} ({_proc_comm(p) or '?'})" for p in stragglers
                        )
                        pid_csv = ",".join(str(p) for p in stragglers)
                        rc_ps, ps_out = _run_diag_cmd(
                            [
                                "ps", "-o", "pid,ppid,pgid,sid,stat,etime,args",
                                "-p", pid_csv,
                            ],
                            timeout=5,
                        )
                        straggler_diag_lines.append(
                            f"Command exited (rc={retval}) but {len(stragglers)} process(es) "
                            f"remained alive in session/group {pgid} after {_STRAGGLER_GRACE:.1f}s:"
                        )
                        if rc_ps == 0 and ps_out:
                            straggler_diag_lines.append(ps_out)
                        else:
                            straggler_diag_lines.append(straggler_summary)
                        _force_kill_remaining(
                            proc, pgid, seen_pids, straggler_diag_lines,
                            stage_label="Straggler cleanup",
                        )

    if reader_thread is not None:
        reader_thread.join(timeout=5)
        try:
            proc.stdout.close()
        except Exception:
            pass
            
    print("</pre>" + detEnd)

    if timed_out and timeout_diag_lines:
        print(
            "<details open><summary><b>Timeout Diagnostics: "
            + html.escape(timeout_label)
            + "</b></summary><pre>\n"
            + html.escape("\n".join(timeout_diag_lines))
            + "\n</pre></details>"
        )
        sys.stdout.flush()

    if straggler_diag_lines:
        print(
            "<details open><summary><b>Straggler Process Cleanup</b></summary><pre>\n"
            + html.escape("\n".join(straggler_diag_lines))
            + "\n</pre></details>"
        )
        sys.stdout.flush()
    
    if reportError:
        if timed_out or retval == 124:
            if timeout_detail:
                error(f"{command} timed out {timeout_detail} ({timeout/60:.1f} minutes)!")
            else:
                error(f"{command} timed out ({timeout/60:.1f} minutes)!")
        elif retval != 0:
            if straggler_summary:
                error(
                    f"{command} failed! ({retval}) — also left straggler process(es) "
                    f"alive (killed): {straggler_summary}"
                )
            else:
                error(f"{command} failed! ({retval})")
        elif straggler_summary:
            error(
                f"{command} exited 0 but left straggler process(es) alive "
                f"(killed): {straggler_summary}"
            )
            
    return retval

# 3 minute system call (historically 2 minutes)
def system2Min(command, warningCapture=None):
    return system(command, 180, warningCapture=warningCapture)

# Quiet system call
def systemq(command):
    return system(command, 0, False, False, False)

# TODO: Must make ebs and tracing mutually exclusive
def getEnvString(config):
    envString = ''
    if not config.passEnv:
        return envString

    # Keep envVars and envVarsExport distinct:
    #   - envVars: static per-config defaults
    #   - envVarsExport: runtime-tracked vars set/unset during test execution
    # For launcher --env forwarding, include both with runtime values taking precedence.
    export_map = dict(getattr(config, 'envVars', {}))
    for x in config.envVarsExport:
        if x in os.environ:
            export_map[x] = os.environ[x]

    for key, value in export_map.items():
        envString += '\'' + str(key) + '=' + str(value) + '\'' + ':'
    return envString

def executeSequential(command, config, warningCapture=None, timeout=180):
    envString = getEnvString(config)
    if (envString):
        retval = system(config.seqBefore + " --env " +
                        envString + " " + command + " " + config.seqAfter,
                        timeout=timeout, warningCapture=warningCapture)
    else:
        retval = system(config.seqBefore + " " +
                        command + " " + config.seqAfter,
                        timeout=timeout, warningCapture=warningCapture)
    return retval

def executeMpi(command, config, warningCapture=None, timeout=180):
    envString = getEnvString(config)
    # systemq("env")
    if (envString):
        retval = system(config.mpiBefore + " --env " +
                        envString + " " + command + " " + config.mpiAfter,
                        timeout=timeout, warningCapture=warningCapture)
    else:
        retval = system(config.mpiBefore + " " +
                        command + " " + config.mpiAfter,
                        timeout=timeout, warningCapture=warningCapture)
    return retval

def chdir(directory):
    print("<b><pre>" + os.getcwd() + "> cd " + directory + "</pre></b>")
    if os.path.exists(directory) and os.path.isdir(directory):
        os.chdir(directory)
        return 0
    error(directory + " not found!")
    return -1

def prependVar(var, directory, config):
    print("<b><pre>" + os.getcwd() + "> " + var +
          "=" + directory + ":$" + var + "</pre></b>")
    env = os.getenv(var)
    config.envVarsExport.add(var)
    if env is not None:
        os.environ[var] = directory + os.pathsep + os.environ[var]
    else:
        os.environ[var] = directory

def prependPath(directory, config):
    print("<b><pre>" + os.getcwd() + "> PATH=" + directory + ":$PATH</pre></b>")
    config.envVarsExport.add("PATH")
    os.environ['PATH'] = directory + os.pathsep + os.environ['PATH']


def applyConfigEnvironment(config):
    """Apply static config.envVars once for the full regression run."""
    env_map = getattr(config, "envVars", {})
    if not env_map:
        return
    print("<details><summary><b>Applying config.envVars</b></summary>")
    for key, value in env_map.items():
        # Use setEnviron so values are visible in HTML and tracked for launcher forwarding.
        setEnviron(str(key), str(value), config)
    print("</details>")


def _get_tau_makefile_path():
    """Return the active TAU_MAKEFILE path when it is set and readable."""
    tau_makefile = os.environ.get(TAUMAKE, "")
    if tau_makefile == "":
        warning("Cannot resolve TAU makefile value: TAU_MAKEFILE is unset")
        return ""
    if not os.path.isfile(tau_makefile):
        warning("Cannot resolve TAU makefile value: missing TAU_MAKEFILE " + tau_makefile)
        return ""
    return tau_makefile


def _strip_makefile_inline_comment(text):
    """Strip inline comments from a makefile assignment value."""
    return re.sub(r'(?<!\\)#.*$', '', text).strip()


def _read_tau_makefile_value(var_name, tau_makefile):
    """Return the final assigned value for var_name from TAU_MAKEFILE.

    Supports '=', ':=', '?=' and '+=' operators and strips trailing comments
    like '#ENDIF##PROFILE#' from assignment values.
    """
    assign_re = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*([:+?]?=)\s*(.*?)\s*$')
    values = {}
    try:
        with open(tau_makefile, "r") as mf:
            for raw in mf:
                line = raw.rstrip('\n')
                if line.lstrip().startswith('#'):
                    continue
                m = assign_re.match(line)
                if not m:
                    continue
                name, op, rhs = m.group(1), m.group(2), _strip_makefile_inline_comment(m.group(3))
                if op == '+=':
                    old = values.get(name, "")
                    values[name] = (old + " " + rhs).strip() if old else rhs
                elif op == '?=':
                    if name not in values or values[name] == "":
                        values[name] = rhs
                else:
                    values[name] = rhs
    except Exception:
        return ""
    return values.get(var_name, "")


def _resolve_tau_python_bindings_dir():
    """Resolve <lib>/bindings-$TAU_CONFIG from the active TAU_MAKEFILE."""
    tau_makefile = _get_tau_makefile_path()
    if tau_makefile == "":
        return ""

    tau_config = _read_tau_makefile_value("TAU_CONFIG", tau_makefile)
    if tau_config == "":
        makefile_name = os.path.basename(tau_makefile)
        if makefile_name.startswith("Makefile.tau-"):
            tau_config = makefile_name[len("Makefile.tau-"):]

    if tau_config == "":
        warning("Cannot resolve TAU Python bindings: TAU_CONFIG not found in " + tau_makefile)
        return ""

    bindings_dir = os.path.join(os.path.dirname(tau_makefile), "bindings" + tau_config)
    if not os.path.isdir(bindings_dir):
        warning("Resolved TAU Python bindings directory does not exist: " + bindings_dir)
    return bindings_dir


def _resolve_tau_shared_dir(tau_makefile=None):
    """Resolve <lib>/shared<TAU_CONFIG> from the active TAU_MAKEFILE."""
    if not tau_makefile:
        tau_makefile = _get_tau_makefile_path()
    if tau_makefile == "":
        return ""

    tau_config = _read_tau_makefile_value("TAU_CONFIG", tau_makefile)
    if tau_config == "":
        makefile_name = os.path.basename(tau_makefile)
        if makefile_name.startswith("Makefile.tau"):
            tau_config = makefile_name[len("Makefile.tau"):]

    return os.path.join(os.path.dirname(tau_makefile), "shared" + tau_config)


def _resolve_dynamic_test_env_value(raw_val, tau_makefile):
    """Resolve special environment tokens used in TestApp.testEnv / TauEnv values.

    Supported formats:
      @@TAU_MAKEFILE:BINDINGS_DIR@@ -> <lib>/bindings-$TAU_CONFIG
      @@TAU_MAKEFILE:SHARED_DIR@@   -> <lib>/shared$TAU_CONFIG
      @@TAU_MAKEFILE:VARNAME@@      -> value of VARNAME in TAU_MAKEFILE
    """
    if raw_val.startswith(TAU_DYNAMIC_TOK_PREFIX) and raw_val.endswith(TAU_DYNAMIC_TOK_SUFFIX):
        var_name = raw_val[len(TAU_DYNAMIC_TOK_PREFIX):-len(TAU_DYNAMIC_TOK_SUFFIX)].strip()
        if var_name == "":
            warning("Ignoring empty TAU makefile token in testEnv")
            return ""
        if var_name == "BINDINGS_DIR":
            return _resolve_tau_python_bindings_dir()
        if var_name == "SHARED_DIR":
            return _resolve_tau_shared_dir(tau_makefile)
        resolved = _read_tau_makefile_value(var_name, tau_makefile)
        if resolved == "":
            warning("TAU makefile variable not found or empty: " + var_name)
        return resolved

    return raw_val


def _resolve_dynamic_env_dict(env_dict, tau_makefile):
    """Return a copy of env_dict with any @@TAU_MAKEFILE:...@@ tokens resolved."""
    if not env_dict or not tau_makefile:
        return dict(env_dict) if env_dict else {}
    out = {}
    for var, val in env_dict.items():
        sval = str(val)
        if sval.startswith(TAU_DYNAMIC_TOK_PREFIX) and sval.endswith(TAU_DYNAMIC_TOK_SUFFIX):
            rval = _resolve_dynamic_test_env_value(sval, tau_makefile)
            if rval == "":
                continue
            out[var] = rval
        else:
            out[var] = sval
    return out


def _resolve_test_dir(tauTest):
    """Return the absolute directory path for a TestApp based on its rootDir."""
    root_dir = getattr(tauTest, "rootDir", "examples")
    if root_dir == "examples":
        base = os.path.join(TAU_ROOT, "examples")
    elif root_dir == "tests/programs":
        base = os.path.join(TAU_ROOT, "tests", "programs")
    elif root_dir == "programs":
        base = os.path.join(TEST_ROOT, "programs")
    else:
        base = os.path.join(TAU_ROOT, root_dir)
    return os.path.join(base, tauTest.buildDir)


def resolveTestEnvironment(tauTest):
    """Return test-specific environment vars resolved for the current run context."""
    env_map = getattr(tauTest, "testEnv", {})
    if not env_map:
        return {}
    if not isinstance(env_map, dict):
        warning("Ignoring non-dict testEnv for test " + tauTest.buildDir)
        return {}

    tau_makefile = _get_tau_makefile_path()
    if tau_makefile == "":
        return {}

    resolved = {}
    for var, val in env_map.items():
        resolved_val = _resolve_dynamic_test_env_value(str(val), tau_makefile)
        if resolved_val == "":
            continue
        if var == "PYTHONPATH":
            existing = os.environ.get(var, "")
            resolved[var] = resolved_val + (os.pathsep + existing if existing else "")
        else:
            resolved[var] = resolved_val
    return resolved

def _collectBuildFailureDiagnostics(build_dir):
    """Capture lightweight host/kernel crash context when a TAU build fails.

    Only invoked on non-zero build exit (zero overhead on passing builds).
    """
    sections = []
    diag_cmds = [
        ("Host Load / Memory / Disk", "uptime; free -h 2>/dev/null || true; df -h . /tmp 2>/dev/null || true"),
        (
            "Recent Kernel Crash / OOM Lines (dmesg)",
            "dmesg -T 2>/dev/null | grep -i -E 'oom|killed process|segfault|general protection|traps:' | tail -n 10 || true",
        ),
        (
            "Recent systemd-coredump Entries (last 15m)",
            "command -v coredumpctl >/dev/null 2>&1 && coredumpctl list --no-pager --since '15 minutes ago' 2>/dev/null | tail -n 6 || true",
        ),
    ]
    for title, cmd in diag_cmds:
        try:
            proc = subprocess.run(
                ["bash", "-c", cmd],
                cwd=build_dir if os.path.isdir(build_dir) else None,
                capture_output=True,
                text=True,
                timeout=10,
                errors="replace",
            )
            body = (proc.stdout or "").strip()
            if body:
                sections.append(f"=== {title} ===\n{body}")
        except Exception:
            continue
    if sections:
        print(
            "<details><summary><b>Build Failure Diagnostics</b></summary><pre>\n"
            + html.escape("\n\n".join(sections))
            + "\n</pre></details>",
            flush=True,
        )


def buildTAU(config, options):
    output("Building TAU with " + options)
    cdres=chdir(TAU_ROOT)
    if cdres != 0:
        error("TAU_ROOT not found! Aborting!")
        return cdres
    # " " + "-DEBUGPROF" + " " + \ -DDEBUG_LOCK_PROBLEMS \ -DTAU_USE_FAST_THREADID
    retval = system("./configure " + config.baseConfig + " " +
                    config.f90 + " " + options + config.useropt, timeout=1200)
    if retval != 0:
        #error("Error: failed to configure!")
        return retval
    retval = system(config.tauMake + " clean install" + config.makeExtra)
    if retval != 0:
        _collectBuildFailureDiagnostics(TAU_ROOT)
    #system("rm ./"+config.arch+"/lib/libTAU.so")
    #if retval != 0:
        #error("Error: failed to build TAU!")
    return retval


_SKIPPED_TESTS = []


def _test_label(test):
    """Return a human-readable label for a TestApp (name, plus buildDir if distinct)."""
    tname = getattr(test, "name", "") or test.buildDir
    if tname != test.buildDir:
        return f"{tname} ({test.buildDir})"
    return tname


def _test_matches_any(test, selectors):
    """Return True if any selector matches test.name or test.buildDir."""
    if not selectors:
        return False
    tname = getattr(test, "name", test.buildDir)
    return (tname in selectors) or (test.buildDir in selectors)


def _lookup_skip_reason(test, skip_map):
    """Return the skip reason for test from a {name_or_buildDir: reason} dict, or None."""
    if not skip_map:
        return None
    tname = getattr(test, "name", test.buildDir)
    if tname in skip_map:
        return skip_map[tname] or "disabled in config.skip_tests"
    if test.buildDir in skip_map:
        return skip_map[test.buildDir] or "disabled in config.skip_tests"
    return None


def _record_skip(tau_config_label, test, reason, sink=None):
    """Record a skipped test for the end-of-run Skipped Tests Summary table."""
    target = _SKIPPED_TESTS if sink is None else sink
    tname = getattr(test, "name", "") or test.buildDir
    target.append((tau_config_label, tname, test.buildDir, reason))


def format_skipped_tests_html(skipped):
    """Render an HTML summary table of all skipped tests and their reasons."""
    if not skipped:
        return ""
    rows = []
    for conf_label, tname, bdir, reason in skipped:
        test_disp = f"{tname} ({bdir})" if tname != bdir else tname
        rows.append(
            "<tr>"
            f"<td style='padding:4px 10px;border:1px solid #333'>{html.escape(str(conf_label))}</td>"
            f"<td style='padding:4px 10px;border:1px solid #333'>{html.escape(str(test_disp))}</td>"
            f"<td style='padding:4px 10px;border:1px solid #333'>{html.escape(str(reason))}</td>"
            "</tr>"
        )
    return (
        "<table style='border-collapse:collapse;margin:8px 0;font-size:0.95em'>"
        "<thead><tr>"
        "<th style='padding:4px 10px;border:1px solid #444;text-align:left'>TAU Config</th>"
        "<th style='padding:4px 10px;border:1px solid #444;text-align:left'>Test</th>"
        "<th style='padding:4px 10px;border:1px solid #444;text-align:left'>Reason</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def filter_buildapps(buildapps, test_names, skip_tests=None,
                     config_skip_tests=None, record_skips=None):
    """Filter buildapps by include list (--tests), config.skip_tests, and --skip-tests.

    Selectors match either TestApp.name (e.g. 'io_mem_check_serial', 'mm_serial')
    or TestApp.buildDir (e.g. 'io_mem_check', 'mm').

    Precedence:
      1. test_names (--tests): if non-empty, keep only matching tests.
      2. config_skip_tests (config.skip_tests): skip matching tests unless
         explicitly requested via test_names (in which case a note is logged).
      3. skip_tests (--skip-tests): always skip matching tests (even if matched
         by test_names, e.g. '--tests mm --skip-tests mm_serial').

    TAUConfigurations with no surviving tests are dropped entirely so unused
    TAU builds are skipped.  Passing no filters returns buildapps unchanged.
    """
    include_set = set(test_names) if test_names else set()
    cli_skip_set = set(skip_tests) if skip_tests else set()
    cfg_skip_map = dict(config_skip_tests) if config_skip_tests else {}

    if not include_set and not cli_skip_set and not cfg_skip_map:
        return buildapps

    result = []
    for tauconf in buildapps:
        kept = []
        for t in tauconf.tests:
            if include_set and not _test_matches_any(t, include_set):
                continue
            if _test_matches_any(t, cli_skip_set):
                reason = "skipped via --skip-tests"
                output(f"Skipping {_test_label(t)} in {tauconf.execArgs} ({reason})")
                if record_skips is not None:
                    _record_skip(tauconf.execArgs, t, reason, sink=record_skips)
                continue
            cfg_reason = _lookup_skip_reason(t, cfg_skip_map)
            if cfg_reason is not None:
                if include_set:
                    output(
                        f"NOTE: running {_test_label(t)} in {tauconf.execArgs} despite "
                        f"config.skip_tests ({cfg_reason}) because it was explicitly "
                        f"requested via --tests."
                    )
                else:
                    reason = f"config.skip_tests: {cfg_reason}"
                    output(f"Skipping {_test_label(t)} in {tauconf.execArgs} ({reason})")
                    if record_skips is not None:
                        _record_skip(tauconf.execArgs, t, reason, sink=record_skips)
                    continue
            kept.append(t)
        tauconf.tests = kept
        if tauconf.tests:
            result.append(tauconf)
    return result


def skip_mpi_tests(buildapps, reason, record_skips=None):
    """Remove all MPI tests (and MPI-only TAUConfigurations) from buildapps.

    Records every skipped test in record_skips (using its canonical name) so it
    appears in the Skipped Tests Summary table while allowing non-MPI tests to
    build and run normally.
    """
    result = []
    for tauconf in buildapps:
        is_mpi_conf = (mpi in tauconf.arguments)
        kept = []
        for t in tauconf.tests:
            if is_mpi_conf or getattr(t, "useMPI", False):
                output(f"Skipping {_test_label(t)} in {tauconf.execArgs} ({reason})")
                if record_skips is not None:
                    _record_skip(tauconf.execArgs, t, reason, sink=record_skips)
            else:
                kept.append(t)
        tauconf.tests = kept
        if tauconf.tests:
            result.append(tauconf)
    return result


def batchBuildTAU(config, testmap):
    pdt_dir = os.path.join(TAU_ROOT, "..", "pdtoolkit")
    pdt_no_build = os.path.join(pdt_dir, "no-build")
    pdt_lib = os.path.join(pdt_dir, config.arch, "lib", "libpdb.a")
    if config.build_pdt == True and (
        not os.path.isfile(pdt_no_build) or not os.path.isfile(pdt_lib)
    ):
        output("Building pdtoolkit")
        cdres = chdir(TAU_ROOT+"/../pdtoolkit")
        if(cdres != 0):
            error("PDT directory not found! Skipping all TAU builds!")
            return testmap
        retval = system("./configure "+config.pdt_config, timeout=1200)
        if retval != 0:
            error("Error: failed to configure PDT! Skipping all TAU builds!")
            return testmap
        retval = system(config.tauMake)
        if retval != 0:
            error("Error: failed to make PDT! Skipping all TAU builds!")
            return testmap
        retval = system(config.tauMake+" install")
        if retval != 0:
            error("Error: failed to install PDT! Skipping all TAU builds!")
            return testmap

    outputHeader("Building TAU")
    baseOptionsNoPdt = ""

    pdtOption = ""
    if(config.pdt != ""):
        if(config.pdt == "-pdt=${TAU_ROOT}/../pdtoolkit"): 
            config.pdt="-pdt="+TAU_ROOT+"/../pdtoolkit"
        pdtOption = " " + config.pdt + " "
    if(config.papi != ""):
        baseOptionsNoPdt += " " + config.papi + " "
    if(config.otf2 != ""):
        baseOptionsNoPdt += " " + config.otf2 + " "
    if(config.libunwind != ""):
        baseOptionsNoPdt += " " + config.libunwind + " "
    baseOptionsNoPdt += " -iowrapper"
    if(config.perfetto):
        baseOptionsNoPdt += " -perfetto"
    if(config.arch != "sunx86_64" and config.name != "aix32" and config.name != "aix64" and config.downloadBFD == True):
        baseOptionsNoPdt += " -bfd=download"
    baseOptions = pdtOption + baseOptionsNoPdt

    if(config.cleanBFD):
        config.purge()
        cdres = chdir(TAU_ROOT)
        if cdres != 0:
            error("TAU_ROOT not found! Aborting!")
            return testmap
        retval = system("bash -c \"CC=gcc ./configure -bfd=download -cc=gcc\"")
        if retval != 0:
            error("Error: cleanBFD configure failed! Skipping all TAU builds!")
            return testmap
        config.prepare()

    for tauconf in testmap:
        options = baseOptionsNoPdt if (no_pdt in tauconf.arguments) else baseOptions
        if(mpi in tauconf.arguments and config.mpi != ""):
            options += " " + config.mpi
        if(opari in tauconf.arguments):
            if(config.useOpari == False):
                continue
            options += " " + config.opari
        else:
            if(openmp in tauconf.arguments):
                options += " -openmp -ompt=download"

        if(cuda in tauconf.arguments):
            #            print cuda in tauconf.arguments
            #            print config.cuda != ""
            #            print cuda in tauconf.arguments and config.cuda != ""
            if(config.cuda == ""):
                continue
            options += " " + config.cuda
        if(rocm in tauconf.arguments):
            if(config.rocm == ""):
                continue
            options+= " " + config.rocm
        
        if("level_zero" in tauconf.arguments):
            if(config.level_zero == ""):
                continue
            options += " " + config.level_zero
            if(config.opencl != ""):
                options += " " + config.opencl

        if(phase in tauconf.arguments):
            options += " -PROFILEPHASE"

        if(pthread in tauconf.arguments or (mpi in tauconf.arguments and (not openmp in tauconf.arguments and not opari in tauconf.arguments))):
            options += " -pthread"

        if(vtf in tauconf.arguments):
            options += " -vtf=" + TEST_ROOT + "/vtf3/binaries"

        if(scorep in tauconf.arguments):
            options += " " + config.scorep
        
        if(python in tauconf.arguments and config.python != ""):
            options += " " + config.python

        if(dyninst in tauconf.arguments):
            if(not getattr(config, "use_dyninst", False) or getattr(config, "dyninst", "") == ""):
                continue
            options += " " + config.dyninst

        result = buildTAU(config, options)
        if(result == 0):
            f = open(TAU_ROOT + "/.active_stub", "r")
            stub = f.readline().rstrip()
            f.close()
            tauconf.stub = stub
    outputHeader("TAU Building Complete")
    return testmap

# def checkSILCDump(config, testName):

def _report_check_result(ok, summary, failures, warnings, testName):
    """Emit structured output/warning/error lines from a correctness_checks validator."""
    for w in warnings:
        warning(f"{html.escape(w)} ({testName})")
    for f in failures:
        error(f"{html.escape(f)} ({testName})")
    if ok and summary:
        output(f"{html.escape(summary)} ({testName})")


def _find_otf2_print(config=None):
    """Locate TAU's otf2-print binary (via TAU_MAKEFILE, TAU_ROOT, or PATH)."""
    tau_mk = _get_tau_makefile_path()
    cache_key = (tau_mk or "", TAU_ROOT or "", getattr(config, "arch", "") if config else "")
    if cache_key in _OTF2_PRINT_CACHE:
        return _OTF2_PRINT_CACHE[cache_key]

    found = ""
    if tau_mk:
        for var in ("OTFINC", "OTFLIB"):
            val = _read_tau_makefile_value(var, tau_mk)
            if val:
                cand = os.path.normpath(os.path.join(val, "..", "bin", "otf2-print"))
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    found = cand
                    break

    if not found and TAU_ROOT and config is not None:
        arch_dir = os.path.join(TAU_ROOT, getattr(config, "arch", ""))
        for cand in sorted(glob.glob(os.path.join(arch_dir, "otf2-*", "bin", "otf2-print"))):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                found = cand
                break

    if not found:
        rc, out, to = _run_check_cmd("command -v otf2-print", timeout=15, summary_label="Probe otf2-print")
        if not to and rc == 0 and out.strip():
            found = out.strip().splitlines()[0].strip()

    _OTF2_PRINT_CACHE[cache_key] = found
    return found


def _probe_papi_fp_preset(config):
    """Return 'PAPI_DP_OPS' or 'PAPI_FP_OPS' if available on host, else ''."""
    papi_opt = getattr(config, "papi", "") or ""
    if not papi_opt:
        return ""
    if papi_opt in _PAPI_FP_PRESET_CACHE:
        return _PAPI_FP_PRESET_CACHE[papi_opt]

    papi_dir = ""
    if papi_opt.startswith("-papi="):
        papi_dir = papi_opt[len("-papi="):].strip()
    elif os.path.isdir(papi_opt.strip()):
        papi_dir = papi_opt.strip()

    avail_bin = ""
    if papi_dir:
        cand = os.path.join(papi_dir, "bin", "papi_avail")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            avail_bin = cand
    if not avail_bin:
        avail_bin = "papi_avail"

    rc, out, to = _run_check_cmd(
        f'"{avail_bin}" 2>/dev/null || true',
        timeout=20,
        summary_label="Probe PAPI FP presets",
    )
    chosen = ""
    if not to and rc == 0 and out:
        avail_map = {}
        for line in out.splitlines():
            m = re.match(r"^\s*(PAPI_(?:DP|FP)_OPS)\s+0x[0-9a-fA-F]+\s+(Yes|No)\b", line)
            if m:
                avail_map[m.group(1)] = (m.group(2) == "Yes")
        if avail_map.get("PAPI_DP_OPS"):
            chosen = "PAPI_DP_OPS"
        elif avail_map.get("PAPI_FP_OPS"):
            chosen = "PAPI_FP_OPS"

    _PAPI_FP_PRESET_CACHE[papi_opt] = chosen
    return chosen


def _compiler_supports_gnu_exclude(tau_stub):
    """Return True if CompInst on this stub uses GCC's -finstrument-functions-exclude-function-list."""
    if not tau_stub:
        return False
    compinst_opt = _read_tau_makefile_value("TAU_COMPINST_OPTION", tau_stub) or ""
    tau_cc = _read_tau_makefile_value("TAU_CC", tau_stub) or ""
    if "finstrument-functions" not in compinst_opt:
        return False
    if "finstrument-functions-after-inlining" in compinst_opt:
        return False
    cc_base = os.path.basename(tau_cc.split()[0]) if tau_cc.split() else ""
    if any(tok in cc_base.lower() for tok in ("clang", "icx", "nvc", "pgcc")):
        return False
    return True


def checkTraces(config, testName, expect_mpi=False, expected_funcs=None):
    traceFormat = os.environ.get("TAU_TRACE_FORMAT", "").upper()
    res = 0

    if traceFormat == "OTF2":
        output("Checking OTF2 Trace Output")
        missing = []
        empty = []
        for fname in ["traces.def", "traces.otf2"]:
            if not os.path.exists(fname):
                missing.append(fname)
            elif os.path.getsize(fname) == 0:
                empty.append(fname)
        if not os.path.isdir("traces"):
            missing.append("traces/")
        if missing:
            error("OTF2 trace files not created: " + ", ".join(missing))
            res = 1
        if empty:
            error("OTF2 trace files are empty: " + ", ".join(empty))
            res = 1
        if res == 0:
            otf2_bin = _find_otf2_print(config)
            ok, summary, failures, warns = correctness_checks.validate_otf2_trace(
                otf2_bin,
                trace_path="traces.otf2",
                expect_mpi=expect_mpi,
                expected_funcs=expected_funcs,
                shell_prefix=spackEnv,
            )
            _report_check_result(ok, summary, failures, warns, testName)
            if not ok:
                res = 1
        systemq("rm -f traces.def traces.otf2")
        systemq("rm -rf traces")

    elif traceFormat == "PERFETTO":
        output("Checking Perfetto Trace Output")
        if not os.path.exists("tau.perfetto.gz"):
            error("tau.perfetto.gz not created")
            res = 1
        elif os.path.getsize("tau.perfetto.gz") == 0:
            error("tau.perfetto.gz is empty")
            res = 1
        else:
            ok, summary, failures, warns = correctness_checks.validate_perfetto_trace(
                "tau.perfetto.gz",
                expect_mpi=expect_mpi,
                expected_funcs=expected_funcs,
            )
            _report_check_result(ok, summary, failures, warns, testName)
            if not ok:
                res = 1
        systemq("rm -f tau.perfetto.gz")

    else:
        output("Checking Default (TRC/EDF) Trace Output")
        res = system2Min("tau_treemerge.pl")  # tau_multimerge
        if res != 0:
            return res
        res = system2Min("tau_convert -dump tau.trc tau.edf > " +
                         config.name + testName + ".dump")
        # This needs to remain a warning until the TRACE/IO bug is fixed
        for fname in ["tau.trc", "tau.edf"]:
            if not os.path.exists(fname):
                error("failed to create " + fname)
                res = 1
            elif os.path.getsize(fname) == 0:
                error(fname + " is empty")
                res = 1
        systemq("rm -f *.vpt.gz *.trc *.edf *.dump")

    return res

def checkParaProfDump(config, testName, testType):
    output("Checking paraprof --pack/--dump")
    res = 0
    if os.path.exists("profile.0.0.0") == False:
        dirs = glob.glob("MULTI_*")
        if len(dirs) == 0:
            error("No Profiles!")
        else:
            res = checkMultiParaProfDump(config, testName, testType)
        return res
    system("pprof > \"" + config.name + "." + testName + ".pprof\"")

    now = datetime.datetime.now()
    filename = config.name + "." + testName + \
        "." + now.strftime("%F_%s") + ".ppk"

    res = system("paraprof --pack " + filename)

    loadProfilesToDatabase(config, testName, testType, filename, now)

    systemq("rm -f profile.*")
    system("paraprof --dump " + filename)
    system("pprof > \"" + config.name + "." + testName + ".ppk.pprof\"")
    retval = systemq("diff -s -w \"" + config.name + "." + testName +
                     ".pprof\" \"" + config.name + "." + testName + ".ppk.pprof\"")
    if retval != 0:
        warning("Error: pack->dump differs from original!")
        res = 1
    else:
        output("pack->dump matches original, ok!")
    systemq("rm -f profile.*")
    systemq("rm -f *.ppk")
    systemq("rm -f *.pprof")
    systemq("rm -f tauprofile.xml")
    return res
#    system("scp " + config.name + ".* proton:/tmp/testtau_results")

def checkMultiParaProfDump(config, testName, testType):
    output("Checking multi paraprof --pack/--dump")

    res = 0
    dirs = glob.glob("MULTI_*")
    for directory in dirs:
        cdres = chdir(directory)
        if(cdres != 0):
            error("Directory not found! Aborting!")
            return cdres
        shortname = "../" + config.name + "." + directory + "." + testName
        system("pprof > \"" + shortname + ".pprof\"")
        chdir("..")

    now = datetime.datetime.now()
    filename = config.name + "." + testName + \
        "." + now.strftime("%F_%s") + ".ppk"
    system("paraprof --pack " + filename)

    retval = loadProfilesToDatabase(config, testName, testType, filename, now)
    if retval != 0:
        res = 1
        warning("Error loading profile to database")
    systemq("rm -rf MULTI_*")
    system("paraprof --dump " + filename)

    for directory in dirs:
        cdres = chdir(directory)
        if(cdres != 0):
            error("Directory not found! Aborting!")
            return cdres
        shortname = "../" + config.name + "." + directory + "." + testName
        system("pprof > \"" + shortname + ".ppk.pprof\"")
        retval = systemq("diff -s -w \"" + shortname +
                         ".pprof\" \"" + shortname + ".ppk.pprof\"")
        if retval != 0:
            res = 1
            warning("Error: pack->dump differs from original!")
        else:
            output("pack->dump matches original, ok!")
        chdir("..")
    systemq("rm -rf MULTI_*")
    return res
#    system("scp " + config.name + ".* proton:/tmp/testtau_results")

# def compareProfiles(testName):
#        # now check the function names
#        output("Checking output correctness")
#        #system("pprof -l > functionnames")
#        retval = profile_diff.compare_profdirs(".", TEST_ROOT + "/data/"+selectedConfig+"/"+testName,True)
#        #system("diff -s -w functionnames " + TEST_ROOT + "/data/opari/construct-functionnames")
#        if retval == 0:
#            output("function names matched, ok!")
#        elif retval == 1:
#            warning("Warning: High performance variance!")
#        else:
#            error("Error: invalid profile output")

# ---------------------------------------------------------------------------
# Profile caching and comparison helpers
# ---------------------------------------------------------------------------

def _get_tau_diff():
    """Lazily import the tau_diff module from TAU_ROOT/tools/src/."""
    global _tau_diff_module
    if _tau_diff_module is not None:
        return _tau_diff_module
    tau_diff_src = os.path.join(TAU_ROOT, "tools", "src")
    if tau_diff_src not in sys.path:
        sys.path.insert(0, tau_diff_src)
    try:
        import tau_diff
        _tau_diff_module = tau_diff
    except ImportError:
        warning("Could not import tau_diff from " + tau_diff_src)
    return _tau_diff_module


def _profile_cache_dir():
    """Return a reboot-safe, config-isolated profile-baseline cache directory.

    Stored under $HOME/TAU_REGRESSION/profile_cache-<config> so baselines survive
    remote /tmp reboots and never collide across platforms sharing NFS.
    """
    cfg_tag = globals().get("selectedConfig", "") or "default"
    home_dir = os.path.expanduser("~")
    if home_dir and os.path.isdir(home_dir) and os.access(home_dir, os.W_OK):
        return os.path.join(home_dir, "TAU_REGRESSION", f"profile_cache-{cfg_tag}")
    return os.path.join(TEST_ROOT, "profile_cache")


def _safe_cache_subdir(testName):
    """Return a filesystem-safe directory name derived from testName."""
    return testName.replace('/', '-').replace(' ', '_')


def saveProfilesToCache(testName, hadNewErrors):
    """Copy current profile.*.*.* files to the persistent cache.

    Skips the update when hadNewErrors is True (and TAU_UPDATE_BASELINE is not
    set) so that broken runs do not overwrite a good baseline.
    Returns the cache subdirectory path whether or not it was updated.
    """
    safe = _safe_cache_subdir(testName)
    cache_dir = os.path.join(_profile_cache_dir(), safe)

    profiles = sorted(glob.glob("profile.*.*.*"))
    if not profiles:
        for md in sorted(glob.glob("MULTI_*")):
            profiles = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
            if profiles:
                break

    if not profiles:
        return cache_dir

    if hadNewErrors and not _FORCE_UPDATE_BASELINE:
        output("Skipping profile cache update — errors present "
               "(set TAU_UPDATE_BASELINE=1 to force)")
        return cache_dir

    print("<details><summary><b>Saving profile baseline to cache</b></summary><pre>")
    try:
        os.makedirs(cache_dir, exist_ok=True)
        for pf in profiles:
            dest = os.path.join(cache_dir, os.path.basename(pf))
            shutil.copy2(pf, dest)
            print(html.escape("  saved: " + dest))
    except Exception as e:
        print(html.escape("Warning: could not save profile cache: " + str(e)))
    print("</pre></details>")
    return cache_dir


def _is_stochastic_event(func_name):
    """Return True for EBS [SAMPLE] and [CONTEXT] entries.

    These come from TAU's event-based sampling (EBS) and have inherently
    non-deterministic call counts between runs and instrumentation methods;
    they must not be used for zero-tolerance call-count comparisons.
    """
    s = func_name.strip().strip('"')
    return '[SAMPLE]' in s or '[CONTEXT]' in s


# C library I/O / memory / socket functions intercepted by tau_exec -io/-memory.
# TAU's own profile-write code uses these internally, so their call counts are
# non-deterministic (they vary by ±1–4 between runs and between PDT/CompInst).
# These should not trigger call-count hard errors.
_IO_WRAPPER_NAMES = frozenset({
    'write', 'read', 'open', 'close', 'unlink', 'rename', 'stat', 'fstat', 'lstat',
    'fopen', 'fclose', 'fread', 'fwrite', 'fscanf', 'fprintf', 'fflush',
    'ftell', 'fseek', 'rewind',
    'bind', 'connect', 'accept', 'socket', 'send', 'recv',
    'sendto', 'recvfrom', 'getsockname', 'getpeername', 'setsockopt', 'getsockopt',
    'malloc', 'free', 'calloc', 'realloc', 'posix_memalign',
})


def _is_io_wrapper_call(func_name):
    """Return True if func_name is a tau_exec I/O/memory wrapper function,
    or a system library function from an assembly source file.

    tau_exec I/O/memory wrappers have no source-location annotation (no '[{file}]')
    because they are intercepted at the binary level, not instrumented by PDT or
    CompInst.  Their call counts are non-deterministic due to TAU's own profile-
    writing I/O.

    Assembly-source functions (e.g. __tls_get_addr from glibc) are instrumented
    by PDT when debug info is available, but are absent from CompInst profiles.
    Their call counts differ non-deterministically between PDT and CompInst because
    PDT changes the startup code path that triggers TLS initialisation.
    """
    # Assembly source files (.S / .s) — glibc internals like __tls_get_addr.
    if '.S}' in func_name or '.s}' in func_name:
        return True
    # Extract the leaf function from a callpath (part after the last '=>').
    # e.g. "[PTHREAD] pmix_show_help_yylex [{.so} {0,0}] => read()  " has leaf
    # "read()  " even though the parent is source-annotated.
    leaf = func_name.strip('"').split('=>')[-1].strip()
    # If the leaf itself has a source annotation it is PDT/CompInst instrumented
    # code — deterministic, not an I/O wrapper.
    if '[{' in leaf:
        return False
    # Strip parentheses to get the bare function name.
    bare = leaf.strip().rstrip(')').rstrip('(').strip()
    return bare in _IO_WRAPPER_NAMES


def _trim_results_for_display(results, suppress_unique=True, suppress_stochastic=True):
    """Return a filtered, capped copy of compare_profiles results for HTML display.

    suppress_unique: drop "Unique to Profile X" entries (all v1=0 or all v2=0).
        For cross-run comparison these are already caught by the call-count check.
        For cross-builder comparison they are expected due to naming differences.
    suppress_stochastic: drop [SAMPLE]/[CONTEXT] EBS entries; their timing and
        call counts vary non-deterministically between runs and methods.
    Output is hard-capped at _MAX_DIFF_DISPLAY entries; further entries are
    counted and reported as a single suppression notice.
    Returns (trimmed_results_dict, suppressed_count).
    """
    funcs = results['functions']
    if suppress_stochastic:
        funcs = [f for f in funcs if not _is_stochastic_event(f['name'])]
    if suppress_unique:
        funcs = [f for f in funcs
                 if not (all(m['v1'] == 0 for m in f['metrics'].values())
                         or all(m['v2'] == 0 for m in f['metrics'].values()))]
    suppressed = max(0, len(funcs) - _MAX_DIFF_DISPLAY)

    # Filter user_events: TAU stores per-run metadata (PIDs, timestamps, CPU MHz)
    # as uniquely-keyed user events.  Every comparison produces a flood of
    # "pid | 1234567" (Removed) / "pid | 1234568" (New) entries that are always
    # unique between any two profiles and convey no regression signal.
    user_events = results.get('user_events', [])
    if suppress_unique and user_events:
        user_events = [e for e in user_events
                       if not (all(m['v1'] == 0 for m in e['metrics'].values())
                               or all(m['v2'] == 0 for m in e['metrics'].values()))]
    # Filter sysfs hardware metrics: TAU with -iowrapper/-syscall records PCI/NUMA
    # bandwidth and device info by reading sysfs files, storing them as user events
    # named e.g. "Read Bandwidth (MB/s) <file=/sys/bus/pci/devices/...>".
    # On machines with many PCI devices (e.g. ROCm systems) there can be hundreds
    # of entries per comparison, all changing with machine load.  They carry no
    # meaningful regression signal.
    user_events = [e for e in user_events if '<file=' not in e['name']]

    # Clear metadata: CPU MHz, timestamps, PIDs etc. always differ between any
    # two profiles and are not useful regression signal.
    return dict(results,
                functions=funcs[:_MAX_DIFF_DISPLAY],
                user_events=user_events,
                metadata=[]), suppressed


def compareToBaseline(testName):
    """Compare current profile files against the cached baseline from a prior run.

    Call-count differences trigger a hard error (zero tolerance), excluding
    stochastic EBS [SAMPLE]/[CONTEXT] entries.
    Timing differences beyond _TIMING_THRESHOLD trigger a soft warning.
    """
    safe = _safe_cache_subdir(testName)
    cache_dir = os.path.join(_profile_cache_dir(), safe)

    cached = sorted(glob.glob(os.path.join(cache_dir, "profile.*.*.*")))
    if not cached:
        return  # No baseline yet — first run for this test combination.

    current = sorted(glob.glob("profile.*.*.*"))
    if not current:
        for md in sorted(glob.glob("MULTI_*")):
            current = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
            if current:
                break
    if not current:
        return

    tau_diff = _get_tau_diff()
    if tau_diff is None:
        return

    cached_map = {os.path.basename(f): f for f in cached}
    current_map = {os.path.basename(f): f for f in current}
    common = sorted(set(cached_map) & set(current_map))
    if not common:
        warning("No matching profile filenames between baseline and current run")
        return

    output("Comparing profiles to baseline (timing threshold: "
           + str(_TIMING_THRESHOLD) + "%)")
    call_count_issues = []
    timing_diffs = []

    print("<details><summary><b>Cross-run profile comparison</b></summary><pre>")
    for fname in common:
        try:
            p_old = tau_diff.TauProfile(cached_map[fname])
            p_new = tau_diff.TauProfile(current_map[fname])
        except Exception as e:
            print(html.escape("  Could not parse " + fname + ": " + str(e)))
            continue

        # Zero tolerance: call counts must be identical between runs.
        # Skip [SAMPLE]/[CONTEXT] (non-deterministic EBS), tau_exec I/O
        # wrappers (TAU's own profile-write I/O makes these non-deterministic),
        # OpenMP_Task entries whose call counts are non-deterministic due to
        # work-stealing (tasks may execute on any thread in any order), and
        # [SUMMARY] thread-aggregate entries (non-deterministic with EBS/dynamic
        # OpenMP scheduling).
        for func_name in set(p_old.functions) & set(p_new.functions):
            if (_is_stochastic_event(func_name)
                    or _is_io_wrapper_call(func_name)
                    or 'OpenMP_Task' in func_name
                    or '[SUMMARY]' in func_name):
                continue
            old_calls = p_old.functions[func_name].get("Calls", None)
            new_calls = p_new.functions[func_name].get("Calls", None)
            if (old_calls is not None and new_calls is not None
                    and old_calls != new_calls
                    # Allow ±1 absolute tolerance for small-count measurement
                    # noise (e.g. functions called 10-20 times where one call
                    # lands on a TAU init/finalize boundary differently between
                    # PDT and CompInst instrumentation).
                    and not (abs(old_calls - new_calls) == 1
                             and min(old_calls, new_calls) >= 5)):
                call_count_issues.append(
                    html.escape(func_name.strip('"'))
                    + " (" + str(old_calls) + "->" + str(new_calls) + ")")

        # Soft threshold: timing differences.
        # Trim stochastic/unique entries and cap to _MAX_DIFF_DISPLAY lines.
        results = tau_diff.compare_profiles(p_old, p_new, _TIMING_THRESHOLD, "Incl")
        display_results, suppressed = _trim_results_for_display(results)
        if display_results['functions'] or display_results['user_events']:
            timing_diffs.append(fname)
            print(html.escape(tau_diff.generate_report_string(
                p_old, p_new, display_results, _TIMING_THRESHOLD, "Incl")))
            if suppressed:
                print(html.escape(
                    "  ... " + str(suppressed) + " additional entries suppressed"
                    " (export TAU_DIFF_MAX_DISPLAY=N to show more)"))
    print("</pre></details>")

    if call_count_issues:
        error("Call count changes vs baseline (instrumentation bug?): "
              + "; ".join(call_count_issues[:5]))
    elif timing_diffs:
        warning("Timing differs from baseline by >" + str(_TIMING_THRESHOLD)
                + "% — possible overhead regression in: "
                + ", ".join(timing_diffs))
    else:
        output("Profiles match baseline within threshold.")


def compareBuilderProfiles(builderEntries, context=""):
    """Compare profiles across instrumentation methods for the same (test, exec, env).

    builderEntries: list of (builderName, cacheDir) pairs, one per builder.
    context: human-readable string identifying the test/exec/env combination,
             included in every HTML section header.

    Uses tau_diff's normalize mode to match functions across instrumentation
    styles (PDT vs CompInst): strips return types, file paths, and line info
    to reduce each entry to its bare function name for cross-method pairing.
    Ambiguous matches (overloaded functions sharing a base name) are skipped.
    [SAMPLE] and [CONTEXT] EBS entries are excluded from call-count comparison.
    """
    if len(builderEntries) < 2:
        return
    tau_diff = _get_tau_diff()
    if tau_diff is None:
        return

    ctx_suffix = (" [" + html.escape(context) + "]") if context else ""
    output("Comparing profiles across instrumentation methods"
           + ((" for " + context) if context else ""))
    ref_name, ref_dir = builderEntries[0]

    for cmp_name, cmp_dir in builderEntries[1:]:
        ref_profiles = sorted(glob.glob(os.path.join(ref_dir, "profile.*.*.*")))
        cmp_profiles = sorted(glob.glob(os.path.join(cmp_dir, "profile.*.*.*")))
        if not ref_profiles or not cmp_profiles:
            continue

        ref_map = {os.path.basename(f): f for f in ref_profiles}
        cmp_map = {os.path.basename(f): f for f in cmp_profiles}
        common = sorted(set(ref_map) & set(cmp_map))
        if not common:
            continue

        call_count_issues = []
        timing_diffs = []

        print("<details><summary><b>Cross-builder: "
              + html.escape(ref_name + " vs " + cmp_name)
              + ctx_suffix
              + "</b></summary><pre>")
        for fname in common:
            try:
                p_ref = tau_diff.TauProfile(ref_map[fname])
                p_cmp = tau_diff.TauProfile(cmp_map[fname])
            except Exception as e:
                print(html.escape("  Could not parse " + fname + ": " + str(e)))
                continue

            # Single comparison pass with normalize=True.  results['normalized_matches']
            # contains ALL normalized pairs regardless of timing threshold, so we can
            # derive call-count issues from it without a separate threshold=0 call.
            results = tau_diff.compare_profiles(
                p_ref, p_cmp, _BUILDER_THRESHOLD, "Incl", normalize=True)

            # -- Call-count check (threshold-independent) --
            # 1. Exact name matches: iterate intersection directly.
            for func_name in set(p_ref.functions) & set(p_cmp.functions):
                if (_is_stochastic_event(func_name)
                        or _is_io_wrapper_call(func_name)
                        # [SUMMARY] entries aggregate across threads; with EBS or
                        # dynamic OpenMP scheduling the per-thread distribution is
                        # non-deterministic, making the aggregate call count vary.
                        or '[SUMMARY]' in func_name
                        # OpenMP_Task call counts are non-deterministic due to
                        # work-stealing: any thread may steal and execute a task.
                        or 'OpenMP_Task' in func_name):
                    continue
                v1 = p_ref.functions[func_name].get('Calls', 0)
                v2 = p_cmp.functions[func_name].get('Calls', 0)
                if (v1 != v2
                        # Allow ±1 absolute tolerance for small-count noise
                        # (e.g. a function called ~10 times where one call
                        # lands on a TAU init/finalize boundary differently).
                        and not (abs(v1 - v2) == 1 and min(v1, v2) >= 5)):
                    call_count_issues.append(
                        html.escape(func_name.strip('"'))
                        + " (" + ref_name + ":" + str(v1)
                        + " vs " + cmp_name + ":" + str(v2) + ")")
            # 2. Normalized matches: populated for all pairs regardless of threshold.
            for p1_name, p2_name, _ in results.get('normalized_matches', []):
                if (_is_stochastic_event(p1_name)
                        or _is_io_wrapper_call(p1_name)
                        or '[SUMMARY]' in p1_name
                        or 'OpenMP_Task' in p1_name):
                    continue
                v1 = p_ref.functions.get(p1_name, {}).get('Calls', 0)
                v2 = p_cmp.functions.get(p2_name, {}).get('Calls', 0)
                if (v1 != v2
                        and not (abs(v1 - v2) == 1 and min(v1, v2) >= 5)):
                    display_name = (p1_name.strip('"') + " / " + p2_name.strip('"')
                                    if p1_name != p2_name else p1_name.strip('"'))
                    call_count_issues.append(
                        html.escape(display_name)
                        + " (" + ref_name + ":" + str(v1)
                        + " vs " + cmp_name + ":" + str(v2) + ")")

            # -- Timing display: matched functions only, capped at _MAX_DIFF_DISPLAY --
            # Suppress "Unique to Profile X" entries (expected for different naming
            # conventions) and stochastic EBS entries.
            display_results, suppressed = _trim_results_for_display(results)
            if display_results['functions'] or display_results['user_events']:
                timing_diffs.append(fname)
                print(html.escape(tau_diff.generate_report_string(
                    p_ref, p_cmp, display_results, _BUILDER_THRESHOLD, "Incl")))
                if suppressed:
                    print(html.escape(
                        "  ... " + str(suppressed) + " additional entries suppressed"
                        " (export TAU_DIFF_MAX_DISPLAY=N to show more)"))
        print("</pre></details>")

        if call_count_issues:
            error("Call count mismatch between " + ref_name + " and " + cmp_name
                  + ctx_suffix + ": " + "; ".join(call_count_issues[:5]))
        elif timing_diffs:
            warning("Timing differs by >" + str(_BUILDER_THRESHOLD)
                    + "% between " + ref_name + " and " + cmp_name
                    + ctx_suffix + " in: " + ", ".join(timing_diffs))
        else:
            output(ref_name + " vs " + cmp_name + ctx_suffix
                   + ": profiles match within threshold.")


def checkProfileInvariants(testName):
    """Check mathematical invariants that must hold for any valid TAU profile.

    These checks are hardware-independent and catch instrumentation bugs:
      - Exclusive and inclusive times must be non-negative.
      - Inclusive time must be >= exclusive time (within a small epsilon).
      - Call counts must be non-negative.
    """
    profiles = sorted(glob.glob("profile.*.*.*"))
    if not profiles:
        for md in sorted(glob.glob("MULTI_*")):
            profiles = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
            if profiles:
                break
    if not profiles:
        return

    tau_diff_mod = _get_tau_diff()
    if tau_diff_mod is None:
        return

    output("Checking profile structural invariants")
    any_issue = False

    for pf in profiles:
        try:
            p = tau_diff_mod.TauProfile(pf)
        except Exception as e:
            warning("Could not parse " + pf + " for invariant check: " + str(e))
            continue

        # PAPI hardware counter metrics can have negative exclusive values due
        # to counter rollover / measurement noise.  Only apply sign checks to
        # wall-clock timing metrics (metric names containing TIME or CLOCK).
        is_time_metric = ('TIME' in p.metric_name.upper()
                          or 'CLOCK' in p.metric_name.upper())

        for func_name, fdata in p.functions.items():
            excl = fdata.get("Excl", 0.0)
            incl = fdata.get("Incl", 0.0)
            calls = fdata.get("Calls", 0)
            display = html.escape(func_name.strip('"'))
            if is_time_metric:
                if excl < 0 or incl < 0:
                    error("Negative time in " + pf + " for " + display
                          + " (Excl=" + str(excl) + ", Incl=" + str(incl) + ")")
                    any_issue = True
                elif incl < excl - 0.001:  # small epsilon for floating-point rounding
                    warning("Inclusive < Exclusive in " + pf + " for " + display
                            + " (Incl=" + str(incl) + ", Excl=" + str(excl) + ")")
                    any_issue = True
            if calls < 0:
                error("Negative call count in " + pf + " for " + display)
                any_issue = True

    if not any_issue:
        output("Profile structural invariants OK.")


def loadProfilesToDatabaseNULL(config, testname, testType, filename, now):
    return 0

def loadProfilesToDatabase(config, testname, testType, filename, now):

    #    filename=config.name + "." + testname + ".ppk";
    #    retval = system("paraprof --pack " + filename)
    #    if retval != 0:
    #        return retval
    #    metafnameBase = config.name + "." + testname + "." + now.strftime("%F_%s")

    combined_stamp = config.regressionDate + "_" + config.regressionTime
    jsonmeta = {"database": "regression_taudb", "system": config.name, "application": config.name, "experiment": testname, "trialname": combined_stamp,
                "filename": filename, "filetype": "packed", "regression_time": config.regressionTime, "regression_date": config.regressionDate, "git_hash": config.gitHash}
    jsonmeta = dict(list(jsonmeta.items()) + list(testType.items()))

    stringmeta = ""
    for key in jsonmeta:
        #print(type(key))
        #print(key)
        #print(type(jsonmeta[key]))
        #print(jsonmeta[key])
        stringmeta = stringmeta+str(key)+"="+str(jsonmeta[key])+":"

#    metafname = metafnameBase + "_taudb" + ".metadata"

#    f = open(metafname, 'w')
#    f.write(json.dumps(jsonmeta))
#    f.close()

#    system("chmod 777 "+metafname)
    system("chmod 777 "+filename)

    if not config.batchUpload:
        #        keyFile = TEST_ROOT + "/scripts/id_dsa_dropbox_taudb"
        #        destination = "dropbox@taudb.nic.uoregon.edu:loadingdock/."

        retval = system("taudb_loadtrial -c regression_taudb -m " + stringmeta + " -a " +
                        config.name + " -x " + testname + " -n " + combined_stamp + " " + filename)
        if retval != 0:
            return retval

#        retval = system("scp -i " + keyFile + " " + metafname + " " + destination)
#        if retval != 0:
#            return retval

        #system("rm -f " + metafname)
    else:
        system("cp -f " + filename + " " + TEST_ROOT)
        #system("mv -f " + metafname + " " + TEST_ROOT)

    return 0

# Given an object and a namespace returns the list of names for the object
def namestr(obj, namespace):
    return [name for name in namespace if namespace[name] is obj]





# Upper bound for plausible PAPI counter readings in a short regression test.
# Values >= 1e15 strongly indicate unsigned wraparound (~1.84e19), scaling
# blowups (~1.44e17), or corrupted memory rather than a real hardware counter
# measurement (even 180s at 5 GHz is < 1e12).
_PAPI_MAX_SANE_VALUE = 1e15

# Under TAU_PAPI_MULTIPLEXING=1, Linux perf_event time-slice rescaling
# (C_hat = C_raw * time_enabled / time_running) and DERIVED_SUB presets can
# produce negative deltas on routines whose local event rate is below the
# program average or that beat against the kernel's 4 ms mux timer (observed
# up to ~26% of app_incl in periodic MPI codes like NPB-BT).  Use a generous
# 100% relative bound (with a 10,000 floor for low-count / DERIVED_SUB metrics)
# so healthy multiplexing jitter never flakes while real counter corruption
# (e.g. -2^47, wraparound >= 1e15, or broken exclusive-sum conservation) is
# still caught hard.
_PAPI_MULTIPLEX_NEG_FLOOR = 10000.0
_PAPI_MULTIPLEX_NEG_REL = 1.0

# Exact warning prefix emitted by TAU (Profiler.cpp) at most once per process
# when any called routine has a negative exclusive or inclusive profile value.
_TAU_NEG_PROFILE_WARNING_MARKER = "TAU: Warning: Negative profile value detected"

_NON_FLAT_PROFILE_GROUPS = frozenset({
    "TAU_CALLPATH",
    "TAU_CALLSITE",
    "TAU_SAMPLE",
    "TAU_SAMPLE_CONTEXT",
    "TAU_UNWIND",
})
_NON_FLAT_NAME_PREFIXES = (
    "[CALLSITE]",
    "[SAMPLE]",
    "[CONTEXT]",
    "[UNWIND]",
    "[SUMMARY]",
    "[INTERMEDIATE]",
)

_NON_PAPI_METRICS = frozenset({
    "TIME",
    "GET_TIME_OF_DAY",
    "P_WALL_CLOCK_TIME",
    "P_VIRTUAL_TIME",
    "LINUX_TIMERS",
    "BGL_TIMERS",
    "BGP_TIMERS",
    "BGQ_TIMERS",
    "CRAY_TIMERS",
    "CLOCK_GET_TIME",
    "CPU_TIME",
    "MEMORY_DELTA",
})

_PAPI_PROFILE_HEADER_RE = re.compile(r"^\d+\s+templated_functions_(.*)")
_PAPI_PROFILE_ROW_RE = re.compile(
    r'^(".*?")\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+GROUP=(?:"([^"]*)"|(\S+))'
)


def _is_env_truthy(var_name, resolvedEnv=None):
    """Return True if an environment flag is enabled in resolvedEnv or os.environ."""
    if resolvedEnv is not None and var_name in resolvedEnv:
        val = str(resolvedEnv[var_name])
    else:
        val = str(os.environ.get(var_name, ""))
    return val.strip().lower() in ("1", "true", "yes", "on")


def _is_papi_multiplexing_enabled(resolvedEnv=None):
    return _is_env_truthy("TAU_PAPI_MULTIPLEXING", resolvedEnv)


def _is_tau_compensate_enabled(resolvedEnv=None):
    return _is_env_truthy("TAU_COMPENSATE", resolvedEnv)


def _is_flat_profile_row(disp_name, group=""):
    """Return True if a profile row is a flat (non-callpath, non-sample) routine."""
    if " => " in disp_name or disp_name.startswith(_NON_FLAT_NAME_PREFIXES):
        return False
    if group:
        gparts = {g.strip() for g in group.split("|") if g.strip()}
        if gparts & _NON_FLAT_PROFILE_GROUPS:
            return False
    return True


def _extract_papi_metrics(config, resolvedEnv=None):
    """Return the list of PAPI metric names requested by TAU_METRICS for a run."""
    if not getattr(config, "papi", ""):
        return []
    metrics_str = ""
    if resolvedEnv and "TAU_METRICS" in resolvedEnv:
        metrics_str = resolvedEnv["TAU_METRICS"]
    else:
        metrics_str = os.environ.get("TAU_METRICS", "")
    if not metrics_str:
        return []

    cfg_metrics = {
        t.strip()
        for t in re.split(r"(?<!:):(?!:)", getattr(config, "metrics", "") or "")
        if t.strip()
    }

    papi_metrics = []
    for raw_tok in re.split(r"(?<!:):(?!:)", metrics_str):
        tok = raw_tok.strip()
        if not tok:
            continue
        upper = tok.upper()
        if upper in _NON_PAPI_METRICS or upper.startswith(("CUDA.", "CUPTI", "ROCM")):
            continue
        if upper.startswith("PAPI_") or "::" in tok or tok in cfg_metrics:
            if tok not in papi_metrics:
                papi_metrics.append(tok)
    return papi_metrics


def _parse_tau_profile_rows(filepath):
    """Parse header metric name and (func, calls, subrs, excl, incl, group) rows.

    Unlike tau_diff.TauProfile, numeric fields are matched as arbitrary non-space
    tokens and converted with float() so that NaN / Inf values are surfaced
    rather than silently skipped.
    """
    metric_name = None
    rows = []
    in_user_events = False
    with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if re.match(r"^\d+\s+userevents", line):
                in_user_events = True
                continue
            if in_user_events:
                continue
            if metric_name is None:
                hm = _PAPI_PROFILE_HEADER_RE.match(line)
                if hm:
                    metric_name = hm.group(1).strip()
                    continue
            rm = _PAPI_PROFILE_ROW_RE.match(line)
            if rm:
                func_name = rm.group(1)
                calls = float(rm.group(2))
                subrs = float(rm.group(3))
                excl = float(rm.group(4))
                incl = float(rm.group(5))
                group = rm.group(7) if rm.group(7) is not None else (rm.group(8) or "")
                rows.append((func_name, calls, subrs, excl, incl, group))
    return metric_name, rows


def _validate_papi_rows(
    metric,
    source_label,
    rows,
    testName,
    multiplexed=False,
    is_main_thread=True,
    check_excl_sum=True,
):
    """Validate cogency of parsed PAPI counter rows for one profile/thread.

    Non-multiplexed runs enforce strict monotonicity (every Excl and Incl >= 0).
    Multiplexed runs (TAU_PAPI_MULTIPLEXING=1) tolerate per-routine negative
    rescaling/DERIVED_SUB deltas up to max(10000, 1.0 * ref_total), and tolerate
    tiny DERIVED_SUB negative '.TAU application' totals within -10000 when other
    routines on the thread recorded positive counts, while still hard-failing on
    NaN/Inf, >= 1e15 corruption, dead/all-zero counters, gross top-level
    negatives, and exclusive-sum conservation mismatches.

    Returns (had_error, max_incl, top_func).
    """
    had_error = False
    if not rows:
        error(
            f"PAPI sanity check failed ({testName}): no function entries in "
            f"{html.escape(source_label)} for metric '{html.escape(metric)}'"
        )
        return True, 0.0, ""

    total_calls = 0.0
    max_incl = 0.0
    top_func = ""
    has_app_row = False
    app_incl = 0.0
    flat_excl_sum = 0.0
    flat_row_count = 0

    non_finite_samples = []
    finite_rows = []

    for row in rows:
        if len(row) >= 6:
            func_name, calls, _subrs, excl, incl, group = row[:6]
        else:
            func_name, calls, _subrs, excl, incl = row[:5]
            group = ""
        disp = func_name.strip('"')
        if not (math.isfinite(calls) and math.isfinite(excl) and math.isfinite(incl)):
            if len(non_finite_samples) < 3:
                non_finite_samples.append(f"{disp} (Excl={excl}, Incl={incl})")
            continue
        total_calls += calls
        if incl > max_incl:
            max_incl = incl
            top_func = disp
        if disp == ".TAU application":
            has_app_row = True
            app_incl = incl
        if _is_flat_profile_row(disp, group):
            flat_excl_sum += excl
            flat_row_count += 1
        finite_rows.append((disp, calls, excl, incl, group))

    ref_total = max(app_incl, max_incl) if has_app_row else max_incl
    neg_tolerance = max(
        _PAPI_MULTIPLEX_NEG_FLOOR,
        _PAPI_MULTIPLEX_NEG_REL * max(ref_total, 0.0),
    )

    huge_samples = []
    neg_incl_samples = []
    neg_excl_samples = []
    app_incl_err = None
    tolerated_neg_count = 0
    worst_tolerated = None  # (val, label)

    if multiplexed and has_app_row:
        if app_incl < -_PAPI_MULTIPLEX_NEG_FLOOR:
            app_incl_err = (
                f"negative '.TAU application' inclusive total ({app_incl:.4g}, "
                f"exceeding multiplex floor -{_PAPI_MULTIPLEX_NEG_FLOOR:.0f})"
            )
        elif app_incl < 0.0:
            if max_incl > 0.0:
                # Short multiplexed DERIVED_SUB runs (e.g. PAPI_L2_DCM on Intel)
                # can dip slightly negative at top level even while active.
                tolerated_neg_count += 1
                worst_tolerated = (app_incl, f".TAU application Incl={app_incl:.3g}")
            else:
                app_incl_err = (
                    f"negative '.TAU application' inclusive total ({app_incl:.4g}) "
                    f"with no positive routine counts"
                )
        elif is_main_thread and app_incl == 0.0 and max_incl <= 0.0:
            app_incl_err = (
                f"zero '.TAU application' inclusive total on main thread ({app_incl:.4g})"
            )

    for disp, _calls, excl, incl, _group in finite_rows:
        if abs(excl) >= _PAPI_MAX_SANE_VALUE or abs(incl) >= _PAPI_MAX_SANE_VALUE:
            if len(huge_samples) < 3:
                huge_samples.append(f"{disp} (Excl={excl:.3e}, Incl={incl:.3e})")
        if not multiplexed:
            if incl < 0.0:
                if len(neg_incl_samples) < 3:
                    neg_incl_samples.append(f"{disp} (Incl={incl:.3g})")
            if excl < 0.0:
                if len(neg_excl_samples) < 3:
                    neg_excl_samples.append(f"{disp} (Excl={excl:.3g}, Incl={incl:.3g})")
        else:
            if incl < 0.0 and disp != ".TAU application":
                if abs(incl) > neg_tolerance:
                    if len(neg_incl_samples) < 3:
                        neg_incl_samples.append(f"{disp} (Incl={incl:.3g})")
                else:
                    tolerated_neg_count += 1
                    if worst_tolerated is None or incl < worst_tolerated[0]:
                        worst_tolerated = (incl, f"{disp} Incl={incl:.3g}")
            if excl < 0.0:
                if abs(excl) > neg_tolerance:
                    if len(neg_excl_samples) < 3:
                        neg_excl_samples.append(f"{disp} (Excl={excl:.3g}, Incl={incl:.3g})")
                else:
                    tolerated_neg_count += 1
                    if worst_tolerated is None or excl < worst_tolerated[0]:
                        worst_tolerated = (excl, f"{disp} Excl={excl:.3g}")

    if non_finite_samples:
        error(
            f"PAPI sanity check failed ({testName}): non-finite counter values in "
            f"{html.escape(source_label)} for '{html.escape(metric)}': "
            f"{html.escape('; '.join(non_finite_samples))}"
        )
        had_error = True
    if huge_samples:
        error(
            f"PAPI sanity check failed ({testName}): implausibly large (>= {_PAPI_MAX_SANE_VALUE:.0e}, "
            f"possible counter wraparound/corruption) values in "
            f"{html.escape(source_label)} for '{html.escape(metric)}': "
            f"{html.escape('; '.join(huge_samples))}"
        )
        had_error = True
    if app_incl_err:
        error(
            f"PAPI sanity check failed ({testName}): {app_incl_err} in "
            f"{html.escape(source_label)} for '{html.escape(metric)}'"
        )
        had_error = True
    if neg_incl_samples:
        qual = (
            f"exceeding multiplex tolerance {neg_tolerance:.3g}"
            if multiplexed
            else "in non-multiplexed run"
        )
        error(
            f"PAPI sanity check failed ({testName}): negative inclusive counter "
            f"values ({qual}) in {html.escape(source_label)} for '{html.escape(metric)}': "
            f"{html.escape('; '.join(neg_incl_samples))}"
        )
        had_error = True
    if neg_excl_samples:
        qual = (
            f"exceeding multiplex tolerance {neg_tolerance:.3g}"
            if multiplexed
            else "in non-multiplexed run"
        )
        error(
            f"PAPI sanity check failed ({testName}): negative exclusive counter "
            f"values ({qual}) in {html.escape(source_label)} for '{html.escape(metric)}': "
            f"{html.escape('; '.join(neg_excl_samples))}"
        )
        had_error = True
    if total_calls <= 0:
        error(
            f"PAPI sanity check failed ({testName}): zero function calls recorded in "
            f"{html.escape(source_label)} for '{html.escape(metric)}'"
        )
        had_error = True

    # Conservation invariant: without clamping, sum of flat exclusive counts
    # on a thread equals '.TAU application' inclusive within FP/formatting rounding.
    if (
        check_excl_sum
        and has_app_row
        and app_incl != 0.0
        and flat_row_count > 0
        and not non_finite_samples
        and not huge_samples
    ):
        diff = abs(flat_excl_sum - app_incl)
        sum_tol = max(1.0, 1e-4 * abs(app_incl))
        if diff > sum_tol:
            error(
                f"PAPI sanity check failed ({testName}): exclusive-sum conservation "
                f"mismatch in {html.escape(source_label)} for '{html.escape(metric)}': "
                f"sum(flat Excl)={flat_excl_sum:.6g} vs '.TAU application' Incl={app_incl:.6g} "
                f"(diff={diff:.3g}, tol={sum_tol:.3g})"
            )
            had_error = True

    if tolerated_neg_count > 0 and not had_error:
        output(
            f"PAPI multiplex jitter tolerated ({html.escape(metric)}, {html.escape(source_label)}): "
            f"{tolerated_neg_count} small negative value(s) within tolerance {neg_tolerance:.3g} "
            f"(worst: {html.escape(worst_tolerated[1])}, app Incl={ref_total:.4g})"
        )

    return had_error, max_incl, top_func


def _profile_rank_from_path(pf):
    """Extract the MPI node/rank integer from .../profile.<node>.<ctx>.<thr>."""
    parts = os.path.basename(pf).split(".")
    try:
        return int(parts[1])
    except (IndexError, ValueError):
        return 0


def _profile_thread_from_path(pf):
    """Extract the thread integer from .../profile.<node>.<ctx>.<thr>."""
    parts = os.path.basename(pf).split(".")
    try:
        return int(parts[3])
    except (IndexError, ValueError):
        return 0


def _find_papi_profile_files(metric):
    """Locate profile.*.*.* files corresponding to a given PAPI metric."""
    candidates = [
        f"MULTI__{metric}",
        f"MULTI__{metric.replace(':', '_')}",
    ]
    for d in candidates:
        if os.path.isdir(d):
            pfiles = sorted(glob.glob(os.path.join(d, "profile.*.*.*")))
            if pfiles:
                return pfiles

    # Fallback: scan any MULTI_* directory whose profile header names this metric.
    metric_upper = metric.upper()
    for d in sorted(glob.glob("MULTI_*")):
        if not os.path.isdir(d):
            continue
        pfiles = sorted(glob.glob(os.path.join(d, "profile.*.*.*")))
        if not pfiles:
            continue
        try:
            hdr, _ = _parse_tau_profile_rows(pfiles[0])
        except Exception:
            hdr = None
        if hdr and metric_upper in hdr.upper():
            return pfiles

    # Fallback for single-metric runs where profiles live directly in cwd.
    root_pfiles = sorted(glob.glob("profile.*.*.*"))
    if root_pfiles:
        try:
            hdr, _ = _parse_tau_profile_rows(root_pfiles[0])
        except Exception:
            hdr = None
        if hdr and metric_upper in hdr.upper():
            return root_pfiles

    return []


def _check_papi_neg_warnings(negProfileWarnings, multiplexed, num_procs, testName):
    """Validate TAU's stderr negative-profile-value warning count for a PAPI run."""
    if negProfileWarnings is None:
        return
    warn_count = negProfileWarnings.get("count", 0)
    warn_samples = negProfileWarnings.get("samples", [])
    sample_str = "; ".join(warn_samples[:3])

    if not multiplexed:
        if warn_count > 0:
            error(
                f"PAPI sanity check failed ({testName}): TAU emitted {warn_count} "
                f"negative-profile-value warning(s) without multiplexing"
                + (f": {html.escape(sample_str)}" if sample_str else "")
            )
    else:
        max_allowed = max(num_procs, 1)
        if warn_count > max_allowed:
            error(
                f"PAPI sanity check failed ({testName}): TAU emitted excessive "
                f"negative-profile-value warnings under multiplexing "
                f"({warn_count} > {max_allowed} process(es); expected at most 1 per process)"
                + (f": {html.escape(sample_str)}" if sample_str else "")
            )
        elif warn_count > 0:
            output(
                f"PAPI multiplex warning count OK ({testName}): "
                f"{warn_count} negative-profile-value warning(s) across {max_allowed} process(es)"
            )


def _check_papi_merged_xml(
    papi_metrics,
    testName,
    xml_path="tauprofile.xml",
    multiplexed=False,
    check_excl_sum=True,
    negProfileWarnings=None,
):
    """Validate PAPI metrics inside a merged TAU XML profile (tauprofile.xml)."""
    if not os.path.isfile(xml_path):
        error(
            f"PAPI sanity check failed ({testName}): merged profile '{xml_path}' "
            f"not found (expected metrics: {', '.join(papi_metrics)})"
        )
        _check_papi_neg_warnings(negProfileWarnings, multiplexed, 1, testName)
        return

    try:
        with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        error(f"PAPI sanity check failed ({testName}): could not read {xml_path}: {exc}")
        _check_papi_neg_warnings(negProfileWarnings, multiplexed, 1, testName)
        return

    # Map metric_name -> metric_id from <metric id="N"><name>...</name>
    metric_ids = {}
    for mid, mname in re.findall(
        r'<metric\s+id="(\d+)"[^>]*>\s*<name>(.*?)</name>', content, flags=re.DOTALL
    ):
        metric_ids[html.unescape(mname.strip())] = mid.strip()

    # Map event_id -> (event_name, event_group) for diagnostics and flat-row filtering
    event_names = {}
    event_groups = {}
    for eid, ev_body in re.findall(
        r'<event\s+id="(\d+)"[^>]*>(.*?)</event>', content, flags=re.DOTALL
    ):
        eid_s = eid.strip()
        nm = re.search(r'<name>(.*?)</name>', ev_body, flags=re.DOTALL)
        if nm:
            event_names[eid_s] = html.unescape(nm.group(1).strip())
        gm = re.search(r'<group>(.*?)</group>', ev_body, flags=re.DOTALL)
        if gm:
            event_groups[eid_s] = html.unescape(gm.group(1).strip())

    # Extract all per-thread <profile thread="...">...<interval_data metrics="...">...</interval_data>
    profile_blocks = re.findall(
        r'<profile\s+thread="([^"]+)"[^>]*>.*?'
        r'<interval_data\s+metrics="([^"]+)"[^>]*>(.*?)</interval_data>',
        content,
        flags=re.DOTALL,
    )

    all_observed_ranks = set()

    for metric in papi_metrics:
        mid = metric_ids.get(metric)
        if mid is None:
            # Case-insensitive fallback
            for k, v in metric_ids.items():
                if k.upper() == metric.upper():
                    mid = v
                    break
        if mid is None:
            error(
                f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                f"not defined in {xml_path} (found metrics: "
                f"{html.escape(', '.join(sorted(metric_ids.keys())) or 'none')})"
            )
            continue

        if not profile_blocks:
            error(
                f"PAPI sanity check failed ({testName}): no <interval_data> blocks "
                f"found in {xml_path} for metric '{html.escape(metric)}'"
            )
            continue

        rank_max_incl = {}
        overall_max_incl = 0.0
        overall_top_func = ""
        had_error = False
        blocks_checked = 0

        for thread_id, metrics_attr, body in profile_blocks:
            m_list = metrics_attr.split()
            if mid not in m_list:
                continue
            pos = m_list.index(mid)
            blocks_checked += 1
            rows = []
            for line in body.splitlines():
                toks = line.split()
                if len(toks) < 5 + 2 * pos:
                    continue
                eid = toks[0]
                fname = event_names.get(eid, f"event_{eid}")
                fgroup = event_groups.get(eid, "")
                try:
                    calls = float(toks[1])
                    subrs = float(toks[2])
                    excl = float(toks[3 + 2 * pos])
                    incl = float(toks[4 + 2 * pos])
                except ValueError:
                    error(
                        f"PAPI sanity check failed ({testName}): unparseable counter row "
                        f"in {xml_path} thread {html.escape(thread_id)} for '{html.escape(metric)}'"
                    )
                    had_error = True
                    continue
                rows.append((fname, calls, subrs, excl, incl, fgroup))

            tid_parts = thread_id.split(".")
            try:
                rank = int(tid_parts[0])
            except (IndexError, ValueError):
                rank = 0
            try:
                thr = int(tid_parts[2])
            except (IndexError, ValueError):
                thr = 0
            all_observed_ranks.add(rank)

            err_flag, max_incl, top_func = _validate_papi_rows(
                metric,
                f"{xml_path}[thread={thread_id}]",
                rows,
                testName,
                multiplexed=multiplexed,
                is_main_thread=(thr == 0),
                check_excl_sum=check_excl_sum,
            )
            had_error = had_error or err_flag
            if rank not in rank_max_incl or max_incl > rank_max_incl[rank]:
                rank_max_incl[rank] = max_incl
            if max_incl > overall_max_incl:
                overall_max_incl = max_incl
                overall_top_func = top_func

        if blocks_checked == 0:
            error(
                f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                f"(id={mid}) had no interval data blocks in {xml_path}"
            )
            continue

        if overall_max_incl <= 0.0:
            error(
                f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                f"produced all-zero counter values in {xml_path} "
                f"(check perf_event_paranoid / counter availability)"
            )
        else:
            zero_ranks = sorted(r for r, v in rank_max_incl.items() if v <= 0.0)
            if zero_ranks:
                error(
                    f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                    f"produced all-zero counter values on rank(s) {zero_ranks} in {xml_path}"
                )
            elif not had_error:
                output(
                    f"PAPI profile sanity OK ({html.escape(metric)}, merged XML): "
                    f"{blocks_checked} thread(s), {len(rank_max_incl)} rank(s), "
                    f"max Incl={overall_max_incl:.4g} in {html.escape(overall_top_func)}"
                )

    _check_papi_neg_warnings(
        negProfileWarnings, multiplexed, max(len(all_observed_ranks), 1), testName
    )


def checkPapiProfiles(config, resolvedEnv, useXml, testName, negProfileWarnings=None):
    """Verify that requested PAPI metrics produced cogent, non-zero profile data.

    Catches silent PAPI failures that leave TAU exiting 0 (e.g., perf_event_paranoid
    denying access and producing all-zero MULTI__PAPI_* profiles, missing PAPI
    metric directories, NaN/Inf values, non-monotonic negative values in
    non-multiplexed runs, excessive/top-level negatives under multiplexing,
    exclusive-sum conservation violations, or counter wraparound >= 1e15).
    """
    papi_metrics = _extract_papi_metrics(config, resolvedEnv)
    if not papi_metrics:
        return

    multiplexed = _is_papi_multiplexing_enabled(resolvedEnv)
    check_excl_sum = not _is_tau_compensate_enabled(resolvedEnv)

    if useXml:
        _check_papi_merged_xml(
            papi_metrics,
            testName,
            multiplexed=multiplexed,
            check_excl_sum=check_excl_sum,
            negProfileWarnings=negProfileWarnings,
        )
        return

    time_ranks = set()
    for time_dir in ("MULTI__TIME", "MULTI__TAUGPU_TIME"):
        if os.path.isdir(time_dir):
            for tf in glob.glob(os.path.join(time_dir, "profile.*.*.*")):
                time_ranks.add(_profile_rank_from_path(tf))
            if time_ranks:
                break
    all_observed_ranks = set(time_ranks)

    for metric in papi_metrics:
        pfiles = _find_papi_profile_files(metric)
        if not pfiles:
            error(
                f"PAPI sanity check failed ({testName}): no profile files found for "
                f"requested PAPI metric '{html.escape(metric)}'"
            )
            continue

        rank_max_incl = {}
        overall_max_incl = 0.0
        overall_top_func = ""
        had_error = False

        for pf in pfiles:
            try:
                hdr_metric, rows = _parse_tau_profile_rows(pf)
            except Exception as exc:
                error(
                    f"PAPI sanity check failed ({testName}): could not parse "
                    f"{html.escape(pf)}: {html.escape(str(exc))}"
                )
                had_error = True
                continue

            if hdr_metric and metric.upper() not in hdr_metric.upper():
                error(
                    f"PAPI sanity check failed ({testName}): header metric "
                    f"'{html.escape(hdr_metric)}' in {html.escape(pf)} does not match "
                    f"expected '{html.escape(metric)}'"
                )
                had_error = True

            rank = _profile_rank_from_path(pf)
            thr = _profile_thread_from_path(pf)
            all_observed_ranks.add(rank)

            err_flag, max_incl, top_func = _validate_papi_rows(
                metric,
                pf,
                rows,
                testName,
                multiplexed=multiplexed,
                is_main_thread=(thr == 0),
                check_excl_sum=check_excl_sum,
            )
            had_error = had_error or err_flag

            if rank not in rank_max_incl or max_incl > rank_max_incl[rank]:
                rank_max_incl[rank] = max_incl
            if max_incl > overall_max_incl:
                overall_max_incl = max_incl
                overall_top_func = top_func

        if time_ranks:
            missing_ranks = sorted(time_ranks - set(rank_max_incl.keys()))
            if missing_ranks:
                error(
                    f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                    f"is missing profile(s) for rank(s) {missing_ranks} present in MULTI__TIME"
                )
                had_error = True

        if overall_max_incl <= 0.0:
            error(
                f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                f"produced all-zero counter values across {len(pfiles)} profile(s) "
                f"(check perf_event_paranoid / counter availability)"
            )
        else:
            zero_ranks = sorted(r for r, v in rank_max_incl.items() if v <= 0.0)
            if zero_ranks:
                error(
                    f"PAPI sanity check failed ({testName}): metric '{html.escape(metric)}' "
                    f"produced all-zero counter values on rank(s) {zero_ranks}"
                )
            elif not had_error:
                output(
                    f"PAPI profile sanity OK ({html.escape(metric)}): "
                    f"{len(pfiles)} profile(s), {len(rank_max_incl)} rank(s), "
                    f"max Incl={overall_max_incl:.4g} in {html.escape(overall_top_func)}"
                )

    _check_papi_neg_warnings(
        negProfileWarnings, multiplexed, max(len(all_observed_ranks), 1), testName
    )


def CheckOutput(
    config,
    hasTrace,
    hasProfile,
    useXml,
    testName,
    testType,
    resolvedEnv=None,
    negProfileWarnings=None,
    expectMpiTrace=False,
    traceExpectedFuncs=None,
):
    res = 0
    errors_before = errorsFound
    print("<details><summary><b>Checking Output</b></summary>")
    if(hasProfile):
        output("Checking Profile Output")
        profileFiles = sorted(glob.glob("profile.*.*.*"))
        multiDirs = sorted(glob.glob("MULTI_*"))
        def checkProfileFile(pf):
            parts = pf.rsplit("/", 1)[-1].split(".")
            try:
                if int(parts[1]) < 0:
                    return pf
            except (IndexError, ValueError):
                pass
            return None

        allProfileFiles = []
        print("<details><summary><b>Profile Files</b></summary><pre>")
        if profileFiles:
            for pf in profileFiles:
                print(pf)
                allProfileFiles.append(pf)
        elif multiDirs:
            for md in multiDirs:
                mdFiles = sorted(glob.glob(md + "/profile.*.*.*"))
                if mdFiles:
                    for pf in mdFiles:
                        print(pf)
                        allProfileFiles.append(pf)
                else:
                    print(md + "/ (no profile.* files found)")
        else:
            print("(no profile files found)")
        print("</pre></details>")
        badProfileFiles = [pf for pf in allProfileFiles if checkProfileFile(pf)]
        if badProfileFiles:
            error("Negative node index detected in profile output!")
        if(useXml):
            system("paraprof --dump tauprofile.xml")
        checkPapiProfiles(
            config,
            resolvedEnv,
            useXml,
            testName,
            negProfileWarnings=negProfileWarnings,
        )
        # Always run hardware-independent structural invariant checks on flat profiles
        # (non-negative wall-clock times, Incl >= Excl, non-negative call counts)
        # and on merged XML profiles.
        if not useXml:
            checkProfileInvariants(testName)
            ok_md, sum_md, fail_md, warn_md = correctness_checks.validate_profile_metadata_xml(
                allProfileFiles
            )
            _report_check_result(ok_md, sum_md, fail_md, warn_md, testName)
        else:
            ok_x, sum_x, fail_x, warn_x = correctness_checks.validate_merged_xml_invariants(
                "tauprofile.xml"
            )
            _report_check_result(ok_x, sum_x, fail_x, warn_x, testName)
        #res = res+checkParaProfDump(config, testName, testType) #TODO: Get access to remote taudb database
        if _PROFILE_CHECKS:
            compareToBaseline(testName)
            saveProfilesToCache(testName, errorsFound > errors_before)
    if(hasTrace):
        output("Checking Trace Output")
        res = res+checkTraces(
            config, testName,
            expect_mpi=expectMpiTrace,
            expected_funcs=traceExpectedFuncs,
        )
    print("</details>")
    if res > 0:
        warning("Output error!")

def _check_ebs_samples_present(useXml, testName):
    """Verify at least one EBS [SAMPLE] entry was recorded in output profiles.

    Prevents a deadlock/EBS stress test from falsely passing if sampling was
    silently disabled or never fired during execution.
    """
    candidates = []
    if useXml and os.path.isfile("tauprofile.xml"):
        candidates = ["tauprofile.xml"]
    else:
        candidates = sorted(glob.glob("profile.*.*.*"))
        if not candidates:
            for md in sorted(glob.glob("MULTI_*")):
                candidates = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
                if candidates:
                    break
    if not candidates:
        error(f"EBS sample check failed ({testName}): no profile files found")
        return

    found_samples = 0
    for pf in candidates:
        try:
            with open(pf, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "[SAMPLE]" in line or "TAU_SAMPLE" in line:
                        found_samples += 1
                        if found_samples >= 5:
                            break
        except OSError:
            continue
        if found_samples >= 5:
            break

    if found_samples == 0:
        error(
            f"EBS sample check failed ({testName}): 0 [SAMPLE] entries found "
            f"across {len(candidates)} profile file(s) — EBS may not have fired!"
        )
    else:
        output(f"EBS sample check OK ({testName}): verified [SAMPLE] entries present.")


_USEREVENT_ROW_RE = re.compile(
    r'^"([^"]+)"\s+(\d+)\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$'
)
_FUNC_CALLS_ROW_RE = re.compile(
    r'^"([^"]+)"\s+(\d+)\s+(\d+)\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+'
    r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+\d+(?:\s+GROUP="([^"]*)")?'
)


def _parse_profile_timers_and_userevents(profile_path):
    """Parse flat function call counts and user events from a single TAU profile file."""
    funcs = {}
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
                m = _FUNC_CALLS_ROW_RE.match(line)
                if m:
                    fname = m.group(1)
                    calls = int(m.group(2))
                    grp = m.group(6) or ""
                    if " => " not in fname:
                        funcs[fname] = (calls, grp)
    return funcs, userevents


def _merge_userevent_stats(ev_list):
    """Merge a list of {num, max, min, mean, total} dicts into one aggregate dict."""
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


def _check_io_mem_accuracy(mode, resolvedEnv, extra_args, useXml, testName):
    """Verify exact I/O and memory counts/byte totals recorded by programs/io_mem_check/."""
    if useXml:
        return

    candidates = sorted(glob.glob("profile.*.*.*"))
    if not candidates:
        for time_dir in ("MULTI__TIME", "MULTI__TAUGPU_TIME"):
            if os.path.isdir(time_dir):
                candidates = sorted(glob.glob(os.path.join(time_dir, "profile.*.*.*")))
                if candidates:
                    break
        if not candidates:
            for md in sorted(glob.glob("MULTI_*")):
                candidates = sorted(glob.glob(os.path.join(md, "profile.*.*.*")))
                if candidates:
                    break

    if not candidates:
        error(f"I/O & memory accuracy check failed ({testName}): no profile files found")
        return

    if mode == "cpp":
        failures = []
        def approx_eq_cpp(actual, expected, tol=1e-2):
            return abs(actual - expected) <= tol

        per_thread_ue = []
        merged_exact_ue = {}
        for pf in candidates:
            try:
                _funcs, ues = _parse_profile_timers_and_userevents(pf)
            except OSError as exc:
                error(f"C++ memory accuracy check failed ({testName}): unreadable {pf}: {exc}")
                return
            per_thread_ue.append((pf, ues))
            for ename, stats in ues.items():
                merged_exact_ue.setdefault(ename, []).append(stats)

        def sum_ctx_cpp(prefix, func_substr):
            matches = []
            for _pf, ues in per_thread_ue:
                for ename, stats in ues.items():
                    if ename.startswith(prefix) and func_substr in ename:
                        matches.append(stats)
            return _merge_userevent_stats(matches)

        for kind in ("Heap Allocate : ", "Heap Free : "):
            ev = sum_ctx_cpp(kind, "test_known_cpp_new_delete")
            if ev is None:
                failures.append(f"missing C++ memory context event '{kind}...test_known_cpp_new_delete'")
            elif (
                ev["num"] != 1
                or not approx_eq_cpp(ev["min"], 163840.0)
                or not approx_eq_cpp(ev["max"], 163840.0)
                or not approx_eq_cpp(ev["total"], 163840.0)
            ):
                failures.append(
                    f"'{kind}...test_known_cpp_new_delete' mismatch: got n={ev['num']} "
                    f"min={ev['min']:.6g} max={ev['max']:.6g} total={ev['total']:.6g} "
                    f"(expected n=1 min=163840 max=163840 total=163840)"
                )
        for ename in merged_exact_ue:
            if ename.startswith("Memory Error!"):
                failures.append(f"unexpected memory error event: '{ename}'")
        false_leak = sum_ctx_cpp("MEMORY LEAK!", "test_known_cpp_new_delete")
        if false_leak is not None:
            failures.append(f"false-positive MEMORY LEAK! reported for C++ delete[]: {false_leak}")

        if failures:
            for msg in failures:
                error(f"C++ memory accuracy check failed ({testName}): {msg}")
        else:
            output(
                f"C++ memory accuracy check OK ({testName}): "
                f"new[]/delete[] exact 163840B allocation/free + 0 false leaks verified."
            )
        return

    n_workers = 4 if mode == "pthread" else 1
    expected_files = (
        [f".io_mem_check_t{t}.bin" for t in range(n_workers)]
        if mode == "pthread"
        else [".io_mem_check_serial.bin"]
    )
    expected_stdio_files = (
        [f".io_mem_check_stdio_t{t}.bin" for t in range(n_workers)]
        if mode == "pthread"
        else [".io_mem_check_stdio_serial.bin"]
    )
    expect_leak = "--leak" in (extra_args or "").split()

    per_thread_ue = []
    merged_funcs = {}
    merged_exact_ue = {}

    for pf in candidates:
        try:
            funcs, ues = _parse_profile_timers_and_userevents(pf)
        except OSError as exc:
            error(f"I/O & memory accuracy check failed ({testName}): unreadable {pf}: {exc}")
            return
        per_thread_ue.append((pf, ues))
        for fname, (calls, grp) in funcs.items():
            prev_calls, prev_grp = merged_funcs.get(fname, (0, grp))
            merged_funcs[fname] = (prev_calls + calls, prev_grp or grp)
        for ename, stats in ues.items():
            merged_exact_ue.setdefault(ename, []).append(stats)

    failures = []

    def approx_eq(actual, expected, tol=1e-2):
        return abs(actual - expected) <= tol

    # --- 1. Per-file exact POSIX I/O accounting ---
    for fname in expected_files:
        w_key = f"Bytes Written <file={fname}>"
        w_ev = _merge_userevent_stats(merged_exact_ue.get(w_key, []))
        if w_ev is None:
            failures.append(f"missing I/O user event '{w_key}'")
        else:
            if (
                w_ev["num"] != 4
                or not approx_eq(w_ev["min"], 4096.0)
                or not approx_eq(w_ev["max"], 8192.0)
                or not approx_eq(w_ev["mean"], 6144.0)
                or not approx_eq(w_ev["total"], 24576.0)
            ):
                failures.append(
                    f"'{w_key}' mismatch: got n={w_ev['num']} min={w_ev['min']:.6g} "
                    f"max={w_ev['max']:.6g} mean={w_ev['mean']:.6g} total={w_ev['total']:.6g} "
                    f"(expected n=4 min=4096 max=8192 mean=6144 total=24576)"
                )

        r_key = f"Bytes Read <file={fname}>"
        r_ev = _merge_userevent_stats(merged_exact_ue.get(r_key, []))
        if r_ev is None:
            failures.append(f"missing I/O user event '{r_key}'")
        else:
            if (
                r_ev["num"] != 2
                or not approx_eq(r_ev["min"], 6144.0)
                or not approx_eq(r_ev["max"], 18432.0)
                or not approx_eq(r_ev["mean"], 12288.0)
                or not approx_eq(r_ev["total"], 24576.0)
            ):
                failures.append(
                    f"'{r_key}' mismatch: got n={r_ev['num']} min={r_ev['min']:.6g} "
                    f"max={r_ev['max']:.6g} mean={r_ev['mean']:.6g} total={r_ev['total']:.6g} "
                    f"(expected n=2 min=6144 max=18432 mean=12288 total=24576)"
                )

        for bw_key, exp_n in (
            (f"Write Bandwidth (MB/s) <file={fname}>", 4),
            (f"Read Bandwidth (MB/s) <file={fname}>", 2),
        ):
            bw_ev = _merge_userevent_stats(merged_exact_ue.get(bw_key, []))
            if bw_ev is None:
                failures.append(f"missing I/O bandwidth event '{bw_key}'")
            elif bw_ev["num"] != exp_n or bw_ev["mean"] <= 0.0:
                failures.append(
                    f"'{bw_key}' mismatch: got n={bw_ev['num']} mean={bw_ev['mean']:.6g} "
                    f"(expected n={exp_n}, mean>0)"
                )

    # --- 1b. Per-file exact stdio (fopen/fwrite/fread/fclose) accounting ---
    for sfname in expected_stdio_files:
        sw_key = f"Bytes Written <file={sfname}>"
        sw_ev = _merge_userevent_stats(merged_exact_ue.get(sw_key, []))
        if sw_ev is None:
            failures.append(f"missing stdio I/O user event '{sw_key}'")
        elif (
            sw_ev["num"] != 2
            or not approx_eq(sw_ev["min"], 3072.0)
            or not approx_eq(sw_ev["max"], 9216.0)
            or not approx_eq(sw_ev["total"], 12288.0)
        ):
            failures.append(
                f"'{sw_key}' mismatch: got n={sw_ev['num']} min={sw_ev['min']:.6g} "
                f"max={sw_ev['max']:.6g} total={sw_ev['total']:.6g} "
                f"(expected n=2 min=3072 max=9216 total=12288)"
            )

        sr_key = f"Bytes Read <file={sfname}>"
        sr_ev = _merge_userevent_stats(merged_exact_ue.get(sr_key, []))
        if sr_ev is None:
            failures.append(f"missing stdio I/O user event '{sr_key}'")
        elif (
            sr_ev["num"] != 2
            or not approx_eq(sr_ev["min"], 5120.0)
            or not approx_eq(sr_ev["max"], 7168.0)
            or not approx_eq(sr_ev["total"], 12288.0)
        ):
            failures.append(
                f"'{sr_key}' mismatch: got n={sr_ev['num']} min={sr_ev['min']:.6g} "
                f"max={sr_ev['max']:.6g} total={sr_ev['total']:.6g} "
                f"(expected n=2 min=5120 max=7168 total=12288)"
            )

    # Global I/O totals & POSIX + stdio timer call counts
    g_bw = _merge_userevent_stats(merged_exact_ue.get("Bytes Written", []))
    if g_bw is None or g_bw["num"] < 6 * n_workers or g_bw["total"] < 36864.0 * n_workers - 1.0:
        failures.append(
            f"global 'Bytes Written' too low or missing: {g_bw} "
            f"(expected n>={6 * n_workers}, total>={36864 * n_workers})"
        )
    g_br = _merge_userevent_stats(merged_exact_ue.get("Bytes Read", []))
    if g_br is None or g_br["num"] < 4 * n_workers or g_br["total"] < 36864.0 * n_workers - 1.0:
        failures.append(
            f"global 'Bytes Read' too low or missing: {g_br} "
            f"(expected n>={4 * n_workers}, total>={36864 * n_workers})"
        )

    for syscall_name, min_calls in (
        ("open()", 2 * n_workers),
        ("write()", 4 * n_workers),
        ("read()", 2 * n_workers),
        ("close()", 2 * n_workers),
        ("fwrite()", 2 * n_workers),
        ("fread()", 2 * n_workers),
    ):
        # Match e.g. "open()" or "open64()" recorded under TAU_IO
        stem = syscall_name[:-2]
        sc_calls = sum(
            calls for fname, (calls, grp) in merged_funcs.items()
            if (fname == syscall_name or fname.startswith(f"{stem}64(") or fname.startswith(f"{stem}("))
            and "TAU_IO" in grp
        )
        if sc_calls < min_calls:
            failures.append(
                f"I/O timer '{syscall_name}' calls={sc_calls} < expected minimum {min_calls}"
            )

    # --- 2. Per-function exact Heap Allocate / Heap Free accounting ---
    def sum_ctx(prefix, func_substr):
        matches = []
        for _pf, ues in per_thread_ue:
            for ename, stats in ues.items():
                if ename.startswith(prefix) and func_substr in ename:
                    matches.append(stats)
        return _merge_userevent_stats(matches)

    fixed_mem_specs = (
        ("test_known_malloc_free", 131072.0),
        ("test_known_calloc_free", 131072.0),
        ("test_known_memalign_free", 98304.0),
    )
    for func_name, exp_sz in fixed_mem_specs:
        for kind in ("Heap Allocate : ", "Heap Free : "):
            ev = sum_ctx(kind, func_name)
            if ev is None:
                failures.append(f"missing memory context event '{kind}...{func_name}'")
            elif (
                ev["num"] != n_workers
                or not approx_eq(ev["min"], exp_sz)
                or not approx_eq(ev["max"], exp_sz)
                or not approx_eq(ev["total"], exp_sz * n_workers)
            ):
                failures.append(
                    f"'{kind}...{func_name}' mismatch: got n={ev['num']} "
                    f"min={ev['min']:.6g} max={ev['max']:.6g} total={ev['total']:.6g} "
                    f"(expected n={n_workers} min={exp_sz:.0f} max={exp_sz:.0f} "
                    f"total={exp_sz * n_workers:.0f})"
                )

    # Realloc: per-thread exact match to either in-place (2 alloc / 196608, 1 free / 196608)
    # or moving/memdbg (2 alloc / 262144, 2 free / 262144).
    realloc_threads_ok = 0
    for pf, ues in per_thread_ue:
        a_ev = _merge_userevent_stats(
            [s for n, s in ues.items() if n.startswith("Heap Allocate : ") and "test_known_realloc_free" in n]
        )
        f_ev = _merge_userevent_stats(
            [s for n, s in ues.items() if n.startswith("Heap Free : ") and "test_known_realloc_free" in n]
        )
        if a_ev is None and f_ev is None:
            continue
        if a_ev is None or f_ev is None:
            failures.append(
                f"test_known_realloc_free unbalanced in {pf}: alloc={a_ev} free={f_ev}"
            )
            continue
        in_place_ok = (
            a_ev["num"] == 2 and approx_eq(a_ev["total"], 196608.0)
            and f_ev["num"] == 1 and approx_eq(f_ev["total"], 196608.0)
        )
        moving_ok = (
            a_ev["num"] == 2 and approx_eq(a_ev["total"], 262144.0)
            and f_ev["num"] == 2 and approx_eq(f_ev["total"], 262144.0)
        )
        if not (in_place_ok or moving_ok):
            failures.append(
                f"test_known_realloc_free mismatch in {pf}: "
                f"alloc=(n={a_ev['num']}, total={a_ev['total']:.6g}) "
                f"free=(n={f_ev['num']}, total={f_ev['total']:.6g}); "
                f"expected (2,196608)/(1,196608) or (2,262144)/(2,262144)"
            )
        else:
            realloc_threads_ok += 1
    if realloc_threads_ok != n_workers:
        failures.append(
            f"test_known_realloc_free verified on {realloc_threads_ok}/{n_workers} thread(s)"
        )

    # Global Heap Allocate / Heap Free lower-bound checks
    min_worker_bytes = 131072.0 + 131072.0 + 98304.0 + 196608.0  # 557056 B
    g_ha = _merge_userevent_stats(merged_exact_ue.get("Heap Allocate", []))
    min_ha_n = 5 * n_workers + (1 if expect_leak else 0)
    min_ha_b = min_worker_bytes * n_workers + (77777.0 if expect_leak else 0.0)
    if g_ha is None or g_ha["num"] < min_ha_n or g_ha["total"] < min_ha_b - 1.0:
        failures.append(
            f"global 'Heap Allocate' too low or missing: {g_ha} "
            f"(expected n>={min_ha_n}, total>={min_ha_b:.0f})"
        )
    g_hf = _merge_userevent_stats(merged_exact_ue.get("Heap Free", []))
    if g_hf is None or g_hf["num"] < 4 * n_workers or g_hf["total"] < min_worker_bytes * n_workers - 1.0:
        failures.append(
            f"global 'Heap Free' too low or missing: {g_hf} "
            f"(expected n>={4 * n_workers}, total>={min_worker_bytes * n_workers:.0f})"
        )

    # --- 3. Memory error & leak detection verification ---
    for ename in merged_exact_ue:
        if ename.startswith("Memory Error!"):
            failures.append(f"unexpected memory error event: '{ename}'")

    for func_name in (
        "test_known_malloc_free",
        "test_known_calloc_free",
        "test_known_realloc_free",
        "test_known_memalign_free",
    ):
        false_leak = sum_ctx("MEMORY LEAK!", func_name)
        if false_leak is not None:
            failures.append(f"false-positive MEMORY LEAK! reported for freed '{func_name}': {false_leak}")

    if expect_leak:
        leak_ev = sum_ctx("MEMORY LEAK!", "test_known_intentional_leak")
        if leak_ev is None:
            failures.append("missing expected 'MEMORY LEAK!' event for test_known_intentional_leak (77777 B)")
        elif (
            leak_ev["num"] != 1
            or not approx_eq(leak_ev["min"], 77777.0)
            or not approx_eq(leak_ev["max"], 77777.0)
            or not approx_eq(leak_ev["total"], 77777.0)
        ):
            failures.append(
                f"intentional leak mismatch: got n={leak_ev['num']} "
                f"min={leak_ev['min']:.6g} max={leak_ev['max']:.6g} total={leak_ev['total']:.6g} "
                f"(expected n=1 min=77777 max=77777 total=77777)"
            )

    if failures:
        for msg in failures:
            error(f"I/O & memory accuracy check failed ({testName}): {msg}")
    else:
        leak_note = " + 77777B leak detected" if expect_leak else " + 0 false leaks"
        output(
            f"I/O & memory accuracy check OK ({testName}): "
            f"{n_workers} worker(s) exact POSIX (24576B) + stdio (12288B) W/R + "
            f"malloc/calloc/realloc/memalign totals verified{leak_note}."
        )


def _check_papi_accuracy(mode, config, resolvedEnv, useXml, testName):
    """Load active PAPI metric profiles and run correctness_checks.validate_papi_accuracy."""
    papi_metrics = _extract_papi_metrics(config, resolvedEnv)
    if not papi_metrics:
        return
    multiplexed = _is_papi_multiplexing_enabled(resolvedEnv)
    metric_profile_map = {}

    if useXml:
        if not os.path.isfile("tauprofile.xml"):
            error(f"PAPI accuracy check failed ({testName}): tauprofile.xml not found")
            return
        try:
            parsed = correctness_checks.parse_merged_xml_profiles("tauprofile.xml")
        except Exception as exc:
            error(f"PAPI accuracy check failed ({testName}): XML parse error: {exc}")
            return
        for metric in papi_metrics:
            entries = []
            for tid_str, td in sorted(parsed["threads"].items()):
                tlist = td["timers_by_metric"].get(metric)
                if tlist is None:
                    for mk, mv in td["timers_by_metric"].items():
                        if mk.upper() == metric.upper():
                            tlist = mv
                            break
                if tlist:
                    entries.append((f"tauprofile.xml[{tid_str}]", td["rank"], td["thr"], tlist))
            metric_profile_map[metric] = entries
    else:
        for metric in papi_metrics:
            pfiles = _find_papi_profile_files(metric)
            entries = []
            for pf in pfiles:
                try:
                    timers, _ues = correctness_checks.parse_profile_full(pf)
                except OSError:
                    continue
                entries.append((pf, _profile_rank_from_path(pf), _profile_thread_from_path(pf), timers))
            metric_profile_map[metric] = entries

    ok, summary, failures, warns = correctness_checks.validate_papi_accuracy(
        mode, papi_metrics, metric_profile_map, multiplexed=multiplexed
    )
    _report_check_result(ok, summary, failures, warns, testName)


def FullClean():
    print("<details><summary><b>Cleaning</b></summary>")
    systemq("rm -rf MULTI_* traces")
    systemq("rm -r *.pprof *.ppk ebstrace.* profile.*")  # ,0,True,False)
    systemq("rm -f *.vpt.gz *.trc *.edf *.dump traces.otf2 traces.def tau.perfetto* .ebs_stress_io_*.tmp .lock_stress_io_*.tmp .io_mem_check_*.bin")
    print("</details>")

_TAU_BT_ATTR_RE = re.compile(
    r'<attribute>\s*<name>(SIGNAL|BACKTRACE\([^<]*)</name>\s*<value>(.*?)</value>\s*</attribute>'
)


def _extract_profile_backtraces(since_timestamp, max_files=4, max_frames=80):
    """Scan freshly written TAU profile files in '.' for SIGNAL/BACKTRACE metadata.

    Acts as a portable safety net in case TAU's signal handler wrote a crash or
    timeout profile whose echoed stderr output was truncated or lost.
    Returns a list of formatted text lines (empty if none found).
    """
    candidates = sorted(
        glob.glob("profile.*")
        + glob.glob("MULTI_*/profile.*")
        + (["tauprofile.xml"] if os.path.isfile("tauprofile.xml") else [])
    )
    sections = []
    seen_traces = set()

    for path in candidates:
        if len(sections) >= max_files:
            break
        try:
            if not os.path.isfile(path) or os.path.getmtime(path) < since_timestamp - 2.0:
                continue
            with open(path, "r", errors="replace") as pf:
                text = pf.read()
        except OSError:
            continue

        matches = _TAU_BT_ATTR_RE.findall(text)
        if not matches:
            continue

        entries = [(name.strip(), html.unescape(val.strip())) for name, val in matches]
        if not any(name.startswith("BACKTRACE(") for name, _ in entries):
            continue

        # Deduplicate identical backtraces replicated across MULTI_* metric dirs.
        sig_key = tuple(entries[:max_frames])
        if sig_key in seen_traces:
            continue
        seen_traces.add(sig_key)

        block = [f"--- {path} ---"]
        for name, val in entries[:max_frames]:
            block.append(f"{name} | {val}")
        if len(entries) > max_frames:
            block.append(f"... ({len(entries) - max_frames} more entries omitted)")
        sections.append("\n".join(block))

    return sections


def collectFailureDiagnostics(bin_path, test_name, start_time_epoch):
    """Collect portable post-failure backtraces without OS-specific core collectors.

    1. Recovers any BACKTRACE(...) metadata from freshly written TAU profile
       files (works identically across distros and SLURM compute nodes).
    2. If a plain local core file ('core' or 'core.*') happens to exist in '.',
       runs gdb batch backtrace and archives it. Stays silent otherwise.
    """
    bt_sections = _extract_profile_backtraces(start_time_epoch)
    if bt_sections:
        print(
            "<details open><summary><b>TAU Profile Backtrace(s)</b></summary><pre>\n"
            + html.escape("\n\n".join(bt_sections))
            + "\n</pre></details>"
        )
        sys.stdout.flush()

    local_cores = []
    try:
        for fname in sorted(os.listdir(".")):
            if not (fname == "core" or fname.startswith("core.")):
                continue
            if not os.path.isfile(fname):
                continue
            try:
                if os.path.getmtime(fname) < start_time_epoch - 2.0:
                    continue
            except OSError:
                continue
            local_cores.append(fname)
    except OSError:
        local_cores = []

    if not local_cores:
        return

    abs_bin_path = os.path.abspath(bin_path)
    arch_dir = f"CORES.{test_name}.{int(start_time_epoch)}"
    os.makedirs(arch_dir, exist_ok=True)
    has_gdb = bool(shutil.which("gdb"))

    for core in local_cores:
        core_path = os.path.join(arch_dir, core)
        try:
            shutil.move(core, core_path)
        except OSError:
            continue
        if has_gdb:
            system(
                f'gdb --batch --quiet -ex "set pagination off" '
                f'-ex "thread apply all bt" '
                f'{shlex.quote(abs_bin_path)} {shlex.quote(core_path)}',
                timeout=60,
                reportError=False,
                reportTime=False,
            )

def _run_check_cmd(command, timeout=30, summary_label=None):
    """Run a shell command with active spackEnv, log it to HTML, and return
    (returncode, combined_output, timed_out).

    Kills the entire child process group on timeout so hung launchers (srun,
    mpirun) do not linger in the background.
    """
    full_command = f"{spackEnv} {command}" if spackEnv else command
    label = summary_label or f"{os.getcwd()}> {command}"
    print("<details><summary><b>" + html.escape(label) + "</b></summary><pre>")
    sys.stdout.flush()

    proc = subprocess.Popen(
        full_command,
        shell=True,
        executable="/bin/bash",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout if timeout > 0 else None)
        retval = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = proc.communicate()
        out = (out or "") + f"\n[TIMEOUT after {timeout}s]"
        retval = 124

    if out:
        print(html.escape(out.rstrip("\n")))
    print("</pre></details>")
    sys.stdout.flush()
    return retval, out or "", timed_out


def _summarize_cmd_error(out, timed_out, timeout):
    """Extract a concise, HTML-escaped one-line reason from command output."""
    if timed_out:
        return f"timed out after {timeout}s"
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if not lines:
        return "no output"
    keywords = ("error", "fatal", "unable", "failed", "cannot", "not found",
                "denied", "invalid", "undefined", "refused", "rejected",
                "impossible", "down", "drain")
    preferred = [ln for ln in lines if any(k in ln.lower() for k in keywords)]
    snippet = " | ".join((preferred or lines)[-2:])
    if len(snippet) > 300:
        snippet = snippet[:297] + "..."
    return html.escape(snippet)


def _split_cmd_tokens(cmd_str):
    """Tokenise a shell launcher prefix string safely."""
    if not cmd_str or not cmd_str.strip():
        return []
    try:
        return shlex.split(cmd_str)
    except ValueError:
        return cmd_str.split()


def _extract_launcher(cmd_str, fallback=""):
    """Return the executable token from a launcher string (e.g. 'srun', 'mpirun')."""
    tokens = _split_cmd_tokens(cmd_str)
    return tokens[0] if tokens else (fallback or "").strip()


def _extract_slurm_partition(cmd_str):
    """Extract the partition name from -p/--partition flags in a launcher command."""
    tokens = _split_cmd_tokens(cmd_str)
    for i, tok in enumerate(tokens):
        if tok in ("-p", "--partition") and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith("--partition="):
            return tok.split("=", 1)[1]
        if tok.startswith("-p") and len(tok) > 2:
            return tok[2:]
    return None


def _extract_mpi_ranks(cmd_str):
    """Extract the requested MPI rank count (-n, -np, --ntasks) from a launcher command."""
    tokens = _split_cmd_tokens(cmd_str)
    for i, tok in enumerate(tokens):
        if tok in ("-n", "-np", "--ntasks") and i + 1 < len(tokens):
            if tokens[i + 1].isdigit():
                return int(tokens[i + 1])
        elif tok.startswith("--ntasks="):
            val = tok.split("=", 1)[1]
            if val.isdigit():
                return int(val)
        elif tok.startswith("-np") and tok[3:].isdigit():
            return int(tok[3:])
        elif tok.startswith("-n") and len(tok) > 2 and tok[2:].isdigit():
            return int(tok[2:])
    return None


def _inject_srun_flags(cmd_str, extra_flags):
    """Insert extra srun flags immediately after the leading 'srun' token."""
    tokens = _split_cmd_tokens(cmd_str)
    if not tokens:
        return cmd_str
    injected = []
    for flag in extra_flags:
        flag_key = flag.split("=", 1)[0]
        if any(t == flag_key or t.startswith(flag_key + "=") for t in tokens):
            continue
        injected.append(flag)
    return " ".join(shlex.quote(t) for t in ([tokens[0]] + injected + tokens[1:]))


def _mpi_c_compiler_candidates(config):
    """Return ordered MPI C compiler wrapper candidates for this platform config."""
    base_cfg = getattr(config, "baseConfig", "") or ""
    m = re.search(r'(?<![a-zA-Z0-9_])-cc=(\S+)', base_cfg)
    cc_val = m.group(1) if m else ""
    if config.arch == "craycnl" or cc_val == "cc":
        return ["cc", "mpicc"]
    if cc_val in ("icx", "icc") or "-c++=icpx" in base_cfg:
        return ["mpiicx", "mpiicc", "mpicc"]
    return ["mpicc", "mpiicx", "mpiicc"]


_MPI_SANITY_SRC = r"""#include <mpi.h>
#include <stdio.h>

int main(int argc, char **argv) {
    int rank = -1, size = -1;
    if (MPI_Init(&argc, &argv) != MPI_SUCCESS) {
        fprintf(stderr, "MPI_Init failed\n");
        return 1;
    }
    MPI_Comm_rank(MPI_COMM_WORLD, &rank);
    MPI_Comm_size(MPI_COMM_WORLD, &size);
    MPI_Barrier(MPI_COMM_WORLD);
    if (rank == 0) {
        printf("TAU_MPI_SANITY_OK size=%d\n", size);
        fflush(stdout);
    }
    MPI_Finalize();
    return 0;
}
"""


def checkSlurmAvailability(config, check_mpi=True, check_seq=True):
    """Check that SLURM nodes and immediate job allocations work before building TAU.

    Triggers whenever 'srun' is used in mpiBefore or seqBefore — whether or not
    an explicit '-p <partition>' flag is present (when omitted, checks the
    cluster's default partition).  Uses the actual srun flags (including -n)
    with --immediate=15 so queued/starved allocations fail fast with a clear
    diagnostic instead of timing out every test.

    Returns None on success.  When an mpiBefore check fails, records the error
    via error() and returns a concise skip-reason string so the caller can skip
    MPI tests and continue running non-MPI tests.  A failing seqBefore check
    still aborts because even sequential tests depend on seqBefore.
    """
    slurm_cmds = []
    if check_mpi and os.path.basename(_extract_launcher(config.mpiBefore)) == "srun":
        slurm_cmds.append(("mpiBefore", config.mpiBefore.strip()))
    if check_seq and os.path.basename(_extract_launcher(config.seqBefore)) == "srun":
        slurm_cmds.append(("seqBefore", config.seqBefore.strip()))

    if not slurm_cmds:
        return None

    sinfo_rc, _, _ = _run_check_cmd("which sinfo", timeout=15)
    has_sinfo = (sinfo_rc == 0)

    seen_cmds = set()
    for label, cmd_str in slurm_cmds:
        if cmd_str in seen_cmds:
            continue
        seen_cmds.add(cmd_str)
        partition = _extract_slurm_partition(cmd_str)
        part_desc = f"partition '{partition}'" if partition else "default partition (no -p specified)"
        output(f"Checking SLURM availability for {label} ({part_desc})")

        if has_sinfo:
            if partition:
                rc, out, to = _run_check_cmd(
                    f"sinfo -p {shlex.quote(partition)} -h -t idle,alloc,mixed,reserved -o '%n'",
                    timeout=30,
                )
                usable = (rc == 0 and bool(out.strip()))
            else:
                rc, out, to = _run_check_cmd(
                    "sinfo -h -t idle,alloc,mixed,reserved -o '%P %n'",
                    timeout=30,
                )
                usable = (
                    rc == 0
                    and any("*" in ln.split()[0] for ln in out.splitlines() if ln.strip())
                )
            if not usable:
                diag_cmd = f"sinfo -p {shlex.quote(partition)}" if partition else "sinfo"
                _run_check_cmd(diag_cmd, timeout=15)
                reason = _summarize_cmd_error(out, to, 30) if (rc != 0 or to) else "all nodes down/drained/offline or partition unavailable"
                if label == "mpiBefore" and not check_seq:
                    error(
                        f"SLURM sanity check failed: no usable nodes in {part_desc} "
                        f"for {label}='{html.escape(cmd_str)}' ({reason}) — skipping MPI tests and continuing!"
                    )
                    return f"SLURM sanity check failed on {part_desc}: {reason}"
                error(
                    f"SLURM sanity check failed: no usable nodes in {part_desc} "
                    f"for {label}='{html.escape(cmd_str)}' ({reason}) — aborting before building TAU!"
                )
                end(-1)

        probe_cmd = _inject_srun_flags(
            cmd_str, ["--job-name=tau_health_check", "--immediate=15"]
        ) + " true"
        rc, out, to = _run_check_cmd(probe_cmd, timeout=45)
        if to or rc != 0:
            diag_sinfo = f"sinfo -p {shlex.quote(partition)}" if partition else "sinfo"
            _run_check_cmd(diag_sinfo, timeout=15)
            _run_check_cmd(
                "squeue -h -o '%.10i %.9P %.12j %.10u %.2t %.10M %.4D %R' | head -n 20",
                timeout=15,
            )
            reason = _summarize_cmd_error(out, to, 45)
            if label == "mpiBefore" and not check_seq:
                error(
                    f"SLURM sanity check failed on {part_desc}: '{html.escape(probe_cmd)}' "
                    f"failed (rc={rc}: {reason}) — skipping MPI tests and continuing!"
                )
                return f"SLURM sanity check failed on {part_desc}: {reason}"
            error(
                f"SLURM sanity check failed on {part_desc}: '{html.escape(probe_cmd)}' "
                f"failed (rc={rc}: {reason}) — aborting before building TAU!"
            )
            end(-1)

        output(f"SLURM check passed for {label} ({part_desc}).")

    return None


def checkMpiSanity(config, buildApps):
    """Run a fast pre-build sanity check for SLURM and MPI after environment setup.

    Verifies:
      1. The configured launcher (from mpiBefore/seqBefore) exists in PATH.
      2. Any SLURM launcher (with or without -p) has usable nodes and can
         allocate tasks immediately (--immediate=15).
      3. An MPI C compiler exists, compiles/links a minimal MPI_Init/MPI_Barrier
         program, and the configured MPI launcher runs it with the expected
         communicator size (catching broken PMI/PMIx singletons, fabric/OFI
         misconfigurations, missing shared libraries, or hung launchers).

    Returns buildApps unchanged on success.  When a SLURM-backed MPI check fails,
    records the error via error() and returns buildApps with all MPI tests
    skipped so non-MPI tests still build and run.  Non-SLURM MPI sanity failures
    abort via error() + end(-1).  Skipped when no MPI or SLURM tests are
    scheduled (e.g. --tests filtering to serial tests or minimal=True).
    """
    needs_mpi = bool((config.mpi or "").strip()) and any(
        (mpi in tc.arguments) or any(t.useMPI for t in tc.tests)
        for tc in buildApps
    )
    seq_launcher = _extract_launcher(config.seqBefore)
    mpi_launcher = _extract_launcher(config.mpiBefore, config.mpiCommand) if needs_mpi else ""
    seq_uses_slurm = (os.path.basename(seq_launcher) == "srun") if seq_launcher else False
    mpi_uses_slurm = (os.path.basename(mpi_launcher) == "srun") if mpi_launcher else False

    if not needs_mpi and not seq_uses_slurm:
        output("No MPI or SLURM tests scheduled — skipping MPI/SLURM sanity check.")
        return buildApps

    outputHeader("Pre-build MPI / Launcher Sanity Check")

    # 1. Verify required launcher executable(s) exist in PATH.
    for role, launcher, raw_cmd in [
        ("MPI launcher", mpi_launcher, config.mpiBefore),
        ("sequential launcher", seq_launcher if seq_uses_slurm else "", config.seqBefore),
    ]:
        if not launcher:
            continue
        rc, out, to = _run_check_cmd(f"which {shlex.quote(launcher)}", timeout=15)
        if to or rc != 0:
            reason = _summarize_cmd_error(out, to, 15)
            if role == "MPI launcher" and mpi_uses_slurm and not seq_uses_slurm:
                error(
                    f"MPI sanity check failed: {role} '{html.escape(launcher)}' "
                    f"(from '{html.escape(raw_cmd)}') not found in PATH ({reason}) "
                    "— skipping MPI tests and continuing!"
                )
                return skip_mpi_tests(
                    buildApps,
                    f"SLURM launcher '{launcher}' not found in PATH",
                    record_skips=_SKIPPED_TESTS,
                )
            error(
                f"MPI sanity check failed: {role} '{html.escape(launcher)}' "
                f"(from '{html.escape(raw_cmd)}') not found in PATH ({reason}) "
                "— aborting before building TAU!"
            )
            end(-1)

    # 2. Verify SLURM availability & immediate allocation (handles default partition too).
    if mpi_uses_slurm or seq_uses_slurm:
        slurm_fail = checkSlurmAvailability(
            config, check_mpi=mpi_uses_slurm, check_seq=seq_uses_slurm
        )
        if slurm_fail is not None:
            return skip_mpi_tests(buildApps, slurm_fail, record_skips=_SKIPPED_TESTS)

    if not needs_mpi:
        return buildApps

    # 3. Locate an MPI C compiler wrapper.
    candidates = _mpi_c_compiler_candidates(config)
    mpicc = ""
    for cand in candidates:
        rc, _, _ = _run_check_cmd(f"which {shlex.quote(cand)}", timeout=15)
        if rc == 0:
            mpicc = cand
            break
    if not mpicc:
        error(
            f"MPI sanity check failed: no MPI C compiler found in PATH "
            f"(tried: {', '.join(candidates)}) — aborting before building TAU!"
        )
        end(-1)

    # 4. Compile & run a minimal MPI smoke test inside TEST_ROOT (shared FS on clusters).
    base_dir = TEST_ROOT if (TEST_ROOT and os.path.isdir(TEST_ROOT)) else None
    tmpdir = tempfile.mkdtemp(prefix=".tau_mpi_sanity_", dir=base_dir)
    started_mpi_daemon = False
    try:
        src_path = os.path.join(tmpdir, "mpi_sanity.c")
        bin_path = os.path.join(tmpdir, "mpi_sanity")
        with open(src_path, "w") as sf:
            sf.write(_MPI_SANITY_SRC)

        compile_cmd = f"{shlex.quote(mpicc)} {shlex.quote(src_path)} -o {shlex.quote(bin_path)}"
        rc, out, to = _run_check_cmd(compile_cmd, timeout=60)
        if to or rc != 0:
            reason = _summarize_cmd_error(out, to, 60)
            error(
                f"MPI sanity check failed: could not compile/link minimal MPI program "
                f"with '{html.escape(mpicc)}' (rc={rc}: {reason}) — aborting before building TAU!"
            )
            end(-1)

        if config.mpiStartup:
            rc, out, to = _run_check_cmd(config.mpiStartup, timeout=60)
            if to or rc != 0:
                reason = _summarize_cmd_error(out, to, 60)
                error(
                    f"MPI sanity check failed: mpiStartup '{html.escape(config.mpiStartup)}' "
                    f"failed (rc={rc}: {reason}) — aborting before building TAU!"
                )
                end(-1)
            started_mpi_daemon = True

        mpi_prefix = config.mpiBefore.strip()
        if mpi_uses_slurm:
            mpi_prefix = _inject_srun_flags(
                mpi_prefix, ["--job-name=tau_mpi_sanity", "--immediate=15"]
            )
        env_str = getEnvString(config)
        env_part = f" --env {env_str}" if env_str else ""
        after_part = f" {config.mpiAfter.strip()}" if config.mpiAfter.strip() else ""
        launch_cmd = f"{mpi_prefix}{env_part} {shlex.quote(bin_path)}{after_part}".strip()

        rc, out, to = _run_check_cmd(launch_cmd, timeout=60)
        if to:
            if mpi_uses_slurm:
                error(
                    f"MPI sanity check failed: '{html.escape(launch_cmd)}' timed out after 60s "
                    "— SLURM MPI launch or MPI_Barrier hung; skipping MPI tests and continuing!"
                )
                return skip_mpi_tests(
                    buildApps,
                    "SLURM MPI sanity check timed out after 60s",
                    record_skips=_SKIPPED_TESTS,
                )
            error(
                f"MPI sanity check failed: '{html.escape(launch_cmd)}' timed out after 60s "
                "— MPI launch or MPI_Barrier hung; aborting before building TAU!"
            )
            end(-1)
        if rc != 0:
            reason = _summarize_cmd_error(out, to, 60)
            if mpi_uses_slurm:
                error(
                    f"MPI sanity check failed: '{html.escape(launch_cmd)}' exited with code {rc} "
                    f"({reason}) — skipping MPI tests and continuing!"
                )
                return skip_mpi_tests(
                    buildApps,
                    f"SLURM MPI sanity check failed (rc={rc}: {reason})",
                    record_skips=_SKIPPED_TESTS,
                )
            error(
                f"MPI sanity check failed: '{html.escape(launch_cmd)}' exited with code {rc} "
                f"({reason}) — aborting before building TAU!"
            )
            end(-1)

        matches = re.findall(r"TAU_MPI_SANITY_OK size=(\d+)", out)
        if not matches:
            error(
                f"MPI sanity check failed: '{html.escape(launch_cmd)}' exited 0 but did not "
                "emit expected MPI_Init/MPI_Barrier output — aborting before building TAU!"
            )
            end(-1)
        if len(matches) > 1:
            error(
                f"MPI sanity check failed: expected 1 rank-0 message from '{html.escape(launch_cmd)}' "
                f"but saw {len(matches)} (sizes={matches}) — launcher is spawning independent "
                "singleton processes instead of a unified MPI communicator (PMI/PMIx mismatch?); "
                "aborting before building TAU!"
            )
            end(-1)

        actual_size = int(matches[0])
        expected_ranks = _extract_mpi_ranks(config.mpiBefore)
        if expected_ranks and expected_ranks > 1 and actual_size != expected_ranks:
            error(
                f"MPI sanity check failed: requested {expected_ranks} ranks via "
                f"'{html.escape(config.mpiBefore)}' but MPI_Comm_size reported {actual_size} "
                "— aborting before building TAU!"
            )
            end(-1)

        output(
            f"MPI sanity check passed: {mpicc} + '{html.escape(config.mpiBefore.strip())}' "
            f"executed {actual_size} rank(s) cleanly."
        )
        return buildApps
    finally:
        if started_mpi_daemon and config.mpiShutdown:
            _run_check_cmd(config.mpiShutdown, timeout=30)
        shutil.rmtree(tmpdir, ignore_errors=True)


_PYTHON_SANITY_PROBE = r"""
import json, os, sys, sysconfig

incdir = sysconfig.get_config_var("INCLUDEPY") or ""
libdir = sysconfig.get_config_var("LIBDIR") or ""
suffix = sysconfig.get_config_var("SHLIB_SUFFIX")
if suffix is None:
    ext = sysconfig.get_config_var("SHLIB_EXT")
    suffix = ext.strip('"') if ext else ""
libname = sysconfig.get_config_var("LDLIBRARY") or ""
if suffix and libname.endswith(".a"):
    libname = libname[:-2] + suffix
if sysconfig.get_config_var("PYTHONFRAMEWORK"):
    dylib = "libpython%s%s.dylib" % (
        sysconfig.get_config_var("VERSION") or "",
        sysconfig.get_config_var("ABIFLAGS") or "",
    )
    if libdir and os.path.exists(os.path.join(libdir, dylib)):
        libname = dylib

has_headers = bool(incdir and os.path.isfile(os.path.join(incdir, "Python.h")))
libpath = os.path.join(libdir, libname) if (libdir and libname) else ""
has_shared_libpython = bool(libpath and os.path.isfile(libpath))

print("TAU_PY_SANITY=" + json.dumps({
    "executable": sys.executable,
    "realpath": os.path.realpath(sys.executable),
    "version": "%d.%d.%d" % sys.version_info[:3],
    "major_minor": [sys.version_info[0], sys.version_info[1]],
    "incdir": incdir,
    "has_headers": has_headers,
    "libpath": libpath,
    "has_shared_libpython": has_shared_libpython,
    "can_pstubs": list(sys.version_info[:2]) >= [3, 12],
}))
""".strip()


def _extract_python_configure_spec(python_opts):
    """Parse config.python flags to determine which interpreter TAU configure uses.

    Returns (mode, explicit_interp) where mode is one of:
      'explicit' (-python=<interp> or -python3=<interp>),
      'python3'  (-python3),
      'python'   (-python, which falls back to python3 if python is absent).
    """
    tokens = _split_cmd_tokens(python_opts)
    mode = "python"
    explicit = ""
    for tok in tokens:
        if tok.startswith("-python3="):
            mode, explicit = "explicit", tok.split("=", 1)[1]
        elif tok.startswith("-python="):
            mode, explicit = "explicit", tok.split("=", 1)[1]
        elif tok == "-python3":
            mode, explicit = "python3", ""
        elif tok == "-python":
            mode, explicit = "python", ""
    return mode, explicit


def _probe_python_interpreter(interp_cmd, label):
    """Run _PYTHON_SANITY_PROBE under interp_cmd via _run_check_cmd (with spackEnv).

    Returns (info_dict, error_reason).  info_dict is None on failure.
    """
    probe_cmd = f"{shlex.quote(interp_cmd)} -c {shlex.quote(_PYTHON_SANITY_PROBE)}"
    rc, out, to = _run_check_cmd(probe_cmd, timeout=30, summary_label=label)
    if to or rc != 0:
        return None, _summarize_cmd_error(out, to, 30)
    for ln in reversed(out.splitlines()):
        if ln.startswith("TAU_PY_SANITY="):
            try:
                return json.loads(ln[len("TAU_PY_SANITY="):]), ""
            except ValueError as exc:
                return None, f"malformed probe JSON: {exc}"
    return None, "probe exited 0 without TAU_PY_SANITY marker"


def checkPythonSanity(config, buildApps):
    """Run a fast pre-build Python sanity check after environment setup.

    Verifies:
      1. The Python interpreter TAU's ./configure will select exists and runs.
      2. When libpython tests (use_libpython=True) will run via 'python3', the
         configure-time interpreter and runtime 'python3' share the same
         Python major.minor ABI, and Python.h + a shared libpython are present.
      3. At least one TAU Python instrumentation mode (shared libpython or
         pstubs for Python >= 3.12) is buildable.

    Aborts immediately via error() + end(-1) before building TAU if any check
    fails.  Skipped when no Python configuration is scheduled.
    """
    needs_python = bool((config.python or "").strip()) and any(
        (python in tc.arguments) for tc in buildApps
    )
    if not needs_python:
        output("No Python tests scheduled — skipping Python sanity check.")
        return

    outputHeader("Pre-build Python Sanity Check")

    mode, explicit = _extract_python_configure_spec(config.python)
    if mode == "explicit":
        cfg_candidates = [explicit]
    elif mode == "python3":
        cfg_candidates = ["python3"]
    else:
        cfg_candidates = ["python", "python3"]

    cfg_interp = ""
    for cand in cfg_candidates:
        rc, out, to = _run_check_cmd(f"command -v {shlex.quote(cand)}", timeout=15)
        if not to and rc == 0 and out.strip():
            cfg_interp = out.strip().splitlines()[-1].strip()
            break

    if not cfg_interp:
        error(
            f"Python sanity check failed: no Python interpreter found in PATH "
            f"for config.python='{html.escape(config.python)}' "
            f"(tried: {', '.join(cfg_candidates)}) — aborting before building TAU!"
        )
        end(-1)

    cfg_info, err = _probe_python_interpreter(
        cfg_interp, f"Probe configure Python: {cfg_interp}"
    )
    if cfg_info is None:
        error(
            f"Python sanity check failed: could not query configure interpreter "
            f"'{html.escape(cfg_interp)}' ({err}) — aborting before building TAU!"
        )
        end(-1)

    has_libpython = cfg_info["has_headers"] and cfg_info["has_shared_libpython"]
    can_pstubs = cfg_info["can_pstubs"]

    # Check whether any scheduled Python test invokes 'python3' directly
    # (auto.py / manual.py) and satisfies configRequirements.
    runs_python3_tests = any(
        t.binName == "python3"
        and all(getattr(config, k, None) == v for k, v in t.configRequirements.items())
        for tc in buildApps if (python in tc.arguments)
        for t in tc.tests
    )

    if runs_python3_tests:
        rc, out, to = _run_check_cmd("command -v python3", timeout=15)
        if to or rc != 0 or not out.strip():
            reason = _summarize_cmd_error(out, to, 15)
            error(
                f"Python sanity check failed: 'python3' not found in PATH for "
                f"libpython tests ({reason}) — aborting before building TAU!"
            )
            end(-1)
        rt_interp = out.strip().splitlines()[-1].strip()

        if os.path.realpath(rt_interp) == cfg_info["realpath"]:
            rt_info = cfg_info
        else:
            rt_info, rt_err = _probe_python_interpreter(
                rt_interp, f"Probe runtime python3: {rt_interp}"
            )
            if rt_info is None:
                error(
                    f"Python sanity check failed: could not query runtime python3 "
                    f"'{html.escape(rt_interp)}' ({rt_err}) — aborting before building TAU!"
                )
                end(-1)

        if cfg_info["major_minor"] != rt_info["major_minor"]:
            error(
                f"Python sanity check failed: Python ABI mismatch between TAU configure "
                f"interpreter '{html.escape(cfg_interp)}' (Python {cfg_info['version']}) "
                f"and runtime python3 '{html.escape(rt_interp)}' (Python {rt_info['version']}) "
                "— aborting before building TAU!"
            )
            end(-1)

    if getattr(config, "use_libpython", False) and not has_libpython:
        missing = []
        if not cfg_info["has_headers"]:
            missing.append(f"Python.h in '{cfg_info['incdir']}'")
        if not cfg_info["has_shared_libpython"]:
            missing.append(f"shared library '{cfg_info['libpath'] or 'libpython'}'")
        error(
            f"Python sanity check failed: config.use_libpython=True requires headers and "
            f"shared libpython for '{html.escape(cfg_interp)}' (Python {cfg_info['version']}), "
            f"but missing: {html.escape(', '.join(missing))} — aborting before building TAU!"
        )
        end(-1)

    if not has_libpython and not can_pstubs:
        error(
            f"Python sanity check failed: '{html.escape(cfg_interp)}' (Python {cfg_info['version']}) "
            f"lacks shared libpython ('{html.escape(cfg_info['libpath'])}') and is < 3.12 "
            f"(required for pstubs) — aborting before building TAU!"
        )
        end(-1)

    output(
        f"Python sanity check passed: {html.escape(cfg_interp)} "
        f"(Python {cfg_info['version']}, "
        f"libpython={'yes' if has_libpython else 'no'}, "
        f"pstubs={'yes' if can_pstubs else 'no'})."
    )


def _is_salt_available():
    """Return True if 'saltfm' is available on PATH (respecting spackEnv)."""
    global _SALT_AVAILABLE
    if _SALT_AVAILABLE is None:
        rc, out, to = _run_check_cmd("command -v saltfm", timeout=15, summary_label="Probe saltfm")
        _SALT_AVAILABLE = (not to and rc == 0 and bool(out.strip()))
    return _SALT_AVAILABLE


def _is_llvm_plugin_available(tau_stub):
    """Return True if the active TAU stub built and installed the LLVM plugin."""
    shared_dir = _resolve_tau_shared_dir(tau_stub)
    if not shared_dir:
        return False
    plug_dir = os.path.join(shared_dir, "plugins", "lib")
    return os.path.isfile(os.path.join(plug_dir, "TAU_Profiling.so"))


def RunAllTests(config, buildApps):
    hasProf = True
    mpi_uses_slurm = (
        os.path.basename(_extract_launcher(config.mpiBefore, config.mpiCommand)) == "srun"
    )
    consecutive_slurm_q_timeouts = 0
    slurm_mpi_skip_reason = ""
#    if config.scorep == "" and ScorepConf in buildApps:
#        buildApps.remove(ScorepConf)

    for tauBuild in buildApps:
        if tauBuild.stub != "":
            # system("rm -f " + TAU_ROOT + "/include/Makefile") #This seems like a bad idea.
            # retv = system("ln -s " + tauBuild.stub + " " + TAU_ROOT + "/include/Makefile") #Why was this happening?
            # if retv != 0:
            #    continue
            if len(tauBuild.tests)<1:
                warning("No tests for tau configuration!")
            for tauTest in tauBuild.tests:
                if tauTest.useMPI and slurm_mpi_skip_reason:
                    output("Skipping " + _test_label(tauTest) + " (" + slurm_mpi_skip_reason + ")")
                    _record_skip(tauBuild.execArgs, tauTest, slurm_mpi_skip_reason)
                    continue
                # Skip tests whose configRequirements don't match the active config.
                unmet = [k for k, v in tauTest.configRequirements.items()
                         if getattr(config, k, None) != v]
                if unmet:
                    reason = "unmet config requirement(s): " + ", ".join(unmet)
                    output("Skipping " + _test_label(tauTest) + " (" + reason + ")")
                    _record_skip(tauBuild.execArgs, tauTest, reason)
                    continue
                # Skip tests whose stubRequirements are empty/absent in TAU_MAKEFILE.
                stub_reqs = getattr(tauTest, "stubRequirements", [])
                missing_stub_vars = [
                    v for v in stub_reqs
                    if not _read_tau_makefile_value(v, tauBuild.stub)
                ]
                if missing_stub_vars:
                    reason = "missing stub var(s): " + ", ".join(missing_stub_vars)
                    output("Skipping " + _test_label(tauTest) + " (" + reason + ")")
                    _record_skip(tauBuild.execArgs, tauTest, reason)
                    continue
                outputHeader("Testing " + _test_label(tauTest))
                cdres = chdir(_resolve_test_dir(tauTest))
                if cdres != 0:
                    error("Test directory not found! Aborting!")
                    continue
                if len(tauTest.tauBuilders)<1:
                    warning("No builders for tau test!")
                builder_profile_map = {}
                for tauTestBuild in tauTest.tauBuilders:
                    if tauTest.useTauComp == False and tauTestBuild is not DefaultTauBuild:
                        output("Build doesn't recognize TAU_OPTIONS. Skipping")
                        continue
                    if getattr(tauTestBuild, "requiresSalt", False) and not _is_salt_available():
                        output("Skipping " + tauTestBuild.name + " (saltfm not found in PATH)")
                        continue
                    if getattr(tauTestBuild, "requiresLLVMPlugin", False) and not _is_llvm_plugin_available(tauBuild.stub):
                        output("Skipping " + tauTestBuild.name + " (TAU LLVM plugin not built for stub)")
                        continue

                    output("Building " + tauTest.buildDir + " with: " +
                           tauTestBuild.name, "2", "purple")
                    #             " ".join(tauTestBuild.tauOptions),"2","purple")
                    tauTestBuild.setTauOptions(config, tauBuild.stub)
                    system("env | grep -i tau")

                    if config.tauMake != "make" and tauTest.buildCommand.find(config.tauMake) == -1:
                        tauTest.buildCommand = tauTest.buildCommand.replace(
                            "make", config.tauMake)

                    buildRet = system(tauTest.buildCommand)
                    if buildRet == 0:
                        if tauTest.buildDir != tauTest.binDir:
                            chdir(tauTest.buildDir)
                        baseCommand = tauTest.binName + " " + tauTest.arguments
                        if len(tauTest.tauExec)<1:
                            warning("No executors for tau build!")
                        for tauExec in tauTest.tauExec:
                            if (not config.useTauExec) and tauExec.useTauExec:
                                continue
                            if (not config.useEBS) and tauExec.useEBS:
                                continue
                            if getattr(tauExec, "requiresCudaPcSampling", False) and not getattr(config, "cuda_pc_sampling", False):
                                output("Skipping " + tauExec.name + " (cuda_pc_sampling not enabled on config)")
                                continue
                            if getattr(tauExec, "requiresRocmPcSampling", False) and not getattr(config, "rocm_pc_sampling", False):
                                output("Skipping " + tauExec.name + " (rocm_pc_sampling not enabled on config)")
                                continue
                            if(config.gomp and openmp in tauBuild.arguments):
                                tauExec.gomp = True
                            else:
                                tauExec.gomp = False
                            execCom = tauExec.tauExecCommands(
                                tauBuild.execArgs, tauTestBuild.isShared)
                            output("Tau Exec as:" + tauExec.name)
                            command = execCom + " " + baseCommand
                            if len(tauTest.tauEnv) <1:
                                warning("No run environments for executor!")
                            for envSet in tauTest.tauEnv:
                                if not envSet.isCompatibleWith(tauTest, config):
                                    continue
                                if getattr(envSet, "noExecOnly", False) and tauExec.useTauExec:
                                    continue
                                if getattr(envSet, "ebsOnly", False) and not tauExec.useEBS:
                                    continue
                                if getattr(envSet, "memOnly", False) and not tauExec.useMemory:
                                    continue
                                if getattr(envSet, "noPcSampling", False) and getattr(tauExec, "isGpuPcSampling", False):
                                    continue
                                req_plugin = getattr(envSet, "requiredPluginFile", "")
                                if req_plugin:
                                    sdir = _resolve_tau_shared_dir(tauBuild.stub)
                                    if not (sdir and os.path.isfile(os.path.join(sdir, req_plugin))):
                                        output("Skipping " + envSet.name +
                                               " (plugin not built: " + req_plugin + ")")
                                        continue

                                resolvedEnv = _resolve_dynamic_env_dict(
                                    envSet.resolveFor(config, tauExec), tauBuild.stub
                                )
                                if getattr(envSet, "usePapiFpMetric", False):
                                    fp_preset = _probe_papi_fp_preset(config)
                                    if not fp_preset:
                                        output("Skipping " + envSet.name +
                                               " (neither PAPI_DP_OPS nor PAPI_FP_OPS available on host)")
                                        continue
                                    resolvedEnv["TAU_METRICS"] = "TIME:" + fp_preset
                                hasTrace = resolvedEnv.get("TAU_TRACE", "1") != "0"

                                runres = 0
                                testName = tauBuild.execArgs + "_" + tauTest.buildDir + "_" + \
                                    tauTestBuild.name + "_" + tauExec.name + "_" + envSet.name
                                testType = {"tau_exec_args": tauBuild.execArgs, "test_application": tauTest.buildDir,
                                            "tau_build_name": tauTestBuild.name, "tau_exec_name": tauExec.name, "tau_env_name": envSet.name}
                                testName = testName.replace('/', '-')
                                #outputHeader("Running " + tauTest.buildDir + " with " + testName)
                                outputHeader("Running " + tauTest.buildDir + "(" + tauTestBuild.name + ") with:" + envSet.name + ", " + tauExec.name + ", " + tauBuild.execArgs)
                                envSet.setTauRunEnvironment(config, resolvedEnv)
                                resolvedTestEnv = resolveTestEnvironment(tauTest)
                                if dyninst in tauBuild.arguments:
                                    if getattr(config, "dyninst_lib_path", ""):
                                        resolvedTestEnv.setdefault(
                                            "TAU_DYNINST_LIB_PATH", config.dyninst_lib_path
                                        )
                                    if getattr(config, "dyninst_rt_lib", ""):
                                        resolvedTestEnv.setdefault(
                                            "DYNINSTAPI_RT_LIB", config.dyninst_rt_lib
                                        )
                                for var, val in resolvedTestEnv.items():
                                    setEnviron(var, val, config)
                                FullClean()
                                #runs=10
                                test_start_time = datetime.datetime.now().timestamp()
                                expected_stdout = getattr(tauTest, "expectedStdout", "")
                                negProfileWarnings = {
                                    "marker": _TAU_NEG_PROFILE_WARNING_MARKER,
                                    "count": 0,
                                    "samples": [],
                                    "expected_marker": expected_stdout,
                                    "expected_found": False,
                                    "capture_prefix": "TAU_OVERHEAD_SAMPLE=",
                                    "captured_lines": [],
                                }
                                extra_args = getattr(envSet, "extraArgs", "")
                                run_command = f"{command} {extra_args}".strip() if extra_args else command
                                run_timeout = getattr(tauTest, "timeout", 180)
                                for x in range(1):
                                    if(tauTest.useMPI):
                                        runres = executeMpi(
                                            run_command, config,
                                            warningCapture=negProfileWarnings,
                                            timeout=run_timeout)
                                    else:
                                        runres = executeSequential(
                                            run_command, config,
                                            warningCapture=negProfileWarnings,
                                            timeout=run_timeout)
                                    if (runres != 0):
                                        break
                                if(runres == 0): # and tauBuild != ScorepConf):
                                    for cap_ln in negProfileWarnings.get("captured_lines", []):
                                        parsed_oh = overhead_tracker.parse_sample_line(cap_ln)
                                        if parsed_oh is not None:
                                            _OVERHEAD_SAMPLES[parsed_oh["mode"]] = parsed_oh
                                    if expected_stdout and not negProfileWarnings.get("expected_found"):
                                        error(
                                            f"Expected stdout sentinel '{html.escape(expected_stdout)}' "
                                            f"not seen for {testName}!"
                                        )
                                    output("Examining Output")
                                    useXml = False
                                    if TAU_PROFILE_FORMAT in resolvedEnv and resolvedEnv[TAU_PROFILE_FORMAT] == "merged":
                                        useXml = True
                                    expectProf = getattr(tauTest, "expectProfile", True) and (
                                        resolvedEnv.get("TAU_PROFILE", "1") != "0"
                                    )
                                    CheckOutput(
                                        config, hasTrace, expectProf, useXml, testName, testType,
                                        resolvedEnv=resolvedEnv,
                                        negProfileWarnings=negProfileWarnings,
                                        expectMpiTrace=tauTest.useMPI,
                                        traceExpectedFuncs=getattr(tauTest, "traceExpectedFuncs", None))
                                    if getattr(tauTest, "requireSamples", False) and tauExec.useEBS:
                                        _check_ebs_samples_present(useXml, testName)
                                    io_mem_mode = getattr(tauTest, "ioMemVerify", "")
                                    if io_mem_mode and tauExec.useMemory:
                                        _check_io_mem_accuracy(
                                            io_mem_mode, resolvedEnv, extra_args, useXml, testName
                                        )
                                    papi_mode = getattr(tauTest, "papiVerify", "")
                                    if papi_mode:
                                        eff_papi_mode = "fp" if getattr(envSet, "usePapiFpMetric", False) else papi_mode
                                        _check_papi_accuracy(
                                            eff_papi_mode, config, resolvedEnv, useXml, testName
                                        )
                                    gpu_backend = getattr(tauTest, "gpuVerify", "")
                                    if gpu_backend and not getattr(tauExec, "isGpuPcSampling", False):
                                        ok_g, sum_g, fail_g, warn_g = correctness_checks.validate_gpu_accuracy(
                                            gpu_backend,
                                            extra_args=extra_args,
                                            resolved_env=resolvedEnv,
                                            use_xml=useXml,
                                        )
                                        _report_check_result(ok_g, sum_g, fail_g, warn_g, testName)
                                    if getattr(tauTest, "requireGpuPcSamples", False) and getattr(tauExec, "isGpuPcSampling", False):
                                        pc_backend = getattr(tauExec, "gpuBackend", "") or gpu_backend
                                        ok_pc, sum_pc, fail_pc, warn_pc = correctness_checks.validate_gpu_pc_samples(
                                            pc_backend, use_xml=useXml
                                        )
                                        _report_check_result(ok_pc, sum_pc, fail_pc, warn_pc, testName)
                                    gpu_mr_backend = getattr(tauTest, "gpuMultiRankVerify", "")
                                    if gpu_mr_backend:
                                        ok_mr, sum_mr, fail_mr, warn_mr = correctness_checks.validate_gpu_multirank(
                                            gpu_mr_backend, use_xml=useXml
                                        )
                                        _report_check_result(ok_mr, sum_mr, fail_mr, warn_mr, testName)
                                    if getattr(tauTest, "mpiMsgVerify", False):
                                        ok_m, sum_m, fail_m, warn_m = correctness_checks.validate_mpi_message_accuracy(
                                            resolved_env=resolvedEnv, use_xml=useXml
                                        )
                                        _report_check_result(ok_m, sum_m, fail_m, warn_m, testName)
                                    if getattr(tauTest, "selectVerify", False):
                                        ok_s, sum_s, fail_s, warn_s = correctness_checks.validate_select_accuracy(
                                            tauTestBuild.name,
                                            resolved_env=resolvedEnv,
                                            use_xml=useXml,
                                            compiler_supports_gnu_exclude=_compiler_supports_gnu_exclude(tauBuild.stub),
                                        )
                                        _report_check_result(ok_s, sum_s, fail_s, warn_s, testName)
                                    if getattr(tauTest, "throttleVerify", False):
                                        ok_t, sum_t, fail_t, warn_t = correctness_checks.validate_throttle_accuracy(
                                            use_xml=useXml
                                        )
                                        _report_check_result(ok_t, sum_t, fail_t, warn_t, testName)
                                    if getattr(tauTest, "phaseVerify", False):
                                        ok_ph, sum_ph, fail_ph, warn_ph = correctness_checks.validate_phase_profiles(
                                            use_xml=useXml
                                        )
                                        _report_check_result(ok_ph, sum_ph, fail_ph, warn_ph, testName)
                                    if getattr(tauTest, "openmpVerify", False):
                                        ok_o, sum_o, fail_o, warn_o = correctness_checks.validate_openmp_profiles(
                                            resolved_env=resolvedEnv, use_xml=useXml
                                        )
                                        _report_check_result(ok_o, sum_o, fail_o, warn_o, testName)
                                    py_verify = getattr(tauTest, "pythonVerify", "")
                                    if py_verify:
                                        ok_py, sum_py, fail_py, warn_py = correctness_checks.validate_python_profiles(
                                            py_verify, use_xml=useXml
                                        )
                                        _report_check_result(ok_py, sum_py, fail_py, warn_py, testName)
                                    if getattr(tauTest, "dyninstVerify", False):
                                        ok_d, sum_d, fail_d, warn_d = correctness_checks.validate_dyninst_profiles(
                                            use_xml=useXml
                                        )
                                        _report_check_result(ok_d, sum_d, fail_d, warn_d, testName)
                                    exp_thr_per_rank = getattr(tauTest, "expectedThreadsPerRank", 0)
                                    if exp_thr_per_rank > 0:
                                        ok_mt, sum_mt, fail_mt, warn_mt = correctness_checks.validate_mpi_thread_counts(
                                            expected_per_rank=exp_thr_per_rank,
                                            use_xml=useXml,
                                        )
                                        _report_check_result(ok_mt, sum_mt, fail_mt, warn_mt, testName)
                                    if getattr(tauTest, "ompColdStartVerify", False):
                                        ok_oc, sum_oc, fail_oc, warn_oc = correctness_checks.validate_omp_cold_start(
                                            resolved_env=resolvedEnv,
                                            use_xml=useXml,
                                        )
                                        _report_check_result(ok_oc, sum_oc, fail_oc, warn_oc, testName)
                                    if getattr(tauTest, "lifecycleMemVerify", False) and tauExec.useMemory:
                                        ok_lm, sum_lm, fail_lm, warn_lm = correctness_checks.validate_lifecycle_mem_check(
                                            use_xml=useXml
                                        )
                                        _report_check_result(ok_lm, sum_lm, fail_lm, warn_lm, testName)
                                    if getattr(tauTest, "shlibBfdVerify", False):
                                        ok_sb, sum_sb, fail_sb, warn_sb = correctness_checks.validate_shlib_bfd_profiles(
                                            use_xml=useXml
                                        )
                                        _report_check_result(ok_sb, sum_sb, fail_sb, warn_sb, testName)
                                    llvm_mi_mode = getattr(tauTest, "llvmMinInstVerify", "")
                                    if llvm_mi_mode:
                                        ok_mi, sum_mi, fail_mi, warn_mi = correctness_checks.validate_llvm_min_inst_check(
                                            llvm_mi_mode, use_xml=useXml
                                        )
                                        _report_check_result(ok_mi, sum_mi, fail_mi, warn_mi, testName)
                                    ok_rf, sum_rf, fail_rf, warn_rf = correctness_checks.validate_runtime_feature_env(
                                        envSet.name, resolved_env=resolvedEnv, use_xml=useXml
                                    )
                                    _report_check_result(ok_rf, sum_rf, fail_rf, warn_rf, testName)
                                    # Track for cross-builder comparison after all builders run.
                                    if _PROFILE_CHECKS:
                                        _bp_key = (tauBuild.execArgs, tauTest.buildDir,
                                                   tauExec.name, envSet.name)
                                        builder_profile_map.setdefault(_bp_key, []).append(
                                            (tauTestBuild.name, os.path.join(
                                                _profile_cache_dir(),
                                                _safe_cache_subdir(testName))))
                                else:
                                    if not _LAST_CMD_SLURM_QUEUE_TIMEOUT:
                                        collectFailureDiagnostics(
                                            tauTest.binName,
                                            tauTest.buildDir + "_" + tauTestBuild.name + "_" + tauExec.name + "_" + envSet.name,
                                            test_start_time,
                                        )
                                tripped_slurm_circuit = False
                                if tauTest.useMPI and mpi_uses_slurm:
                                    if _LAST_CMD_SLURM_QUEUE_TIMEOUT:
                                        consecutive_slurm_q_timeouts += 1
                                        if consecutive_slurm_q_timeouts >= _SLURM_QUEUE_TIMEOUT_LIMIT:
                                            slurm_mpi_skip_reason = (
                                                f"SLURM queue-timeout circuit breaker tripped after "
                                                f"{consecutive_slurm_q_timeouts} consecutive pending timeouts"
                                                + (f" ({_LAST_CMD_SLURM_QUEUE_REASON})" if _LAST_CMD_SLURM_QUEUE_REASON else "")
                                            )
                                            error(
                                                f"{slurm_mpi_skip_reason} — skipping remaining MPI tests "
                                                "and continuing with non-MPI tests."
                                            )
                                            tripped_slurm_circuit = True
                                    else:
                                        consecutive_slurm_q_timeouts = 0
                                for var in resolvedTestEnv:
                                    unsetEnviron(var, config)
                                envSet.unsetTauRunEnvironment(config, resolvedEnv)
                                if tripped_slurm_circuit:
                                    break
                            if tauTest.useMPI and slurm_mpi_skip_reason:
                                break

                    else:
                        warning("Build Failed, skipping Execution!")
                    tauTestBuild.unsetTauOptions(config)
                    if tauTest.useMPI and slurm_mpi_skip_reason:
                        break
                # After all builders are done for this test, compare profiles across
                # instrumentation methods for each (exec, env) combination.
                if _PROFILE_CHECKS:
                    for _bp_key, _bp_entries in builder_profile_map.items():
                        if len(_bp_entries) >= 2:
                            _bp_ctx = (_bp_key[1] + "  exec:" + _bp_key[2]
                                       + "  env:" + _bp_key[3])
                            compareBuilderProfiles(_bp_entries, context=_bp_ctx)
        else:
            warning(tauBuild.execArgs + " not built! Skipping tests!")
######################################################################

if __name__ == "__main__":
    _parser = argparse.ArgumentParser(
        description="TAU regression worker — runs on the remote test machine.",
        usage="tau_regression.py <configuration> [run_root] [--tests TEST ...] [--skip-tests TEST ...]",
    )
    _parser.add_argument("configuration",
                         help="Config name from configs.py")
    _parser.add_argument("run_root", nargs="?", default=os.environ.get("HOME", "/tmp"),
                         help="Root directory for the test tree (default: $HOME)")
    _parser.add_argument(
        "--tests", nargs="+", metavar="TEST",
        help="Restrict to tests whose name or buildDir matches one of these values. "
             "TAU configurations with no matching tests are skipped entirely, "
             "so only the necessary TAU builds are performed. Overrides config.skip_tests.",
    )
    _parser.add_argument(
        "--skip-tests", nargs="+", metavar="TEST",
        help="Exclude tests whose name or buildDir matches one of these values. "
             "Always applied (even when combined with --tests).",
    )
    _parser.add_argument(
        "--run-tag", default="", metavar="TAG",
        help="Optional suffix appended to the remote test_root directory "
             "(enables isolated concurrent ad-hoc runs without colliding with cron).",
    )
    _parser.add_argument(
        "--slurm-node", default="", metavar="NODE",
        help="Override/pin the SLURM '-w <NODE>' target in srun commands "
             "(used when runtests.py selects a fallback host).",
    )
    _args = _parser.parse_args()

    selectedConfig = _args.configuration
    dirsuf = "-" + selectedConfig

    run_prefix = _args.run_root

    if not os.access(run_prefix, os.W_OK):
        error("INVALID RUN DIRECTORY: "+run_prefix)
        sys.exit(1)

    if selectedConfig not in configs.configurations:
        error("couldn't find config for: " + selectedConfig)
        end(-1)

    config=configs.configurations[selectedConfig]

    #############################

    TEST_ROOT = configs.test_root(run_prefix, selectedConfig, run_tag=_args.run_tag)
    TAU_ROOT = TEST_ROOT + "/tau2"

    # config.basedir overrides run_prefix for the test tree root.  Useful when
    # invoking tau_regression.py directly against a hand-built or pre-existing
    # TAU tree that lives at a path unrelated to the automated pipeline's runroot.
    # (Note: this is independent of config.runroot, which controls where runtests.py
    # rsyncs files and is the normal way to redirect the full automated run.)
    if config.basedir != "":
        TEST_ROOT = configs.test_root(config.basedir, selectedConfig, run_tag=_args.run_tag)
        TAU_ROOT = TEST_ROOT + "/tau2"

    os.environ["TAU_ROOT"] = TAU_ROOT
    os.environ["TEST_ROOT"] = TEST_ROOT

    # Prevent Debian/Ubuntu bash (compiled with SSH_SOURCE_BASHRC) from
    # re-sourcing ~/.bashrc on every non-interactive `bash -c` subshell when
    # invoked via `ssh ... "bash -l -c 'python3 tau_regression.py'"` (SHLVL<2),
    # which would otherwise re-load default modules and prepend PATH over our
    # configured environment.
    os.environ.pop("SSH_CLIENT", None)
    os.environ.pop("SSH2_CLIENT", None)

    now = datetime.datetime.now()
    config.regressionDate = now.strftime("%D")
    config.regressionTime = now.strftime("%T")


    print("""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><style>
body {
    background: #1a1a2e;
    color: #e0e0e0;
    font-family: monospace, sans-serif;
    padding: 1rem;
    scroll-behavior: smooth;
}
pre {
    white-space: pre-wrap;       /* Since CSS 2.1 */
    white-space: -moz-pre-wrap;  /* Mozilla, since 1999 */
    white-space: -pre-wrap;      /* Opera 4-6 */
    white-space: -o-pre-wrap;    /* Opera 7 */
    word-wrap: break-word;       /* Internet Explorer 5.5+ */
    background: #12122a;
    border-left: 3px solid #333;
    padding: .4rem .6rem;
    margin: .2rem 0;
}
details {
    border-left: 3px solid #2a2a4a;
    margin: .3rem 0;
    padding-left: .5rem;
}
summary {
    cursor: pointer;
    padding: .2rem 0;
}
summary:hover { color: #a0c0ff; }
h1, h2, h3 { margin: .4rem 0; }
/* Remap legacy named font-color attributes for dark background */
font[color="green"]      { color: #7ec87e !important; }
font[color="red"]        { color: #e08080 !important; }
font[color="blue"]       { color: #6fa8dc !important; }
font[color="darkorange"] { color: #f4a460 !important; }
font[color="purple"]     { color: #b07fd4 !important; }
#toggle-bar {
    position: sticky;
    top: 0;
    background: #12122a;
    border-bottom: 1px solid #333;
    padding: .3rem .6rem;
    z-index: 10;
}
#toggle-bar button {
    background: #252540;
    color: #e0e0e0;
    border: 1px solid #444;
    border-radius: 3px;
    padding: .2rem .7rem;
    cursor: pointer;
    font-family: inherit;
    font-size: .85rem;
    margin-right: .4rem;
}
#toggle-bar button:hover { background: #333360; }
</style>
<script>
function toggleAll(open) {
    document.querySelectorAll('details').forEach(d => d.open = open);
}
</script>
</head>
<body>
<div id="toggle-bar">
  <button onclick="toggleAll(true)">Expand all</button>
  <button onclick="toggleAll(false)">Collapse all</button>
</div>
""")  # <PRE>

    if chdir(TAU_ROOT) != 0:
        error("TAU_ROOT not found — cannot continue")
        end(-1)

    system("git branch", timeout=0, reportTime=False)
    system("git log -1 --pretty=format:'%h  %ad  %s' --date=format:'%Y-%m-%d %H:%M'", timeout=0, reportTime=False)
    try:
        config.gitHash = check_output(["git", "rev-parse", "HEAD"]).rstrip()
    except Exception:
        config.gitHash = b"unknown"

    outputHeader("Configuration: " + config.name)

    if _args.slurm_node:
        def _pin_srun(cmd_str, node):
            if not cmd_str or os.path.basename(_extract_launcher(cmd_str)) != "srun":
                return cmd_str
            toks = shlex.split(cmd_str)
            out = []
            i = 0
            replaced = False
            while i < len(toks):
                t = toks[i]
                if t in ("-w", "--nodelist") and i + 1 < len(toks):
                    out.extend(["-w", node])
                    replaced = True
                    i += 2
                    continue
                if t.startswith("--nodelist="):
                    out.extend(["-w", node])
                    replaced = True
                    i += 1
                    continue
                if t.startswith("-w") and len(t) > 2:
                    out.extend(["-w", node])
                    replaced = True
                    i += 1
                    continue
                out.append(t)
                i += 1
            if not replaced:
                out = [out[0], "-w", node] + out[1:]
            return " ".join(shlex.quote(x) for x in out)

        if config.mpiBefore:
            config.mpiBefore = _pin_srun(config.mpiBefore, _args.slurm_node)
        if config.seqBefore:
            config.seqBefore = _pin_srun(config.seqBefore, _args.slurm_node)
        output(f"Pinned SLURM target node to '{_args.slurm_node}' (mpiBefore: {config.mpiBefore})")

    if config.path != "":
        prependPath(config.path, config)

    system("echo $PYTHONPATH", timeout=0, reportTime=False)

    config.prepare()

    if config.ld_library_path != "":
        prependVar("LD_LIBRARY_PATH", config.ld_library_path, config)

    applyConfigEnvironment(config)

    outputHeader("Startup")
    prependPath(TAU_ROOT + "/" + config.arch + "/bin", config)
    #prependVar("LD_LIBRARY_PATH", TAU_ROOT + "/" + config.arch + "/lib", config)
    #system("which amdclang")

    spackString=""
    useSpack=False
    for package in config.spack:
        #system("spack load --first "+package)
        if not useSpack:
            useSpack = True
        spackString=spackString+" "+package

    if useSpack:
        spackCommand="spack load --sh --first "+spackString
        print(html.escape(spackCommand))
        try:
            spackEnv=check_output([spackCommand], shell=True, stderr=subprocess.STDOUT, universal_newlines=True)
        except subprocess.CalledProcessError as exc:
            error(
                f"spack load failed for '{html.escape(spackString.strip())}' "
                f"(rc={exc.returncode}: {html.escape((exc.output or '').strip()[:300])}) "
                "— aborting before building TAU!"
            )
            end(-1)
        spackEnv="eval "+spackEnv+" "

    # Auto-resolve LLVM_SYMBOLIZER_PATH for Intel oneAPI (icpx) builds if not
    # already configured, so any compiler crash dump includes symbolized frames
    # without hardcoding Spack install hashes in configs.py.
    if "icpx" in getattr(config, "baseConfig", "") and not os.environ.get("LLVM_SYMBOLIZER_PATH"):
        rc_sym, sym_out, sym_timed_out = _run_check_cmd(
            'icpx_path=$(command -v icpx 2>/dev/null); '
            'if [ -n "$icpx_path" ] && [ -x "$(dirname "$icpx_path")/compiler/llvm-symbolizer" ]; then '
            '  printf "%s" "$(dirname "$icpx_path")/compiler/llvm-symbolizer"; '
            'elif command -v llvm-symbolizer >/dev/null 2>&1; then '
            '  command -v llvm-symbolizer; '
            'fi',
            timeout=10,
            summary_label="Resolve LLVM_SYMBOLIZER_PATH",
        )
        sym_path = (sym_out or "").strip()
        if rc_sym == 0 and not sym_timed_out and sym_path and os.path.isfile(sym_path):
            setEnviron("LLVM_SYMBOLIZER_PATH", sym_path, config)

    printSysInfo(config)

    buildApps = build_app_list(
        useOpenMPOMPT=config.useOpenMPOMPT,
        cuda=config.cuda,
        rocm=config.rocm,
        level_zero=config.level_zero,
        minimal=config.minimal,
        python=config.python,
        mpi_opt=config.mpi,
        test_no_pdt=getattr(config, "test_no_pdt", False),
        use_dyninst=getattr(config, "use_dyninst", False),
        dyninst_opt=getattr(config, "dyninst", ""),
    )

    buildApps = filter_buildapps(
        buildApps,
        _args.tests,
        skip_tests=_args.skip_tests,
        config_skip_tests=getattr(config, "skip_tests", None),
        record_skips=_SKIPPED_TESTS,
    )

    buildApps = checkMpiSanity(config, buildApps)
    checkPythonSanity(config, buildApps)

    systemq("rm -rf " + TAU_ROOT + "/" + config.arch)

    buildApps = batchBuildTAU(config, buildApps)

    #############

    _has_mpi_tests = any(
        (mpi in tc.arguments) or any(t.useMPI for t in tc.tests)
        for tc in buildApps
    )
    if config.mpiStartup != "" and _has_mpi_tests:
        system(config.mpiStartup, reapStragglers=False)

    RunAllTests(config, buildApps)

    if _OVERHEAD_SAMPLES:
        outputHeader("Measurement Overhead Summary")
        oh_host = socket.gethostname().split(".")[0]
        oh_record = overhead_tracker.build_overhead_record(
            config.name, config.gitHash, _OVERHEAD_SAMPLES, host=oh_host
        )
        print(overhead_tracker.format_overhead_html(oh_record))
        for oh_warn in overhead_tracker.check_immediate_invariants(_OVERHEAD_SAMPLES):
            warning(oh_warn)

    if _SKIPPED_TESTS:
        outputHeader("Skipped Tests Summary")
        print(format_skipped_tests_html(_SKIPPED_TESTS))

    if config.mpiShutdown != "" and _has_mpi_tests:
        system(config.mpiShutdown)

    end(0)
