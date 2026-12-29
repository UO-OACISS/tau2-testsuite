#!/usr/bin/env python3
"""
runtests.py — TAU regression test launcher.

Replaces runtests.sh.  SSH agent must be initialised before running;
use runtests_bootstrap.sh to invoke this from cron.

Requirements: Python 3.9+, rsync, ssh, scp, git on the controlling host.
"""

from __future__ import annotations

import sys
import os
import re
import fcntl
import hashlib
import html
import shlex
import shutil
import smtplib
import subprocess
import tempfile
import contextlib
import datetime
import email.message
import email.utils
import pathlib
import time
import argparse
import concurrent.futures

# ── Bootstrap: ensure scripts/ is importable ───────────────────────────────────
SCRIPT_DIR = pathlib.Path(__file__).parent.resolve()
sys.path.insert(0, str(SCRIPT_DIR))
import configs  # noqa: E402 (import after path manipulation)
import overhead_tracker  # noqa: E402

# ── Paths ──────────────────────────────────────────────────────────────────────
REPO_ROOT        = SCRIPT_DIR.parent          # top-level tau2-testsuite/ directory
REPO_NAME        = REPO_ROOT.name             # used to name the remote staging directory
RESULTS_DIR      = REPO_ROOT / "results"
OVERHEAD_HIST_DIR = REPO_ROOT / "overhead_history"

# ── Tunable defaults (override in scripts/local_settings.py) ─────────────────

# TAU git branch to check out before testing.
TAU_BRANCH = "master"

# Web host to publish results to.  Leave empty to keep results in RESULTS_DIR.
WEBHOST = ""
WEBPATH = ""
WEBURL  = ""   # Human-readable HTTP URL shown in the email, e.g. http://host/~user/tau_regression

# Email.  Leave EMAIL_TO or EMAIL_FROM empty to disable email notifications.
EMAIL_TO      = ""
EMAIL_FROM    = ""
SMTP_HOST     = ""
SMTP_PORT     = 465
SMTP_KEY_FILE = pathlib.Path.home() / ".resend_api_key"

# Active platforms — config names as they appear in configs.configurations.
# Set this list in local_settings.py.
ACTIVE_PLATFORMS: list[str] = []

# SSH keys for keychain (basename only, relative to ~/.ssh/).
KEYCHAIN_KEYS: list[str] = []

# Archive results to this path after publishing (pathlib.Path or str, or None).
COLD_STORAGE = None

# ── Local settings override ────────────────────────────────────────────────────
# Copy scripts/local_settings.example.py → scripts/local_settings.py and fill
# in your values.  That file is gitignored and never committed to the repo.
try:
    from local_settings import *  # noqa: F401, F403
except ImportError:
    print(
        "WARNING: scripts/local_settings.py not found.\n"
        "         Copy scripts/local_settings.example.py to "
        "scripts/local_settings.py and fill in your site-specific settings.",
        file=sys.stderr,
    )

# ── SSH agent bootstrap ────────────────────────────────────────────────────────

def ensure_ssh_agent() -> None:
    """
    Make sure an SSH agent with loaded keys is available.

    * Interactive session: SSH_AUTH_SOCK is already set and the socket exists
      → nothing to do.
    * Cron / non-login shell: invoke keychain in --noask --eval mode and parse
      the exported variables directly into os.environ.
    """
    sock = os.environ.get("SSH_AUTH_SOCK", "")
    if sock and pathlib.Path(sock).exists():
        # Verify the agent actually holds at least one identity; an empty
        # gpg-agent socket would otherwise shadow a populated keychain agent.
        probe = subprocess.run(
            ["ssh-add", "-l"],
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return

    kc_env = {k: v for k, v in os.environ.items() if k != "SSH_AUTH_SOCK"}
    r = subprocess.run(
        ["keychain", "-q", "--noask", "--agents", "ssh",
         "--eval"] + KEYCHAIN_KEYS,
        capture_output=True,
        text=True,
        env=kc_env,
    )
    if r.returncode != 0:
        print("WARNING: keychain failed — SSH operations may ask for passwords.",
              file=sys.stderr)
        return

    # keychain --eval emits lines like:
    #   SSH_AUTH_SOCK=/tmp/ssh-XXX/agent.1234; export SSH_AUTH_SOCK;
    #   SSH_AGENT_PID=1234; export SSH_AGENT_PID;
    for line in r.stdout.splitlines():
        m = re.match(r'(\w+)=([^;]+);', line)
        if m:
            os.environ[m.group(1)] = m.group(2)


# ── Formatting helpers ────────────────────────────────────────────────────────

def fmt_duration(seconds: float) -> str:
    """Format a duration as 'Xh Ym Zs', omitting leading zero fields."""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h}h")
    if m or h:
        parts.append(f"{m}m")
    parts.append(f"{sec}s")
    return " ".join(parts)


# ── Error tracking ─────────────────────────────────────────────────────────────
_errors: list[str] = []


def log_error(msg: str) -> None:
    _errors.append(msg)
    print(f"FAIL: {msg}", file=sys.stderr, flush=True)


# ── Source update ──────────────────────────────────────────────────────────────

# Git remote URLs used when cloning missing repositories.
GIT_TAU2   = "git.nic.uoregon.edu:/gitroot/tau2"
GIT_PDTKIT = "git.nic.uoregon.edu:/gitroot/pdtoolkit"


