# AGENTS.md — TAU2 Regression Test Suite

This repository (`tau2-testsuite`) is an automated multi-platform build and regression test harness for [TAU](https://www.cs.uoregon.edu/research/tau) (`tau2`) and PDT (`pdtoolkit`). A controlling host syncs sources to remote HPC targets over SSH/rsync, runs a matrix of TAU configurations and example applications on each target, collects HTML logs, updates an index page, and optionally emails a pass/fail summary.

---

## Important Rules for AI Assistants

- **Do NOT read `results/*/*.html` files directly into context.** Each platform HTML report is typically 3–5+ MB of verbose compiler and test output. Always inspect them with targeted shell commands:
  ```bash
  # Error counts per platform
  grep -c "FEHLER:" results/<YYYY-MM-DD_HH-MM>/*.html

  # First failure with preceding context
  grep -n -B 15 -m 1 "FEHLER:" results/<YYYY-MM-DD_HH-MM>/<platform>.html

  # Check startup / environment / sanity check section
  head -n 160 results/<YYYY-MM-DD_HH-MM>/<platform>.html
  ```
- **Check for currently running tests before launching `runtests.py`.** Run `pgrep -af "runtests\.py|tau_regression\.py"` (and check `results/` for an active dated directory) before starting a new test run. `runtests.py` uses `fcntl.flock` locks (exclusive `source.lock` when updating sources, shared `source.lock` under `--no-update`, and per-platform `platform-<name>[-<tag>].lock`), failing fast with exit code `2` and the holder's PID/command if a conflicting run is active. Depending on the situation:
  - **Do NOT disrupt or kill an in-progress run without explicit user approval.** If a stale or superseded run should be terminated, ask the user first.
  - Use **`--run-tag <tag>`** (with `--no-update --no-email`) to run an isolated ad-hoc test alongside an active cron/manual run on the same platform (isolates remote staging, `test_root`, and platform lock to `-<tag>`).
  - Use **`--wait`** (alias `--wait-lock`) when you want the new run to wait cleanly until the active run finishes.
- **Successful test results are moved to `~/public_html/tau_regression` and put on the head of `index.html` there.** Results remaining in `results/` are either from aborted runs or runs in progress.
- **Never commit or leak `scripts/local_settings.py`.** It is gitignored and holds user/site-specific settings (active platform list, web host, email/SMTP config, remote home paths). Use `scripts/local_settings.example.py` as the reference template.
- **Do not modify `tau2/` or `pdtoolkit/`** unless explicitly asked — they are separately cloned git repositories checked out and pulled by `runtests.py`.
- **Fix root causes, do not silence failures or warnings.** Unless explicitly directed by the user, resolve test failures (`FEHLER`) and warnings (`BEWARE`, including `overhead_tracker.py` scaling/regression alerts) by fixing the underlying core issue in TAU or the platform environment — never by weakening thresholds, adding workarounds to hide known bugs, or bypassing reports of real issues.

---

## Repository Layout

```text
tau2-testsuite/
├── AGENTS.md                        # This file
├── scripts/
│   ├── runtests.sh                  # Thin cron bootstrap wrapper -> exec python3 runtests.py
│   ├── runtests.py                  # Controller: flock concurrency locks, git pull, NPB setup, rsync, parallel SSH launch, overhead tracking, publish/email
│   ├── tau_regression.py            # Remote worker: env setup, MPI/SLURM/Python sanity checks, PDT/TAU build, test matrix, output/core checks
│   ├── correctness_checks.py        # Pure-Python measurement validators (OTF2 & Perfetto traces, PAPI, GPU, MPI messages, select/throttle, XML, OpenMP/Python/phase/runtime features)
│   ├── configs.py                   # Target platform definitions (Configuration / ModuleConfiguration) and test_root()
│   ├── tests.py                     # Test matrix definitions (TauBuilder, TauExec, TauEnv, TestApp, TAUConfiguration, build_app_list)
│   ├── overhead_tracker.py          # Reboot-safe rolling overhead regression tracking (worker marker + controller JSONL median checks)
│   ├── envmod.py                    # Python wrapper around Environment Modules / Lmod (with PrgEnv-* smart_load swap)
│   ├── checkresults.py              # Parses dated results/*.html, updates results/index.html with flock
│   ├── local_settings.example.py    # Template for site-specific overrides
│   ├── local_settings.py            # (gitignored) Local overrides imported by runtests.py
│   └── configs_archive.py           # Legacy/archived platform configs (not actively imported)
├── programs/                        # Harness-owned C/C++/GPU/Fortran test programs (synced to remotes with scripts/ & tau2/)
│   ├── ebs_stress/                  # Deterministic EBS/PAPI/allocator/IO deadlock stress test (pthread, MPI, OpenMP)
│   ├── lock_stress/                 # Non-EBS stochastic locking & tracer-flush stress test (LockDB, BFD/CompInst, -io/-memory, OMPT)
│   ├── io_mem_check/                # Deterministic POSIX + stdio I/O, C heap allocators, C++ new[]/delete[], leak & memdbg correctness test
│   ├── papi_check/                  # Portable scaling-law, cache/branch contrast, Incl/Excl conservation, pthread isolation, multiplex & FP PAPI accuracy test
│   ├── gpu_check/                   # Deterministic CUDA, ROCm/HIP, and oneAPI/Level Zero kernel count/duration, memcpy, NVTX/ROCTX, UM & PC sampling accuracy tests
│   ├── select_check/                # Compile-time (PDT, CompInst, SALT, LLVM) & runtime (TAU_SELECT_FILE) selective instrumentation correctness test
│   ├── throttle_check/              # Deterministic runtime throttling test verifying [THROTTLED] engages on hot leaf and spares unthrottled sibling
│   ├── overhead_bench/              # Paired CLOCK_THREAD_CPUTIME_ID per-call overhead, 4T scaling, and RSS microbenchmark
│   ├── fork_test/                   # Serial fork() + PAPI re-initialization test
│   ├── mpi_modern/                  # MPI-3 non-blocking collectives, RMA, communicator split, MPI-4 _c, plus deterministic ring P2P/Allreduce message-volume & comm-matrix check
│   └── mpi_f08/                     # Fortran 2008 `use mpi_f08` profiling test
├── overhead_history/                # (gitignored) Controller-side persistent <platform>.jsonl rolling overhead history
├── results/
│   ├── index.template.html          # HTML template used by checkresults.py (has <!-- ROWS --> marker)
│   ├── index.html                   # (gitignored) Generated run summary table
│   └── YYYY-MM-DD_HH-MM/            # (gitignored) Per-run directory of <config>.html reports
├── tau2/                            # (gitignored) Cloned TAU2 source tree
└── pdtoolkit/                       # (gitignored) Cloned PDT source tree
```

---

## Architecture & Execution Flow

1. **Bootstrap (`scripts/runtests.sh` -> `scripts/runtests.py`)**
   - `runtests.sh` sets `USER` and `PATH` for cron runs and executes `runtests.py "$@"`.
   - `runtests.py` imports `configs` and overrides defaults from `scripts/local_settings.py`.
   - Ensures an SSH agent is available (`ensure_ssh_agent()` — uses live `SSH_AUTH_SOCK` interactively, or `keychain --noask --eval` under cron).
2. **Source & Benchmark Provisioning (`runtests.py`)**
   - `update_source()`: clones (if missing), fetches, checks out `TAU_BRANCH`, pulls, and initializes submodules for `tau2` and `pdtoolkit`. On fatal failure, writes `fatal_error.html` and aborts cleanly.
   - `ensure_npb()`: ensures `tau2/examples/NPB3.4-MPI` exists (downloading from NASA if missing) and idempotently patches `config/make.def` to use `tau_cc.sh`/`tau_f90.sh` and `DEFAULT_FFLAGS` / `LEGACY_FFLAGS` / `EXTRA_FFLAGS`.
3. **Staging & Remote Launch (`runtests.py`)**
   - Acquires controller-side `fcntl.flock` locks via `acquire_run_locks()` (exclusive `source.lock` unless `--no-update`, plus sorted per-platform `platform-<name>[-<tag>].lock`), failing fast with exit code `2` unless `--wait`/`--wait-lock` or a distinct `--run-tag` is passed.
   - `local_copy()`: `rsync`s the repo root to `<remoteHome>/TAU_REGRESSION/<REPO_NAME>[-<run_tag>]/` on each unique `(url, remoteHome)` pair (serialized per host+tag via `_host_staging_lock()`).
   - `launch_tests()`: runs all selected platforms in parallel via `ThreadPoolExecutor` (or sequentially with `--serial`).
   - On each target, SSH executes `bash -l -c ...` (with `ServerAliveInterval=60` and `ServerAliveCountMax=5`) to sync `scripts/`, `programs/`, and `tau2/` into `configs.test_root(cfg.runroot, platform, run_tag=...)` (`<runroot>/TAU_REGRESSION/tau2-testsuite-<platform>[-<run_tag>]`).
   - **Smart PDT caching**: `pdtoolkit` is only re-synced when missing or when its git `HEAD` differs from staging; otherwise `pdtoolkit/no-build` is touched so `tau_regression.py` skips rebuilding PDT.
   - Runs `python3 <dest>/scripts/tau_regression.py <platform> <runroot> [--tests ...] [--skip-tests ...] [--run-tag ...]` and streams combined stdout/stderr directly into `results/<date>/<platform>.html`.
4. **Remote Worker Execution (`scripts/tau_regression.py`)**
   - Sets up PATH, loads environment modules (`config.prepare()` via `envmod.py`), applies `config.envVars` (`applyConfigEnvironment()`), and captures `spack load --sh --first ...` into `spackEnv`.
   - Prints system/compiler info (`printSysInfo()`).
   - Builds the list of `TAUConfiguration` entries (`build_app_list()`) and applies any `--tests` filter (`filter_buildapps()`).
   - **Pre-build MPI / SLURM Sanity Check (`checkMpiSanity()` / `checkSlurmAvailability()`)**:
     - Runs *before* deleting `<arch>/` or building PDT/TAU.
     - Skipped if no MPI or SLURM tests are scheduled (e.g., `minimal=True` or `--tests` selecting only serial tests).
     - Verifies the launcher executable from `mpiBefore`/`seqBefore` exists in `PATH`.
     - If `srun` is used (with **or without** `-p <partition>`), verifies usable nodes via `sinfo` and runs an immediate allocation probe (`srun --job-name=tau_health_check --immediate=15 ... true`). On failure for `mpiBefore`, prints `sinfo`/`squeue` diagnostics, records `FEHLER`, skips MPI tests/builds (`skip_mpi_tests()`), and continues with non-MPI tests rather than aborting the whole run.
     - Compiles and launches a minimal C `MPI_Init`/`MPI_Barrier`/`MPI_Finalize` test inside `TEST_ROOT` using the platform's MPI C compiler (`cc` on Cray, `mpiicx`/`mpiicc`/`mpicc` on Intel, `mpicc` otherwise) and `config.mpiBefore`. Verifies clean exit, non-singleton communicator (catches PMI/PMIx mismatches), and expected rank count. (On SLURM-backed MPI configs, a launch failure/timeout records `FEHLER` and skips MPI tests rather than aborting non-MPI tests.)
   - **Build Phase (`batchBuildTAU()`)**: builds PDT (unless `no-build` exists), optionally runs `cleanBFD`, then configures and installs each TAU configuration in `buildApps` (omitting `-pdt=...` for `NoPdtConf` when `config.test_no_pdt=True`), recording `.active_stub` on each `TAUConfiguration.stub`.
   - **Test Phase (`RunAllTests()`)**: iterates `tauBuild` -> `tauTest` (resolving `rootDir`: `examples`, `tests/programs`, or harness `programs/`, and gating on `configRequirements`/`stubRequirements`) -> `tauTestBuild` (PDT, CompInst, plus auto-gated SALT-FM `-optSaltInst` and LLVM plugin `-optLLVMPluginInst`) -> `tauExec` (`noExec`, `ioMemExec`, `ebsExec`, `ioMemEbsExec`, GPU execs including `-cupti`/`-cupti_pc`, `-rocm`/`-rocm_pc`, `-l0`) -> `tauEnv` (`defaultEnv`, `mergedEnv`, `otf2Env`, `perfettoEnv`, `smokeEnv`, `nullPluginEnv`, stress/overhead/runtime-feature envs). Exports both `TAU_MAKEFILE` and `TAU_TEST_MAKEFILE` so non-redundant `examples/validate/*` tests run natively without the `tau_validate` driver.
     - On success: checks optional `expectedStdout` sentinel; `CheckOutput()` checks profile files (skipped when `expectProfile=False`, e.g., `examples/selective_instrumentation/run_all.sh`), negative node indices, PAPI sanity (`checkPapiProfiles()`), always-on structural invariants (`checkProfileInvariants()` on flat profiles and strict `validate_merged_xml_invariants()` on `tauprofile.xml`), and trace semantic sanity (`checkTraces()` via `correctness_checks.py` — streaming TAU's bundled `otf2-print` for OTF2 and decoding `tau.perfetto.gz` with a pure-Python protobuf wire parser for Perfetto, checking framing, `InternedData` resolution, per-track timestamp monotonicity, balanced `ENTER`/`LEAVE` or `SLICE_BEGIN`/`SLICE_END`, and expected regions/MPI ranks). Also dispatches deterministic correctness validators (`requireSamples`, `ioMemVerify`, `papiVerify`, `gpuVerify`, `requireGpuPcSamples`, `gpuMultiRankVerify`, `mpiMsgVerify`, `selectVerify`, `throttleVerify`, `phaseVerify`, `openmpVerify`, `pythonVerify`, and runtime feature checks for `callsiteEnv`, `heapHeadroomEnv` with `TAU_TRACK_MEMORY_FOOTPRINT=1`, and `ebsUnwindEnv`). When `TAU_PROFILE_CHECKS=1` (`--profile-checks`), runs cross-run baseline diffing and cross-builder diffing via `tau2/tools/src/tau_diff.py` (with baselines cached at `$HOME/TAU_REGRESSION/profile_cache-<config>`).
     - After all tests: if `overhead_bench` ran, emits an HTML overhead summary table, checks immediate no-history scaling/ceiling invariants, and embeds `<!-- TAU_OVERHEAD_JSON: {...} -->`.
     - On failure/timeout: `collectFailureDiagnostics()` extracts any `BACKTRACE(...)` metadata from freshly written TAU profiles and runs `gdb --batch` on plain local `core*` files if present (skipped when a SLURM job timed out pending in queue).
     - **SLURM queue-timeout circuit breaker**: if `_SLURM_QUEUE_TIMEOUT_LIMIT` (3) consecutive SLURM MPI jobs time out while still pending (`state=PD`), `RunAllTests()` records a `FEHLER`, stops retrying MPI tests, records remaining MPI tests in the Skipped Tests Summary, and continues executing non-MPI tests.
5. **Results Aggregation & Publishing (`runtests.py` + `checkresults.py` + `overhead_tracker.py`)**
   - `checkresults.py` scans `*.html` in the dated run directory for `"Failure: Encountered"` and closing `"</html>"` (marking truncated logs as `INCOMPLETE`), then prepends a row to `results/index.html` under an `fcntl.flock` lock.
   - `runtests.py` scans HTML files for failure markers, extracts any `<!-- TAU_OVERHEAD_JSON: ... -->` records and evaluates them against the controller's persistent `overhead_history/<platform>.jsonl` rolling 7-run median (appending clean runs and surfacing overhead warnings in the email summary), optionally `scp`s results to `WEBHOST:WEBPATH`, emails a summary via Resend SMTP, and moves `date_dir` to `COLD_STORAGE` if configured.

---

## Key Conventions & Gotchas

1. **HTML Output Protocol (Critical)**
   - `tau_regression.py` writes an HTML document directly to stdout.
   - `error(msg)` increments `errorsFound` and prints `FEHLER: ...`; `warning(msg)` increments `warningsFound` and prints `BEWARE: ...`.
   - `end(code)` emits `Failure: Encountered N errors` (or `No Errors!`), closes `</body></html>`, and exits with `errorsFound`.
   - **Always abort fatal errors with `error("..."); end(-1)`** so `checkresults.py` records a clean failure rather than `INCOMPLETE`. Never let uncaught exceptions terminate `tau_regression.py` mid-HTML.

2. **`spackEnv` Is NOT in Python's `os.environ`**
   - `spack load --sh --first <pkgs>` output is stored in the module global `spackEnv` and prepended to every bash command executed by `system()` and `_run_check_cmd()`.
   - Do **not** use `shutil.which()` or bare `subprocess.run()` in `tau_regression.py` when checking for Spack-provided compilers, MPI wrappers, or launchers — run them through `bash` with `spackEnv` (e.g., `_run_check_cmd()`).

3. **Shared Filesystem Requirement on SLURM Clusters**
   - Compute nodes on multi-node SLURM systems (`gary`, `gilgamesh_nvhpc`) cannot access the login node's `/tmp`; those configs set `runroot` to a shared filesystem path (e.g., `/home/users/.../regression`).
   - Any temporary executable run via `srun` (including the MPI sanity smoke test) must be created under `TEST_ROOT`, not `/tmp`.

4. **Timeouts & Signal Propagation (`system()`)**
   - `system()` launches commands with `start_new_session=True` (and tags leading `srun` commands with a unique `--job-name`). On timeout, it captures process/host/SLURM context (`ps`, `uptime`, `free`, `squeue`/`sinfo`), distinguishes SLURM queue timeouts (`PD`) from running execution timeouts (`R`) and local timeouts, then runs a staged teardown: sending `SIGQUIT` to application leaf PIDs only (or `scancel --signal=QUIT <jobid>` on SLURM) while leaving launchers alive so TAU's in-process signal handler (`TAU_TRACK_SIGNALS=1`, `TAU_ECHO_BACKTRACE=1` set globally in `configs.py`) can emit backtraces, with an optional live `gdb` fallback when `ptrace_scope == 0`, before escalating to `SIGTERM` and `SIGKILL` and normalizing the exit code to `124`.

5. **Dynamic Environment Tokens & Applicability Gating in `tests.py`**
   - Both `TestApp.testEnv` and `TauEnv.environment` support `@@TAU_MAKEFILE:BINDINGS_DIR@@`, `@@TAU_MAKEFILE:SHARED_DIR@@`, and `@@TAU_MAKEFILE:<VAR>@@`, resolved at test time from the active `TAU_MAKEFILE`.
   - `TestApp.name` provides a canonical unique identifier (defaulting to `buildDir`, explicitly set when multiple `TestApp`s share a `buildDir`, e.g., `io_mem_check_serial`, `ebs_stress_mpi`, `mm_serial`, `python_auto`). Selectors in `--tests`, `--skip-tests`, and `Configuration.skip_tests` match either `TestApp.name` or `TestApp.buildDir`.
   - `TestApp.configRequirements` gates tests on `Configuration` capability flags (e.g., `{"use_libpython": True}`, `{"use_mpi_f08": True}`), while `TestApp.stubRequirements` gates on non-empty variables in the active stub Makefile (e.g., `["TAU_F90"]`, `["TAU_F90", "PDTDIR"]`).
   - `Configuration.skip_tests` (`dict[str, str]`, mapping test `name` or `buildDir` to a reason string) allows per-platform single-test skips or temporary xfails without adding ad-hoc booleans; explicitly requesting a test via `--tests` overrides `config.skip_tests` (with a log note), while `--skip-tests` always excludes. All skipped tests (from `config.skip_tests`, `--skip-tests`, `configRequirements`, and `stubRequirements`) are summarized in a **"Skipped Tests Summary"** table at the end of each HTML report.
   - `TauBuilder.requiresSalt` / `requiresLLVMPlugin`, `TauExec.requiresCudaPcSampling`, and `TauEnv` flags (`requiresMPI`, `requiresPAPI`, `requiresLibunwind`, `noExecOnly`, `ebsOnly`, `memOnly`, `requiredPluginFile`, `extraArgs`) prevent redundant runs and skip cleanly when optional dependencies are absent.

6. **Fortran Legacy Flags on Non-GCC Compilers**
   - `ensure_npb()` injects `LEGACY_FFLAGS ?= -std=legacy` into NPB's `config/make.def`. Compilers that reject `-std=legacy` (`amdflang`, Cray `ftn`) override it via `config.envVars |= {'LEGACY_FFLAGS': ''}` in `configs.py`.

7. **Shared NFS & `/tmp` Reboot Persistence**
   - Most remote hosts share `$HOME` over NFS while running tests under `/tmp/regression` (which is wiped on reboot).
   - Persistent remote state (like `--profile-checks` cache) must be stored under `$HOME/TAU_REGRESSION/` with a config-specific suffix (`profile_cache-<config>`).
   - Rolling overhead baselines live exclusively on the controlling host (`overhead_history/<platform>.jsonl`), avoiding both `/tmp` loss and parallel NFS write collisions.

8. **PDT `cparse` & Selective Instrumentation Syntax in `programs/`**
   - Harness C tests compiled via `tau_cc.sh` (`programs/ebs_stress/`, `lock_stress/`, `io_mem_check/`, `papi_check/`, `select_check/`, `throttle_check/`, `overhead_bench/`, `mpi_modern/`, `fork_test/`) must stay C89-compatible (declarations before statements, no macro-generated function bodies, guard GCC `__atomic_*` builtins with `!defined(PDT_PARSER)`) so PDT's `cparse` and `tau_instrumentor` instrument them cleanly without falling back.
   - In `.tau` selective instrumentation files, a leading `#` at column 0 is parsed as a **comment**, not a wildcard; leading wildcards must be double-quoted (e.g., `"#sel_included_func#"`).
   - Note that `TAU_TRACK_HEADROOM` is permanently disabled in `tau2`; use `TAU_TRACK_MEMORY_FOOTPRINT=1` (as in `heapHeadroomEnv`) to track `VmRSS` / `VmHWM` alongside `TAU_TRACK_HEAP=1`.

---

## Common Commands for Development & Verification

```bash
# Check for active regression runs before launching a new one
pgrep -af "runtests\.py|tau_regression\.py" || true

# Syntax-check all driver scripts
python3 -m py_compile scripts/tau_regression.py scripts/runtests.py \
  scripts/configs.py scripts/tests.py scripts/checkresults.py \
  scripts/envmod.py scripts/overhead_tracker.py scripts/correctness_checks.py

# Run a fast, targeted test on a single platform without updating git or emailing
python3 scripts/runtests.py --configs yu --tests instrument_clean --no-update --no-email

# Run an isolated ad-hoc test without disturbing an active cron/manual run on the same platform
python3 scripts/runtests.py --configs yu --run-tag dev1 --tests papi_check_serial select_check --no-update --no-email

# Queue cleanly behind an active run if a lock is held
python3 scripts/runtests.py --configs yu --wait --tests mpi_modern --no-update --no-email

# Run the deterministic measurement correctness tests on a single platform
python3 scripts/runtests.py --configs yu --tests papi_check select_check selective_instrumentation throttle_check io_mem_check mpi_modern --no-update --no-email

# Run all tests except slow/known-hanging ones on a single platform
python3 scripts/runtests.py --configs yu --skip-tests ebs_stress --no-update --no-email

# Run concurrency stress and overhead microbenchmark tests on a single platform
python3 scripts/runtests.py --configs yu --tests ebs_stress lock_stress overhead_bench --no-update --no-email

# Run a single platform directly (when test tree is already staged)
python3 scripts/tau_regression.py yu /tmp/regression --tests mm > /tmp/yu_test.html

# Enable profile comparison / invariant checks
python3 scripts/runtests.py --configs yu --profile-checks --no-update --no-email
```

`tau_regression.py` guards its CLI entrypoint with `if __name__ == "__main__":`, so its helper functions (`checkMpiSanity`, `checkSlurmAvailability`, `filter_buildapps`, `system`, etc.) and `correctness_checks.py` validators can be imported and unit-tested directly in Python without triggering a full regression run.