def update_source() -> bool:
    """Clone (if absent) or pull tau2 and pdtoolkit.

    Returns False if a fatal error prevents a safe run.
    Git operations run without output capture so interactive credential
    prompts remain visible on the console.
    """
    tau2   = REPO_ROOT / "tau2"
    pdtkit = REPO_ROOT / "pdtoolkit"

    # Clone tau2 if not present (credential prompts will appear on console).
    if not tau2.is_dir():
        print(f"  tau2 not found at {tau2} — cloning from {GIT_TAU2} …", flush=True)
        r = subprocess.run(["git", "clone", GIT_TAU2, str(tau2)])
        if r.returncode != 0:
            log_error(
                "FATAL: git clone of tau2 failed. "
                "Cannot proceed without the TAU source tree."
            )
            return False

    # Clone pdtoolkit if not present.
    if not pdtkit.is_dir():
        print(f"  pdtoolkit not found at {pdtkit} — cloning from {GIT_PDTKIT} …",
              flush=True)
        r = subprocess.run(["git", "clone", GIT_PDTKIT, str(pdtkit)])
        if r.returncode != 0:
            log_error("git clone of pdtoolkit failed — PDT-dependent tests may fail")
            # Non-fatal: continue without pdtoolkit

    for path, name, do_checkout in [
        (tau2,   "tau2",      True),
        (pdtkit, "pdtoolkit", False),
    ]:
        if not path.is_dir():
            log_error(f"{name} not found at {path}")
            continue
        print(f"  Updating {name} …", flush=True)
        if do_checkout:
            r = subprocess.run(["git", "-C", str(path), "fetch"])
            if r.returncode != 0:
                log_error(
                    f"FATAL: git fetch failed for {name}. "
                    f"Cannot verify branch '{TAU_BRANCH}' is current. "
                    f"Aborting — no tests were run."
                )
                return False
            r = subprocess.run(["git", "-C", str(path), "checkout", TAU_BRANCH])
            if r.returncode != 0:
                log_error(
                    f"FATAL: git checkout '{TAU_BRANCH}' failed for {name}. "
                    f"Branch does not exist locally or on the remote. "
                    f"Aborting — no tests were run."
                )
                return False
        # Only pull when the checked-out branch tracks an upstream remote;
        # local-only feature branches (e.g. --tau-branch memlock) are tested
        # as-is without failing on missing tracking info or altering commits.
        up = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref",
             "--symbolic-full-name", "@{u}"],
            capture_output=True,
            text=True,
        )
        if up.returncode != 0:
            print(
                f"  {name}: branch has no upstream tracking branch — "
                "skipping git pull (using local commits as-is).",
                flush=True,
            )
        else:
            r = subprocess.run(["git", "-C", str(path), "pull"])
            if r.returncode != 0:
                log_error(
                    f"FATAL: git pull failed for {name}. "
                    f"Source may be stale — aborting to avoid running outdated tests."
                )
                return False

        # === Automatically update any submodules if they exist ===
        print(f"  Syncing submodules for {name} …", flush=True)
        r = subprocess.run(["git", "-C", str(path), "submodule", "update", "--init"])
        if r.returncode != 0:
            log_error(
                f"FATAL: git submodule update failed for {name}. "
                f"Aborting — no tests were run."
            )
            return False



    return True


# ── Fatal-run sentinel HTML ──────────────────────────────────────────────────

def write_fatal_html(date_dir: pathlib.Path, errors: list[str]) -> None:
    """
    Write a sentinel HTML file into date_dir so that checkresults.py records
    a red index entry even when no platform tests were launched.  Uses the
    same single-line format as tau_regression.py's output() so checkresults.py
    picks up the "Failure: Encountered" marker on a bare text line.
    """
    import html as _html
    n = len(errors)
    err_word = "error" if n == 1 else "errors"
    body = "\n".join(_html.escape(e) for e in errors)
    content = (
        "<!DOCTYPE html>\n<html>\n"
        "<head><meta charset='utf-8'><title>Fatal Pre-Test Error</title></head>\n"
        "<body>\n"
        '<h1 id="anchor-0"><font color=red>\n'
        f"Failure: Encountered {n} {err_word}\n"
        "</font></h1>\n"
        "<h3>The following fatal error(s) prevented any tests from running:</h3>\n"
        f"<pre>\n{body}\n</pre>\n"
        "</body>\n</html>\n"
    )
    (date_dir / "fatal_error.html").write_text(content)


# ── NPB provisioning ──────────────────────────────────────────────────────────

# NPB 3.4.4 standard suite — expands to NPB3.4/ with NPB3.4-MPI/ inside.
NPB_URL = "https://www.nas.nasa.gov/assets/npb/NPB3.4.4.tar.gz"
NPB_DIR = "NPB3.4-MPI"


def _patch_npb_makedef(npb_dir: pathlib.Path) -> None:
    """
    Idempotently patch config/make.def with three changes needed for TAU
    regression testing:

    1. MPIFC → tau_f90.sh  (Fortran MPI compiler wrapper)
    2. MPICC → tau_cc.sh   (C MPI compiler wrapper)
    3. FFLAGS split into DEFAULT_FFLAGS + EXTRA_FFLAGS so that the test
       infrastructure can inject flags via the EXTRA_FFLAGS env-var
       (e.g. EXTRA_FFLAGS=-noswitcherror for non-standard Fortran platforms).

    If make.def does not exist, it is first created by copying make.def.template.
    The template itself is never modified.
    """
    config_dir = npb_dir / "config"
    make_def   = config_dir / "make.def"

    if not make_def.exists():
        template = config_dir / "make.def.template"
        if not template.exists():
            log_error(f"NPB: cannot find {make_def} or {template} — skipping patch")
            return
        import shutil as _shutil
        _shutil.copy(template, make_def)

    text    = make_def.read_text()
    changed = False

    if "tau_f90.sh" not in text:
        text = re.sub(r"^(MPIFC\s*=\s*).*$", r"\1tau_f90.sh", text, flags=re.MULTILINE)
        changed = True

    if "tau_cc.sh" not in text:
        text = re.sub(r"^(MPICC\s*=\s*).*$", r"\1tau_cc.sh", text, flags=re.MULTILINE)
        changed = True

    # Replace a plain "FFLAGS = <val>" line with the DEFAULT_FFLAGS / LEGACY_FFLAGS
    # / EXTRA_FFLAGS pattern.  LEGACY_FFLAGS holds -std=legacy, which is required
    # by gfortran 10+ but rejected by amdflang (and similar compilers).  Platforms
    # that cannot accept -std=legacy can override it by setting LEGACY_FFLAGS=
    # in their environment (e.g. via config.envVars in configs.py).
    # Guard: skip if already fully patched.
    if "LEGACY_FFLAGS" not in text:
        if "EXTRA_FFLAGS" not in text:
            # Fresh patch: introduce all three variables at once.
            def _fflags_replacer(m: re.Match) -> str:
                base = m.group(1).strip()
                return (
                    f"DEFAULT_FFLAGS ?= {base}\n"
                    f"LEGACY_FFLAGS ?= -std=legacy\n"
                    f"FFLAGS = ${{DEFAULT_FFLAGS}} ${{LEGACY_FFLAGS}} ${{EXTRA_FFLAGS}}"
                )
            new_text = re.sub(
                r"^FFLAGS\s*=\s*(.+)$", _fflags_replacer, text, flags=re.MULTILINE
            )
            if new_text != text:
                text    = new_text
                changed = True
        else:
            # Old patch (EXTRA_FFLAGS present, LEGACY_FFLAGS absent):
            # extract any -std=legacy from DEFAULT_FFLAGS into its own variable.
            def _split_legacy(m: re.Match) -> str:
                val = re.sub(r"\s*-std=legacy", "", m.group(1)).strip()
                return f"DEFAULT_FFLAGS ?= {val}\nLEGACY_FFLAGS ?= -std=legacy"
            new_text = re.sub(
                r"^DEFAULT_FFLAGS\s*\?=\s*(.+)$",
                _split_legacy, text, flags=re.MULTILINE
            )
            # Insert LEGACY_FFLAGS into the FFLAGS expansion.
            new_text = re.sub(
                r"^(FFLAGS\s*=\s*\$\{DEFAULT_FFLAGS\})(\s*\$\{EXTRA_FFLAGS\})$",
                r"\1 ${LEGACY_FFLAGS}\2",
                new_text, flags=re.MULTILINE
            )
            if new_text != text:
                text    = new_text
                changed = True

    if changed:
        make_def.write_text(text)
        print(f"  Patched {make_def} with TAU compiler wrappers and EXTRA_FFLAGS support",
              flush=True)


def ensure_npb() -> bool:
    """
    Ensure NPB3.4-MPI is present at tau2/examples/NPB3.4-MPI inside the local
    tau2-testsuite tree (the only location used by the test suite).

    If the directory is already there, just re-apply the make.def patch
    (idempotent).  Otherwise, download NPB_URL, extract NPB3.4-MPI/ from the
    archive, and patch make.def.

    Returns True on success, False on failure (non-fatal — the NPB test will
    simply fail to build on the remote).
    """
    import tarfile
    import urllib.request
    import tempfile
    import shutil as _shutil

    dest = REPO_ROOT / "tau2" / "examples" / NPB_DIR

    if (dest / "Makefile").exists():
        _patch_npb_makedef(dest)
        return True

    print(f"  NPB not found — downloading {NPB_URL}", flush=True)

    tmp_path: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
            tmp_path = pathlib.Path(tmp.name)
        urllib.request.urlretrieve(NPB_URL, tmp_path)

        with tarfile.open(tmp_path) as tar:
            # Identify the top-level archive directory that contains NPB_DIR.
            archive_root: str | None = None
            for m in tar.getmembers():
                parts = pathlib.PurePosixPath(m.name).parts
                if len(parts) >= 2 and parts[1] == NPB_DIR:
                    archive_root = parts[0]
                    break
            if archive_root is None:
                log_error(
                    f"NPB: could not find {NPB_DIR}/ inside the archive — "
                    "archive layout may have changed"
                )
                return False

            with tempfile.TemporaryDirectory() as extract_dir:
                tar.extractall(path=extract_dir)
                src = pathlib.Path(extract_dir) / archive_root / NPB_DIR
                _shutil.copytree(str(src), str(dest))

        _patch_npb_makedef(dest)
        print(f"  NPB provisioned at {dest}", flush=True)
        return True

    except Exception as exc:
        log_error(f"NPB provisioning failed: {exc}")
        return False
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink()


# ── Concurrency locking (prevents cron / manual runs clobbering each other) ───

def _lock_dir() -> pathlib.Path:
    repo_hash = hashlib.sha256(str(REPO_ROOT.resolve()).encode()).hexdigest()[:12]
    d = pathlib.Path(tempfile.gettempdir()) / f"tau2-testsuite-locks-{os.getuid()}-{repo_hash}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _describe_lock_holder(lock_path: pathlib.Path) -> str:
    try:
        info = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        if info:
            return " | ".join(line.strip() for line in info.splitlines() if line.strip())
    except OSError:
        pass
    return "(holder details unavailable)"


def _acquire_one_lock(lock_path: pathlib.Path, exclusive: bool, wait: bool) -> object:
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    flags = mode if wait else (mode | fcntl.LOCK_NB)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    fh = os.fdopen(fd, "r+")
    try:
        fcntl.flock(fh.fileno(), flags)
    except BlockingIOError:
        holder = _describe_lock_holder(lock_path)
        fh.close()
        raise RuntimeError(
            f"Lock busy: {lock_path.name} is held by another run [{holder}]. "
            f"Pass --run-tag <tag> for an isolated workspace, --wait-lock to wait, or retry later."
        )
    if exclusive:
        fh.seek(0)
        fh.truncate()
        fh.write(
            f"pid={os.getpid()}\n"
            f"started={datetime.datetime.now().isoformat(timespec='seconds')}\n"
            f"cmd={' '.join(sys.argv)}\n"
        )
        fh.flush()
    return fh


@contextlib.contextmanager
def acquire_run_locks(active_cfgs: list, will_update_source: bool,
                      wait: bool = False, run_tag: str = ""):
    """Acquire repo-source lock + sorted per-platform exclusive locks for the run.

    - Exclusive source.lock when updating tau2/pdtoolkit (prevents git races
      and mid-rsync branch/tree mutations); shared source.lock under --no-update
      so disjoint or tagged manual runs can execute in parallel safely.
    - Exclusive platform-<name>[-<run_tag>].lock per active platform in
      canonical sorted order (deadlock-free) so concurrent cron/manual runs
      sharing a remote workspace can never clobber each other's build tree.
    """
    ldir = _lock_dir()
    tag_suffix = f"-{run_tag}" if run_tag else ""
    acquired: list = []
    try:
        src_lock = _acquire_one_lock(
            ldir / "source.lock", exclusive=will_update_source, wait=wait
        )
        acquired.append(src_lock)

        seen_names = sorted({cfg.name for cfg in active_cfgs})
        for pname in seen_names:
            plock = _acquire_one_lock(
                ldir / f"platform-{pname}{tag_suffix}.lock", exclusive=True, wait=wait
            )
            acquired.append(plock)
        yield
    finally:
        for fh in reversed(acquired):
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass


@contextlib.contextmanager
def _host_staging_lock(url: str, remote_home: str, run_tag: str = ""):
    """Serialize rsync uploads into the same (url, remote_home, run_tag) staging directory."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{url}_{remote_home}_{run_tag}")[:80]
    fh = _acquire_one_lock(_lock_dir() / f"staging-{safe}.lock", exclusive=True, wait=True)
    try:
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


# ── Host availability / failover probing ───────────────────────────────────────

def _extract_launcher_name(cmd_str: str) -> str:
    """Return basename of the launcher executable in a command prefix, or ''."""
    if not cmd_str or not cmd_str.strip():
        return ""
    try:
        toks = shlex.split(cmd_str)
    except ValueError:
        toks = cmd_str.split()
    return os.path.basename(toks[0]) if toks else ""


def _pin_slurm_node(cmd_str: str, short_host: str) -> str:
    """Rewrite an srun command prefix to pin '-w <short_host>'."""
    if _extract_launcher_name(cmd_str) != "srun":
        return cmd_str
    try:
        toks = shlex.split(cmd_str)
    except ValueError:
        toks = cmd_str.split()
    out: list[str] = []
    i = 0
    replaced = False
    while i < len(toks):
        t = toks[i]
        if t in ("-w", "--nodelist") and i + 1 < len(toks):
            out.extend(["-w", short_host])
            replaced = True
            i += 2
            continue
        if t.startswith("--nodelist=") or (t.startswith("-w") and len(t) > 2):
            out.extend(["-w", short_host])
            replaced = True
            i += 1
            continue
        out.append(t)
        i += 1
    if not replaced:
        out = [out[0], "-w", short_host] + out[1:]
    return " ".join(shlex.quote(x) for x in out)


def _probe_candidate_host(cfg, cand_url: str, timeout: int = 20) -> tuple[bool, bool, str]:
    """Probe whether `cand_url` is SSH-reachable and (if srun is used) can
    allocate SLURM resources immediately on itself.

    Returns (ssh_ok, ready_ok, detail).
    """
    short_host = cand_url.split(".")[0]
    uses_srun = (_extract_launcher_name(getattr(cfg, "mpiBefore", "")) == "srun")
    if uses_srun:
        pinned = _pin_slurm_node(cfg.mpiBefore, short_host)
        remote_cmd = f"bash -l -c {shlex.quote(pinned + ' --job-name=tau_host_probe --immediate=5 true')}"
    else:
        remote_cmd = "true"

    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        cand_url,
        remote_cmd,
    ]
    try:
        r = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return (False, False, f"probe timed out after {timeout}s")

    if r.returncode == 0:
        return (True, True, "ok")

    out_lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    detail = out_lines[-1][:140] if out_lines else f"rc={r.returncode}"
    if r.returncode == 255:
        return (False, False, f"SSH failed: {detail}")
    return (True, False, detail)


def resolve_target_hosts(active_cfgs: list, lprint) -> None:
    """Resolve fallback_urls for any active config before rsync/launch.

    Probes [cfg.url] + cfg.fallback_urls in order and selects the first host
    that passes SSH + (for srun configs) an immediate SLURM allocation on
    itself, pinning --slurm-node when a fallback is chosen.

    If ALL candidates fail, retains the original cfg.url so tau_regression.py
    runs on the primary target and its SLURM sanity check falls back cleanly
    to non-MPI tests.
    """
    for cfg in active_cfgs:
        primary_url = getattr(cfg, "_primary_url", cfg.url)
        cfg._primary_url = primary_url
        cfg._slurm_node = ""

        fallbacks = [u for u in getattr(cfg, "fallback_urls", []) if u and u != primary_url]
        if not fallbacks or not primary_url:
            continue

        candidates = [primary_url] + fallbacks
        uses_srun = (_extract_launcher_name(getattr(cfg, "mpiBefore", "")) == "srun")
        failures: list[str] = []
        chosen: str | None = None

        for cand in candidates:
            ssh_ok, ready_ok, detail = _probe_candidate_host(cfg, cand)
            if ready_ok:
                chosen = cand
                break
            failures.append(f"{cand} ({detail})")

        if chosen is not None:
            cfg.url = chosen
            if chosen != primary_url:
                short_host = chosen.split(".")[0]
                if uses_srun:
                    cfg._slurm_node = short_host
                lprint(
                    f"  [failover] {cfg.name}: using fallback '{chosen}' "
                    f"(skipped: {'; '.join(failures)})"
                )
            else:
                lprint(f"  [host-check] {cfg.name}: primary '{primary_url}' is available")
        else:
            # All candidates failed (e.g., SLURM down/drained across the
            # partition): stay on the original target so checkSlurmAvailability
            # skips MPI tests and runs non-MPI tests on the primary host.
            cfg.url = primary_url
            cfg._slurm_node = ""
            lprint(
                f"  [failover] {cfg.name}: all candidates unavailable "
                f"({'; '.join(failures)}) — falling back to original target "
                f"'{primary_url}' (non-MPI tests will still run if SSH is up)"
            )


# ── Local-to-remote copy ───────────────────────────────────────────────────────

# Controller-only paths anchored at REPO_ROOT that remote workers never read.
# Leading '/' is critical so '/.git/' excludes the top-level tau2-testsuite
# git dir (~2.7 GB) while preserving tau2/.git/ and pdtoolkit/.git/ (used by
# remote smart-PDT HEAD checks and tau_regression.py git metadata).
_RSYNC_EXCLUDES: tuple[str, ...] = (
    "/.git/",
    "/results/",
    "/overhead_history/",
    "/tau2.bak/",
    "/tau2broke/",
    "/.vscode/",
    "/fixed-issues/",
)


def _staging_repo_name(run_tag: str = "") -> str:
    return f"{REPO_NAME}-{run_tag}" if run_tag else REPO_NAME


def _build_rsync_cmd(src: str, dest: str, run_tag: str = "") -> list[str]:
    """Build the controller->remote rsync command with anchored excludes and optional --link-dest."""
    rsync_src = src.rstrip("/") + "/"
    cmd = ["rsync", "-k", "--delete", "--delete-excluded", "-az", "-q"]
    for pattern in _RSYNC_EXCLUDES:
        cmd.append(f"--exclude={pattern}")
    if run_tag:
        # Hard-link unchanged files (e.g. pdtoolkit/, tau2/) against the base
        # untagged staging tree on the remote host to avoid re-uploading GBs.
        # Safe without --inplace: rsync writes temp files and atomically renames,
        # and remote workers only read from staging.  If ../<REPO_NAME> does not
        # exist yet on a fresh host, rsync logs a non-fatal notice (silenced by -q)
        # and still exits 0.
        cmd.append(f"--link-dest=../{REPO_NAME}")
    cmd.extend([rsync_src, dest])
    return cmd


def _rsync_to(src: str, url: str, remote_home: str, run_tag: str = "") -> None:
    stage_name = _staging_repo_name(run_tag)
    dest = f"{url}:{remote_home}/TAU_REGRESSION/{stage_name}/"
    cmd = _build_rsync_cmd(src, dest, run_tag=run_tag)
    print(f"  rsync → {dest}", flush=True)
    with _host_staging_lock(url, remote_home, run_tag=run_tag):
        r = subprocess.run(cmd)
    if r.returncode != 0:
        log_error(f"rsync to {url} failed (rc={r.returncode})")


def local_copy(active_cfgs: list, run_tag: str = "") -> None:
    """
    rsync REPO_ROOT to each unique (url, remoteHome) pair in the active
    platform list sequentially.  The tree lands at
    <remoteHome>/TAU_REGRESSION/<REPO_NAME>[-<run_tag>]/ on each remote host.
    """
    seen: set[tuple[str, str]] = set()
    src  = str(REPO_ROOT)

    for cfg in active_cfgs:
        if not cfg.url or not cfg.remoteHome:
            continue
        key = (cfg.url, cfg.remoteHome)
        if key in seen:
            continue
        seen.add(key)
        _rsync_to(src, cfg.url, cfg.remoteHome, run_tag=run_tag)


# ── Per-platform remote SSH command ────────────────────────────────────────────

def _build_remote_cmd(platform: str, cfg, profile_checks: bool = False,
                      tests: list[str] | None = None,
                      skip_tests: list[str] | None = None,
                      run_tag: str = "") -> str:
    """
    Build the shell command string executed remotely via:
        ssh <url> bash -l -c '<cmd>'

    Generates the ssh command to copy the test script to its working directory and then run it.
    """
    runroot = cfg.runroot
    dest    = configs.test_root(runroot, platform, run_tag=run_tag)
    stage   = _staging_repo_name(run_tag)

    tests_arg = (" --tests " + " ".join(shlex.quote(t) for t in tests)) if tests else ""
    skip_tests_arg = (
        (" --skip-tests " + " ".join(shlex.quote(t) for t in skip_tests))
        if skip_tests else ""
    )
    tag_arg = f" --run-tag {shlex.quote(run_tag)}" if run_tag else ""
    slurm_node = getattr(cfg, "_slurm_node", "")
    slurm_node_arg = f" --slurm-node {shlex.quote(slurm_node)}" if slurm_node else ""

    steps = [
        # Only module-load Python when python3 is missing or < 3.12; avoids
        # shadowing a newer Spack/venv Python (e.g. hopper1's Spack 3.14 with
        # libpython.so) with a module Python that lacks libpython or 'python'.
        (
            "python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null"
            " || { module load python 2>/dev/null && unset PYTHONHOME; } || true"
        ),
        f"export PYTHONPATH={dest}/scripts",
        "ulimit -c unlimited || true",
        f"mkdir -p {dest}",
        # Sync scripts / programs / tau2 from the remote home staging area
        "cd $HOME/TAU_REGRESSION",
        (
            f"rsync --delete -az -q "
            f"{stage}/scripts {stage}/programs {stage}/tau2 {dest}"
        ),
        # Smart PDT: rsync and rebuild when missing, incomplete (no libpdb.a),
        # or git HEAD differs; otherwise mark as skip-rebuild
        (
            f"if [[ ! -d {dest}/pdtoolkit ]]"
            f" || [[ ! -f {dest}/pdtoolkit/include/pdbAll.h ]]"
            f" || [[ ! -f {dest}/pdtoolkit/{cfg.arch}/lib/libpdb.a ]]"
            f" || [[ \"$(git -C $HOME/TAU_REGRESSION/{stage}/pdtoolkit"
            f" rev-parse HEAD 2>/dev/null)\""
            f" != \"$(git -C {dest}/pdtoolkit rev-parse HEAD 2>/dev/null)\" ]]"
            f"; then"
            f"  rsync --delete -az -q {stage}/pdtoolkit {dest};"
            f"  rm -rf {dest}/pdtoolkit/no-build;"
            f" else"
            f"  touch {dest}/pdtoolkit/no-build;"
            f" fi"
        ),
        # Switch into runroot so tau_regression.py receives the right run_prefix
        f"cd {runroot}",
        # Export TAU_PROFILE_CHECKS when requested; tau_regression.py reads this.
        *((["export TAU_PROFILE_CHECKS=1"] if profile_checks else [])),
        f"time python3 {dest}/scripts/tau_regression.py {platform} {runroot}{tests_arg}{skip_tests_arg}{tag_arg}{slurm_node_arg}",
    ]
    return " && ".join(steps)


def _run_platform(platform: str, cfg, html_path: pathlib.Path,
                  profile_checks: bool = False,
                  tests: list[str] | None = None,
                  skip_tests: list[str] | None = None,
                  run_tag: str = "") -> int:
    """SSH into cfg.url and run tau_regression.py, capturing all output to html_path."""
    inner = _build_remote_cmd(
        platform, cfg, profile_checks=profile_checks,
        tests=tests, skip_tests=skip_tests, run_tag=run_tag,
    )
    cmd   = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=30",
        "-o", "ServerAliveInterval=60",
        "-o", "ServerAliveCountMax=5",
        cfg.url,
        "bash -l -c " + shlex.quote(inner),
    ]
    print(f"  Launching {platform} → {cfg.url}", flush=True)
    with html_path.open("w", errors="replace") as fh:
        result = subprocess.run(
            cmd,
            stdout=fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    return result.returncode


def launch_tests(active_cfgs: list, date_dir: pathlib.Path, serial: bool = False,
                 profile_checks: bool = False,
                 tests: list[str] | None = None,
                 skip_tests: list[str] | None = None,
                 run_tag: str = "") -> dict[str, int]:
    """Launch all platforms in parallel; return {platform_name: exit_code}."""
    n = 1 if serial else (len(active_cfgs) or 1)
    platform_rcs: dict[str, int] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
        futures = {
            pool.submit(
                _run_platform,
                cfg.name,
                cfg,
                date_dir / f"{cfg.name}.html",
                profile_checks,
                tests,
                skip_tests,
                run_tag,
            ): cfg.name
            for cfg in active_cfgs
        }
        for fut in concurrent.futures.as_completed(futures):
            name = futures[fut]
            try:
                rc = fut.result()
            except Exception as exc:
                platform_rcs[name] = -1
                log_error(f"{name}: launcher exception: {exc}")
            else:
                platform_rcs[name] = rc
                if rc != 0:
                    print(f"{name} finished with exit code {rc}.", flush=True)
                else:
                    print(f"{name} completed successfully.", flush=True)
    print("All platform tests complete.", flush=True)
    return platform_rcs


# ── Results checking and publishing ────────────────────────────────────────────

def _short_msg(msg: str, limit: int = 220) -> str:
    """Collapse whitespace, trim boilerplate suffix, and cap length."""
    cleaned = re.sub(r"\s+", " ", html.unescape(msg)).strip()
    cleaned = re.sub(r"\s*[—-]\s*aborting before building TAU!$", "", cleaned)
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _classify_fehler(msg: str) -> str:
    """Categorize a FEHLER line as 'sanity', 'build', or 'test'."""
    low = msg.lower()
    if any(k in low for k in (
        "sanity check failed",
        "aborting before building tau",
        "spack load failed",
        "tau_root not found",
        "invalid run directory",
        "couldn't find config",
    )):
        return "sanity"
    if (
        "./configure " in low
        or "cleanbfd" in low
        or re.search(r"\bmake\b.*\bclean\s+install\b", low)
        or ("pdt" in low and any(k in low for k in ("failed", "not found", "skipping all tau builds")))
    ):
        return "build"
    return "test"


def _summarize_platform_failure(
    name: str, html_file: pathlib.Path, exit_code: int | None
) -> str | None:
    """Return a single concise failure summary for one platform, or None if OK."""
    if not html_file.is_file():
        if exit_code not in (0, None):
            return f"{name}: script/SSH failure (missing log, exit code {exit_code})"
        return None

    try:
        text = html_file.read_text(errors="replace")
    except OSError as exc:
        return f"{name}: could not read log ({exc})"

    is_incomplete = "</html>" not in text
    has_failure_marker = "Failure: Encountered" in text
    fehlers = [
        _short_msg(m)
        for m in re.findall(r"^FEHLER:\s*(.+)$", text, flags=re.MULTILINE)
    ]

    if not is_incomplete and not has_failure_marker and not fehlers and exit_code in (0, None):
        return None

    if is_incomplete and not fehlers:
        rc_note = f", exit code {exit_code}" if exit_code not in (0, None) else ""
        return f"{name}: script/SSH failure (INCOMPLETE log{rc_note})"

    sanity = [m for m in fehlers if _classify_fehler(m) == "sanity"]
    builds = [m for m in fehlers if _classify_fehler(m) == "build"]
    tests_ = [m for m in fehlers if _classify_fehler(m) == "test"]

    if sanity:
        return f"{name}: pre-build sanity check failed — {sanity[0]}"

    suffix = " [INCOMPLETE log]" if is_incomplete else ""
    if builds and not tests_:
        plural = "s" if len(builds) != 1 else ""
        return f"{name}: {len(builds)} TAU/PDT build failure{plural}{suffix} — {builds[0]}"
    if builds and tests_:
        total = len(builds) + len(tests_)
        return (
            f"{name}: {total} errors ({len(builds)} TAU/PDT build, {len(tests_)} test)"
            f"{suffix} — {builds[0]}"
        )
    if tests_:
        n = len(tests_)
        plural = "s" if n != 1 else ""
        if n > 1 and len(set(tests_)) == 1:
            return f"{name}: {n} test failures{suffix} ({n}x: {tests_[0]})"
        detail = f"first: {tests_[0]}" if n > 1 else tests_[0]
        return f"{name}: {n} test failure{plural}{suffix} ({detail})"

    rc_note = f"exit code {exit_code}" if exit_code not in (0, None) else "failure marker in log"
    return f"{name}: script failure ({rc_note}){suffix}"


def check_and_publish(
    date_dir: pathlib.Path,
    lprint,
    timing_lines: list | None = None,
    *,
    send_email: bool = True,
    platform_rcs: dict[str, int] | None = None,
) -> None:
    """Run checkresults.py, scp results to webhost, send email summary."""
    rcs = platform_rcs or {}

    # Run checkresults.py from the dated results directory
    r = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "checkresults.py"), TAU_BRANCH],
        cwd=str(date_dir),
        capture_output=True,
        text=True,
    )

    # Summarize each failing platform once (deduplicating exit code + HTML markers)
    platform_failures = 0
    seen_names: set[str] = set()
    overhead_warnings: list[str] = []
    for html_file in sorted(date_dir.glob("*.html")):
        if html_file.name == "fatal_error.html":
            continue
        name = html_file.stem
        seen_names.add(name)
        summary = _summarize_platform_failure(name, html_file, rcs.get(name))
        if summary:
            log_error(summary)
            platform_failures += 1
        # Evaluate reboot-safe rolling overhead history on the controlling host.
        try:
            html_text = html_file.read_text(encoding="utf-8", errors="replace")
            oh_rec = overhead_tracker.extract_record_from_html(html_text)
        except OSError:
            oh_rec = None
        if oh_rec is not None:
            hist_path = OVERHEAD_HIST_DIR / f"{name}.jsonl"
            history = overhead_tracker.load_history(hist_path)
            cfg_obj = configs.configurations.get(name)
            primary_url = getattr(cfg_obj, "_primary_url", getattr(cfg_obj, "url", "")) if cfg_obj else ""
            primary_host = primary_url.split(".")[0] if primary_url else ""
            oh_warns, oh_lines = overhead_tracker.evaluate_against_history(
                oh_rec, history, primary_host=primary_host
            )
            for ln in oh_lines:
                lprint(f"  [overhead] {ln}")
            for w in oh_warns:
                lprint(f"  WARNING [overhead]: {w}")
                overhead_warnings.append(w)
            # Only append to the rolling baseline when the platform passed cleanly.
            if summary is None:
                overhead_tracker.append_history(hist_path, oh_rec)

    for name, rc in sorted(rcs.items()):
        if name not in seen_names and rc != 0:
            summary = _summarize_platform_failure(name, date_dir / f"{name}.html", rc)
            if summary:
                log_error(summary)
                platform_failures += 1

    # Only report checkresults.py separately if it flagged an issue no platform summary covered
    if (r.returncode != 0 or "found an error!" in r.stdout) and platform_failures == 0 and not _errors:
        log_error("checkresults.py reported errors")

    passed  = not _errors
    subject = "TAU Regression OK" if passed else "TAU Regression Encountered Errors"
    status  = "PASSED" if passed else "FAILED"
    lprint(f"Result: {status}")

    # Copy dated results directory and index to web host (skip if WEBHOST not set).
    if WEBHOST:
        subprocess.run(["scp", "-r", str(date_dir),            f"{WEBHOST}:{WEBPATH}"], check=False)
        subprocess.run(["scp", str(RESULTS_DIR / "index.html"),f"{WEBHOST}:{WEBPATH}"], check=False)
    else:
        lprint(f"WARNING: WEBHOST not set — results kept locally in {date_dir}")

    # Build email body.
    body_lines = ["-- Testing Arch Suite --"]
    if timing_lines:
        body_lines.extend(timing_lines)
    body_lines.append(f"  Arch suite {status}")
    if WEBHOST and WEBPATH:
        if WEBURL:
            body_lines.append(f"  Results: {WEBURL}")
        else:
            body_lines.append(f"  Results published to {WEBHOST}:{WEBPATH}")
    else:
        body_lines.append(f"  Results stored locally in {RESULTS_DIR}")
    body_lines.append("")
    if _errors:
        body_lines.append("Failures:")
        body_lines.extend(f"  {e}" for e in _errors)
    else:
        body_lines.append("No failures detected.")
    if overhead_warnings:
        body_lines.append("")
        body_lines.append("Overhead Warnings:")
        body_lines.extend(f"  {w}" for w in overhead_warnings)
    body = "\n".join(body_lines) + "\n"

    today = pathlib.Path("/tmp/today")
    today.write_text(body)

    if WEBHOST:
        subprocess.run(["scp", str(today), f"{WEBHOST}:{WEBPATH}/today"], check=False)

    # Send mail via Resend SMTP (API key in ~/.resend_api_key, mode 600).
    msg = email.message.EmailMessage()
    msg["Subject"]    = subject
    msg["From"]       = EMAIL_FROM
    msg["To"]         = EMAIL_TO
    msg["Message-ID"] = email.utils.make_msgid(domain="resend.dev")
    msg["Date"]       = email.utils.formatdate()
    msg.set_content(body)
    if send_email:
        if not (EMAIL_TO and EMAIL_FROM and SMTP_HOST):
            lprint(
                "WARNING: Email settings incomplete — "
                "set EMAIL_TO, EMAIL_FROM, and SMTP_HOST in local_settings.py."
            )
        else:
            try:
                api_key = SMTP_KEY_FILE.read_text().strip()
                with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
                    smtp.login("resend", api_key)
                    smtp.sendmail(EMAIL_FROM, [EMAIL_TO], msg.as_bytes())
                lprint(f"Email sent to {EMAIL_TO}")
            except Exception as exc:
                log_error(f"Failed to send email: {exc}")
    else:
        lprint("Email skipped (--no-email)")


# ── Argument parsing ──────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="TAU regression test launcher.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Platform config names come from configs.configurations.\n"
            "Example:\n"
            "  runtests.py --tau-branch my-feature --configs yu pegasus"
        ),
    )
    parser.add_argument(
        "--tau-branch",
        metavar="BRANCH",
        default=None,
        help=f"TAU git branch to test (default: {TAU_BRANCH!r} as set in script)",
    )
    parser.add_argument(
        "--configs",
        nargs="+",
        metavar="NAME",
        help="One or more platform config names to run "
             "(default: ACTIVE_PLATFORMS list in script)",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Skip sending the results email (useful for manual/ad-hoc runs)",
    )
    parser.add_argument(
        "--no-update",
        action="store_true",
        help="Skip the git fetch/pull source update step",
    )
    parser.add_argument(
        "--serial",
        action="store_true",
        help="Run platform tests one at a time instead of in parallel",
    )
    parser.add_argument(
        "--profile-checks",
        action="store_true",
        help=(
            "Enable profile value checking on each remote worker: "
            "cross-run baseline comparison, cross-builder comparison, and "
            "structural invariant checks.  Off by default; enable when "
            "baselines are established and results are expected to be stable."
        ),
    )
    parser.add_argument(
        "--tests",
        nargs="+",
        metavar="TEST",
        help=(
            "Restrict each remote worker to tests whose name or buildDir matches "
            "one of these values (e.g. 'python', 'python_auto', 'mm_serial', "
            "'instrument_clean'). TAU configurations with no matching tests are "
            "skipped, so only the necessary TAU builds are performed. Overrides "
            "config.skip_tests."
        ),
    )
    parser.add_argument(
        "--skip-tests",
        nargs="+",
        metavar="TEST",
        help=(
            "Exclude tests whose name or buildDir matches one of these values "
            "(e.g. 'ebs_stress', 'io_mem_check_pthread'). Always applied, even "
            "when combined with --tests."
        ),
    )
    parser.add_argument(
        "--wait-lock", "--wait",
        dest="wait_lock",
        action="store_true",
        help=(
            "Wait if another runtests.py invocation holds a conflicting source "
            "or platform lock (default: fail fast with exit code 2)."
        ),
    )
    parser.add_argument(
        "--run-tag",
        metavar="TAG",
        default="",
        help=(
            "Optional suffix (alphanumeric, '.', '_', '-') isolating remote "
            "staging, test_root, and per-platform locks so ad-hoc runs can "
            "execute concurrently alongside an active cron run."
        ),
    )
    args = parser.parse_args()
    if args.run_tag and not re.match(r"^[A-Za-z0-9._-]+$", args.run_tag):
        parser.error(
            f"Invalid --run-tag {args.run_tag!r}: must match ^[A-Za-z0-9._-]+$"
        )
    if args.configs:
        unknown = [n for n in args.configs if n not in configs.configurations]
        if unknown:
            available = sorted(configs.configurations.keys())
            parser.error(
                f"Unknown config(s): {', '.join(unknown)}\n"
                f"Available configs: {', '.join(available)}"
            )
    return args


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> int:
    args = parse_args()

    global TAU_BRANCH
    if args.tau_branch:
        TAU_BRANCH = args.tau_branch

    # Resolve active configs (validate names at startup) before acquiring locks
    platform_names = args.configs if args.configs else ACTIVE_PLATFORMS
    if not platform_names:
        print(
            "WARNING: ACTIVE_PLATFORMS is empty — no tests will run.\n"
            "         Set ACTIVE_PLATFORMS in scripts/local_settings.py.",
            file=sys.stderr,
        )
    active_cfgs = []
    for name in platform_names:
        if name not in configs.configurations:
            log_error(f"Unknown platform '{name}' in ACTIVE_PLATFORMS")
        else:
            active_cfgs.append(configs.configurations[name])

    # Acquire concurrency locks before touching sources or creating results dirs
    # so overlapping cron/manual runs cannot clobber tau2/ or remote build trees.
    try:
        with acquire_run_locks(
            active_cfgs,
            will_update_source=not args.no_update,
            wait=args.wait_lock,
            run_tag=args.run_tag,
        ):
            return _main_locked(args, active_cfgs)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def _main_locked(args: argparse.Namespace, active_cfgs: list) -> int:
    now      = datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d_%H-%M")
    date_dir = RESULTS_DIR / date_str
    date_dir.mkdir(parents=True, exist_ok=True)

    (RESULTS_DIR / "recent.filename").write_text(date_str + "\n")

    log_path = pathlib.Path(f"/tmp/nightly-arch-test.{date_str}.log")
    print(f"Log:     {log_path}")
    print(f"Results: {date_dir}")

    ensure_ssh_agent()

    with log_path.open("w") as _log:

        def lprint(msg: str) -> None:
            ts   = datetime.datetime.now().strftime("%H:%M:%S")
            line = f"[{ts}] {msg}"
            print(line, flush=True)
            _log.write(line + "\n")
            _log.flush()

        lprint(f"Started at {now}")
        lprint(f"TAU_BRANCH = {TAU_BRANCH}")
        lprint(f"Platforms  = {[c.name for c in active_cfgs]}")

        t0 = time.monotonic()
        if args.no_update:
            lprint("=== update_source (skipped via --no-update) ===")
            source_ok = True
        else:
            lprint("=== update_source ===")
            source_ok = update_source()
            lprint(f"  done in {time.monotonic()-t0:.0f}s")

        if not source_ok:
            lprint("FATAL: source update failed — skipping tests, sending error email.")
            write_fatal_html(date_dir, _errors)
            check_and_publish(date_dir, lprint, send_email=not args.no_email)
        else:
            tau2_path = str(REPO_ROOT / "tau2")
            branch_r = subprocess.run(
                ["git", "-C", tau2_path, "branch"],
                capture_output=True, text=True,
            )
            log_r = subprocess.run(
                ["git", "-C", tau2_path, "log", "-1",
                 "--pretty=format:%h  %ad  %s", "--date=format:%Y-%m-%d %H:%M"],
                capture_output=True, text=True,
            )
            lprint(f"TAU git branch:\n{branch_r.stdout.rstrip()}")
            lprint(f"TAU HEAD commit: {log_r.stdout.strip()}")

            t0 = time.monotonic()
            lprint("=== ensure_npb ===")
            ensure_npb()
            lprint(f"  done in {time.monotonic()-t0:.0f}s")

            t0 = time.monotonic()
            lprint("=== resolve_target_hosts ===")
            resolve_target_hosts(active_cfgs, lprint)
            lprint(f"  done in {time.monotonic()-t0:.0f}s")

            t0 = time.monotonic()
            lprint("=== local_copy ===")
            local_copy(active_cfgs, run_tag=args.run_tag)
            upload_elapsed = time.monotonic() - t0
            lprint(f"  done in {upload_elapsed:.0f}s")

            t0 = time.monotonic()
            lprint("=== launch_tests ===")
            platform_rcs = launch_tests(
                active_cfgs, date_dir, serial=args.serial,
                profile_checks=args.profile_checks,
                tests=args.tests,
                skip_tests=args.skip_tests,
                run_tag=args.run_tag,
            )
            tests_elapsed = time.monotonic() - t0
            lprint(f"  done in {tests_elapsed:.0f}s")

            lprint("=== check_and_publish ===")
            check_and_publish(
                date_dir,
                lprint,
                timing_lines=[
                    f"  Update/Upload completed in {fmt_duration(upload_elapsed)}",
                    f"  Tests completed in {fmt_duration(tests_elapsed)}",
                ],
                send_email=not args.no_email,
                platform_rcs=platform_rcs,
            )

        lprint(f"Ended at {datetime.datetime.now()}")
        lprint(f"Total errors: {len(_errors)}")

    # Archive to cold storage if COLD_STORAGE is configured in local_settings.py.
    if COLD_STORAGE:
        cold = pathlib.Path(COLD_STORAGE)
        cold.mkdir(parents=True, exist_ok=True)
        shutil.move(str(date_dir), str(cold))

    return len(_errors)


if __name__ == "__main__":
    sys.exit(main())
