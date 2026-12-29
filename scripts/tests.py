import os

TAUOPTIONS = "TAU_OPTIONS"
TAUMAKE = "TAU_MAKEFILE"
TAUTESTMAKE = "TAU_TEST_MAKEFILE"
mpi = "mpi"
opari = "opari"
cuda = "cuda"
phase = "phase"
pthread = "pthread"
vtf = "vtf"
scorep = "scorep"
openmp = "openmp"
rocm = "rocm"
python = "python"
no_pdt = "no_pdt"
dyninst = "dyninst"
TAU_DYNAMIC_TOK_PREFIX = "@@TAU_MAKEFILE:"
TAU_DYNAMIC_TOK_SUFFIX = "@@"
TAU_PYTHON_BINDINGS_DIR = TAU_DYNAMIC_TOK_PREFIX + "BINDINGS_DIR" + TAU_DYNAMIC_TOK_SUFFIX
TAU_SHARED_DIR = TAU_DYNAMIC_TOK_PREFIX + "SHARED_DIR" + TAU_DYNAMIC_TOK_SUFFIX


def setEnviron(variable, value, config, runenv=True):
    print("<b><pre> export " +
          variable + "=\"" + value + "\"</pre></b>")
    if runenv:
        config.envVarsExport.add(variable)
    os.environ[variable] = value

def unsetEnviron(variable, config):
    print("<b><pre> unset " + variable + "</pre></b>")
    config.envVarsExport.discard(variable)
    os.environ.pop(variable, None)


class TauBuilder:
    def __init__(self, name):
        self.tauOptions = ["-optNoRevert", "-optVerbose"]
        self.name = name
        self.isShared = False
        self.requiresSalt = False
        self.requiresLLVMPlugin = False

    def setTauOptions(self, config, stub):
        print("<details><summary><b>Set Build Environment</b></summary>")
        print( os.getcwd() + " >")
        envval = " ".join(self.tauOptions)
        #envval = "\"" + envval + "\""
        setEnviron(TAUOPTIONS, envval, config, False)
        setEnviron(TAUMAKE, stub, config, False)
        setEnviron(TAUTESTMAKE, stub, config, False)
        print("</details>")

    def unsetTauOptions(self, config):
        print("<details><summary><b>Clear Build Environment</b></summary>")
        print( os.getcwd() + " >")
        unsetEnviron(TAUOPTIONS, config)
        unsetEnviron(TAUMAKE, config)
        unsetEnviron(TAUTESTMAKE, config)
        print("</details>")

profile = "profile"
merged = "merged"

class TauEnv:
    def __init__(self, name):
        self.name = name
        # Note: TAU_METRICS is intentionally omitted from the default dict so
        # resolveFor() supplies the platform's PAPI/CUDA metrics.  Any TauEnv
        # that explicitly sets "TAU_METRICS" in self.environment has that value
        # honored verbatim (never silently overwritten).
        self.environment = {"TAU_TRACE": "1", "TAU_PROFILE": "1", "TAU_TRACK_MESSAGE": "1", "TAU_COMM_MATRIX": "1", "TAU_TRACK_IO_PARAMS": "1", "OMP_NUM_THREADS": "4", "SCOREP_PROFILING_FORMAT": "TAU_SNAPSHOT",
                            "TAU_THROTTLE_PERCALL": "50", "TAU_CALLPATH": "1", "TAU_EBS_PERIOD": "5000"}  # , "TAU_EBS_UNWIND":"1"}  # ,"TAU_CALLSITE":"1","TAU_VERBOSE":"1", "TAU_TRACK_HEADROOM":"1","TAU_TRACK_HEAP":"1",
        # Set requiresMPI=True on environments that only apply to MPI tests (e.g. mergedEnv).
        self.requiresMPI = False
        # Set requiresPAPI=True on environments that require a PAPI-enabled build (e.g. papiEnv).
        self.requiresPAPI = False
        # Set requiresLibunwind=True on environments requiring libunwind (e.g. callsiteEnv, ebsUnwindEnv).
        self.requiresLibunwind = False
        # Set noExecOnly=True to run this env only when tau_exec is NOT active (avoids redundant runs).
        self.noExecOnly = False
        # Set ebsOnly=True / memOnly=True to restrict an env to EBS or -memory tau_exec runs.
        self.ebsOnly = False
        self.memOnly = False
        # Optional plugin .so filename that must exist in SHARED_DIR before running this env.
        self.requiredPluginFile = ""
        # Optional explicit TAU_METRICS override (legacy alias; prefer setting
        # self.environment["TAU_METRICS"] directly, which resolveFor() honors).
        self.metricsOverride = ""
        # Set useMultiplexMetrics=True on multiplexed PAPI envs so platforms
        # with heterogeneous nodes can override TAU_METRICS via config.multiplex_metrics.
        self.useMultiplexMetrics = False
        # Set usePapiFpMetric=True for auto-gated FP preset check (PAPI_DP_OPS / PAPI_FP_OPS).
        self.usePapiFpMetric = False
        # Set noPcSampling=True to skip this env when a PC-sampling tauExec is active.
        self.noPcSampling = False
        # Optional extra CLI arguments appended to the test binary for this env.
        self.extraArgs = ""

    def isCompatibleWith(self, test, config):
        """Return False if this environment should be skipped for the given test and config."""
        if self.requiresMPI and not test.useMPI:
            return False
        if self.requiresPAPI and config.papi == "":
            return False
        if self.requiresLibunwind and config.libunwind == "":
            return False
        return True

    def resolveFor(self, config, tauExec):
        """Return a resolved copy of the environment dict for this (config, tauExec) combination.

        This leaves self.environment unchanged and encodes all runtime decisions
        (metrics selection, trace suppression for EBS/memory, callsite availability)
        in the returned dict rather than in the driver loop.

        Any explicit TAU_METRICS set in self.environment (or self.metricsOverride)
        is preserved verbatim.  Only when TAU_METRICS is omitted does resolveFor()
        supply the platform's default metrics (preferring PAPI metrics when the
        platform has PAPI configured).
        """
        env = dict(self.environment)
        # Metrics: preserve explicit settings verbatim (allowing per-platform
        # multiplex_metrics override for multiplexed envs); fill platform default
        # only when omitted.
        if self.metricsOverride:
            env["TAU_METRICS"] = self.metricsOverride
        elif self.useMultiplexMetrics and getattr(config, "multiplex_metrics", ""):
            env["TAU_METRICS"] = "TIME:" + config.multiplex_metrics
        elif not env.get("TAU_METRICS"):
            if tauExec.gpu and config.cuda != "":
                env["TAU_METRICS"] = (
                    "TIME:" + config.cudametrics if config.cudametrics else "TIME"
                )
            elif config.papi != "" and config.metrics:
                env["TAU_METRICS"] = "TIME:" + config.metrics
            else:
                env["TAU_METRICS"] = "TIME"
        # EBS and memory profiling are incompatible with tracing.
        if tauExec.useEBS or tauExec.useMemory:
            env["TAU_TRACE"] = "0"
        # Callsite unwinding requires libunwind.
        if config.libunwind == "":
            env["TAU_CALLSITE"] = "0"
        return env

    def setTauRunEnvironment(self, config, resolvedEnv=None):
        print("<details><summary><b>Set Run Environment</b></summary>")
        print(os.getcwd() + ">")
        env = resolvedEnv if resolvedEnv is not None else self.environment
        for var, val in env.items():
            setEnviron(var, val, config)
        print("</details>")

    def unsetTauRunEnvironment(self, config, resolvedEnv=None):
        print("<details><summary><b>Clear Run Environment</b></summary>")
        print(os.getcwd() + ">")
        env = resolvedEnv if resolvedEnv is not None else self.environment
        for var, val in env.items():
            unsetEnviron(var, config)
        print("</details>")

defaultEnv = TauEnv("defaultEnv")
mergedEnv = TauEnv("mergedEnv")
mergedEnv.requiresMPI = True

TAU_PROFILE_FORMAT = "TAU_PROFILE_FORMAT"
mergedEnv.environment[TAU_PROFILE_FORMAT] = "merged"
# These two options are currently incompatible!
mergedEnv.environment["TAU_TRACK_HEAP"] = "0"

callEnv = TauEnv("callEnv")
callEnv.environment["TAU_CALLPATH"] = "1"

compEnv = TauEnv("compEnv")
compEnv.noExecOnly = True
compEnv.environment["TAU_COMPENSATE"] = "1"
compEnv.environment["TAU_TRACE"] = "0"

callsiteEnv = TauEnv("callsiteEnv")
callsiteEnv.requiresLibunwind = True
callsiteEnv.noExecOnly = True
callsiteEnv.environment["TAU_CALLSITE"] = "1"
callsiteEnv.environment["TAU_TRACE"] = "0"

heapHeadroomEnv = TauEnv("heapHeadroomEnv")
heapHeadroomEnv.noExecOnly = True
heapHeadroomEnv.environment["TAU_TRACK_HEAP"] = "1"
heapHeadroomEnv.environment["TAU_TRACK_MEMORY_FOOTPRINT"] = "1"
heapHeadroomEnv.environment["TAU_TRACK_HEADROOM"] = "1"
heapHeadroomEnv.environment["TAU_TRACE"] = "0"

ebsUnwindEnv = TauEnv("ebsUnwindEnv")
ebsUnwindEnv.requiresLibunwind = True
ebsUnwindEnv.ebsOnly = True
ebsUnwindEnv.environment["TAU_EBS_UNWIND"] = "1"
ebsUnwindEnv.environment["TAU_EBS_PERIOD"] = "1000"
ebsUnwindEnv.environment["TAU_TRACE"] = "0"

memLeakEnv = TauEnv("memLeakEnv")
memLeakEnv.memOnly = True
memLeakEnv.environment["TAU_TRACK_MEMORY_LEAKS"] = "1"
memLeakEnv.environment["TAU_TRACE"] = "0"

# Deterministic I/O + memory correctness environments for programs/io_mem_check/.
ioMemCheckEnv = TauEnv("ioMemCheckEnv")
ioMemCheckEnv.memOnly = True
ioMemCheckEnv.environment["TAU_PROFILE"] = "1"
ioMemCheckEnv.environment["TAU_TRACE"] = "0"
ioMemCheckEnv.environment["TAU_CALLPATH"] = "1"
ioMemCheckEnv.environment["TAU_CALLPATH_DEPTH"] = "8"
ioMemCheckEnv.environment["TAU_CALLSITE"] = "0"
ioMemCheckEnv.environment["TAU_THROTTLE"] = "0"
ioMemCheckEnv.environment["TAU_TRACK_IO_PARAMS"] = "0"
ioMemCheckEnv.environment["TAU_TRACK_MEMORY_LEAKS"] = "1"

ioMemDbgLeakEnv = TauEnv("ioMemDbgLeakEnv")
ioMemDbgLeakEnv.memOnly = True
ioMemDbgLeakEnv.environment = dict(ioMemCheckEnv.environment)
ioMemDbgLeakEnv.environment["TAU_MEMDBG_PROTECT_ABOVE"] = "1"
ioMemDbgLeakEnv.extraArgs = "--leak"

throttleEnv = TauEnv("throttleEnv")
throttleEnv.noExecOnly = True
throttleEnv.environment["TAU_THROTTLE"] = "1"
throttleEnv.environment["TAU_THROTTLE_NUMCALLS"] = "100"
throttleEnv.environment["TAU_THROTTLE_PERCALL"] = "1000"
throttleEnv.environment["TAU_TRACE"] = "0"

mpitPvarEnv = TauEnv("mpitPvarEnv")
mpitPvarEnv.requiresMPI = True
mpitPvarEnv.noExecOnly = True
mpitPvarEnv.environment["TAU_TRACK_MPI_T_PVARS"] = "1"
mpitPvarEnv.environment["TAU_TRACE"] = "0"

papiEnv = TauEnv("papiEnv")
papiEnv.requiresPAPI = True
papiEnv.environment["TAU_METRICS"] = "time:PAPI_L1_DCM"

# Exercises TAU_PAPI_MULTIPLEXING with 7 universal PAPI counters (exceeding native
# hardware register limits on AMD Zen 3/4 and Intel Westmere/Skylake CPUs).
papiMultiplexEnv = TauEnv("papiMultiplexEnv")
papiMultiplexEnv.requiresPAPI = True
papiMultiplexEnv.useMultiplexMetrics = True
papiMultiplexEnv.environment["TAU_PAPI_MULTIPLEXING"] = "1"
papiMultiplexEnv.environment["TAU_TRACE"] = "0"
papiMultiplexEnv.environment["TAU_METRICS"] = (
    "TIME:PAPI_L1_DCM:PAPI_L2_DCM:PAPI_L2_DCR:"
    "PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP"
)

# Deterministic PAPI counter accuracy check environments for programs/papi_check/.
# TAU_METRICS is omitted on papiCheckEnv so resolveFor() supplies the platform's
# native PAPI counter set.
papiCheckEnv = TauEnv("papiCheckEnv")
papiCheckEnv.requiresPAPI = True
papiCheckEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "0",
    "TAU_THROTTLE": "0",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
}

papiFpEnv = TauEnv("papiFpEnv")
papiFpEnv.requiresPAPI = True
papiFpEnv.noExecOnly = True
papiFpEnv.usePapiFpMetric = True
papiFpEnv.environment = dict(papiCheckEnv.environment)

# Multiplexed PAPI accuracy check: runs papi_check_serial with --multiplex so
# each kernel spans enough kernel perf_event mux rotation intervals (~25-100ms).
papiCheckMultiplexEnv = TauEnv("papiCheckMultiplexEnv")
papiCheckMultiplexEnv.requiresPAPI = True
papiCheckMultiplexEnv.useMultiplexMetrics = True
papiCheckMultiplexEnv.extraArgs = "--multiplex"
papiCheckMultiplexEnv.environment = dict(papiMultiplexEnv.environment)
papiCheckMultiplexEnv.environment["TAU_THROTTLE"] = "0"
papiCheckMultiplexEnv.environment["TAU_CALLPATH"] = "0"

# Selective instrumentation check environments for programs/select_check/.
selectCompileEnv = TauEnv("selectCompileEnv")
selectCompileEnv.noExecOnly = True
selectCompileEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "0",
    "TAU_THROTTLE": "0",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
    "TAU_METRICS": "TIME",
}

selectRuntimeEnv = TauEnv("selectRuntimeEnv")
selectRuntimeEnv.noExecOnly = True
selectRuntimeEnv.requiredPluginFile = "libTAU-filter-plugin.so"
selectRuntimeEnv.environment = dict(selectCompileEnv.environment)
selectRuntimeEnv.environment["TAU_SELECT_FILE"] = "select.tau"

# Minimal non-profiling environment for standalone TAU unit-test scripts (e.g.
# examples/selective_instrumentation/run_all.sh).
unitScriptEnv = TauEnv("unitScriptEnv")
unitScriptEnv.noExecOnly = True
unitScriptEnv.environment = {
    "TAU_PROFILE": "0",
    "TAU_TRACE": "0",
    "TAU_METRICS": "TIME",
}

# CUDA Unified Memory tracking environment for programs/gpu_check/cuda/.
gpuUmEnv = TauEnv("gpuUmEnv")
gpuUmEnv.noPcSampling = True
gpuUmEnv.extraArgs = "--um"
gpuUmEnv.environment = dict(defaultEnv.environment)
gpuUmEnv.environment["TAU_TRACE"] = "0"
gpuUmEnv.environment["TAU_TRACK_UNIFIED_MEMORY"] = "1"

otf2Env = TauEnv("otf2Env")
otf2Env.environment["TAU_TRACE_FORMAT"] = "OTF2"

perfettoEnv = TauEnv("perfettoEnv")
perfettoEnv.environment["TAU_TRACE_FORMAT"] = "PERFETTO"

mpitEnv = TauEnv("mpitEnv")
mpitEnv.environment["TAU_TRACK_MPI_T_PVARS"] = "1"
mpitEnv.environment["TAU_MPI_T_CVAR_METRICS"] = "MPIR_CVAR_VBUF_POOL_CONTROL,MPIR_CVAR_USE_BLOCKING,MPIR_CVAR_VBUF_POOL_REDUCED_VALUE[3]"
mpitEnv.environment["TAU_MPI_T_CVAR_VALUES"] = "1,1,21"

# Lightweight profile-only environment for linker/parser/manual-API smoke tests.
# TAU_METRICS is intentionally omitted so resolveFor() enables the platform's
# PAPI metrics (which catches PAPI+MPI/fork regressions like validate/pdtmpigf
# and fork_test).
smokeEnv = TauEnv("smokeEnv")
smokeEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "0",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
    "OMP_NUM_THREADS": "4",
}

# Exercises TAU plugin discovery & lifecycle hooks via libTAU-null-plugin.so
# on both non-pthread serial (SerConf) and -pthread (PThreadConf) builds.
nullPluginEnv = TauEnv("nullPluginEnv")
nullPluginEnv.noExecOnly = True
nullPluginEnv.requiredPluginFile = "libTAU-null-plugin.so"
nullPluginEnv.environment["TAU_TRACE"] = "0"
nullPluginEnv.environment["TAU_PLUGINS"] = "libTAU-null-plugin.so"
nullPluginEnv.environment["TAU_PLUGINS_PATH"] = TAU_SHARED_DIR

# Focused environments for EBS / PAPI / allocator deadlock stress tests.
# TAU_METRICS is intentionally omitted so resolveFor() exercises platform PAPI
# counters alongside EBS/allocator stress.
ebsStressEnv = TauEnv("ebsStressEnv")
ebsStressEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "0",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
    "TAU_EBS_PERIOD": "200",
    "MALLOC_ARENA_MAX": "1",
}

ebsStressMeasureTauEnv = TauEnv("ebsStressMeasureTauEnv")
ebsStressMeasureTauEnv.environment = dict(ebsStressEnv.environment)
ebsStressMeasureTauEnv.environment["TAU_MEASURE_TAU"] = "1"

ebsStressPapiOverflowEnv = TauEnv("ebsStressPapiOverflowEnv")
ebsStressPapiOverflowEnv.requiresPAPI = True
ebsStressPapiOverflowEnv.environment = dict(ebsStressEnv.environment)
ebsStressPapiOverflowEnv.environment["TAU_EBS_SOURCE"] = "PAPI_TOT_CYC"
ebsStressPapiOverflowEnv.environment["TAU_EBS_PERIOD"] = "100000"

# Focused environments for non-EBS stochastic locking & tracer-flush stress tests.
# TAU_METRICS is intentionally omitted to inherit platform PAPI counters.
lockStressEnv = TauEnv("lockStressEnv")
lockStressEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "1",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
    "MALLOC_ARENA_MAX": "1",
}

# Detached/unjoined worker teardown stress environment.
# TAU_METRICS is omitted so resolveFor() enables platform PAPI metrics alongside
# -io -memory and -ebs -io -memory teardown stress.
teardownStressEnv = TauEnv("teardownStressEnv")
teardownStressEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "0",
    "TAU_CALLPATH": "0",
    "TAU_COMM_MATRIX": "0",
    "TAU_TRACK_MESSAGE": "0",
    "TAU_TRACK_IO_PARAMS": "0",
    "TAU_EBS_PERIOD": "500",
}

lockStressTraceOtf2Env = TauEnv("lockStressTraceOtf2Env")
lockStressTraceOtf2Env.noExecOnly = True
lockStressTraceOtf2Env.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "1",
    "TAU_TRACE_FORMAT": "OTF2",
    "TAU_BUFFER_SIZE": "2048",
    "TAU_CALLPATH": "0",
    "MALLOC_ARENA_MAX": "1",
}

lockStressTracePerfettoEnv = TauEnv("lockStressTracePerfettoEnv")
lockStressTracePerfettoEnv.noExecOnly = True
lockStressTracePerfettoEnv.environment = {
    "TAU_PROFILE": "1",
    "TAU_TRACE": "1",
    "TAU_TRACE_FORMAT": "PERFETTO",
    "TAU_BUFFER_SIZE": "2048",
    "TAU_CALLPATH": "0",
    "MALLOC_ARENA_MAX": "1",
}

# Self-normalizing overhead microbenchmark environments (TAU_THROTTLE=0 so hot
# benchmark timers are never throttled mid-measurement).  Each pins TAU_METRICS
# explicitly so per-mode overhead measurements are not skewed by extra counters.
def _make_overhead_env(name, mode, iters, trace_fmt=None, callpath="0",
                       metrics="TIME", requires_papi=False):
    env = TauEnv(name)
    env.requiresPAPI = requires_papi
    env.extraArgs = f"--mode {mode} --iters {iters}"
    env.environment = {
        "TAU_PROFILE": "1",
        "TAU_TRACE": "1" if trace_fmt else "0",
        "TAU_CALLPATH": callpath,
        "TAU_THROTTLE": "0",
        "TAU_COMM_MATRIX": "0",
        "TAU_TRACK_MESSAGE": "0",
        "TAU_TRACK_IO_PARAMS": "0",
        "TAU_METRICS": metrics,
    }
    if trace_fmt:
        env.environment["TAU_TRACE_FORMAT"] = trace_fmt
    return env

overheadFlatEnv = _make_overhead_env("overheadFlatEnv", "flat", 150000)
overheadCallpathEnv = _make_overhead_env(
    "overheadCallpathEnv", "callpath", 150000, callpath="1"
)
overheadPapiEnv = _make_overhead_env(
    "overheadPapiEnv", "papi", 150000,
    metrics="TIME:PAPI_TOT_INS:PAPI_TOT_CYC", requires_papi=True,
)
overheadOtf2Env = _make_overhead_env(
    "overheadOtf2Env", "otf2", 50000, trace_fmt="OTF2"
)
overheadPerfettoEnv = _make_overhead_env(
    "overheadPerfettoEnv", "perfetto", 50000, trace_fmt="PERFETTO"
)

# :time:P_WALL_CLOCK_TIME:P_VIRTUAL_TIME

class TauExec:
    def __init__(self, tauExecArgs, name):
        self.tauExecArgs = tauExecArgs
        self.useTauExec = False
        self.useEBS = False
        self.useMemory = False
        self.name = name
        self.gpu = False
        self.gomp = False
        self.requiresCudaPcSampling = False
        self.requiresRocmPcSampling = False
        self.isGpuPcSampling = False
        self.gpuBackend = ""

    def tauExecCommands(self, libString, sharedBuild=True):
        if self.useTauExec == False:
            return ""
        memarg = ""
        if self.useMemory == True and sharedBuild == True:
            memarg = " -memory "
        if self.gomp == True:
            command = "tau_exec -gomp " + memarg + self.tauExecArgs + " -T " + libString
        else:
            command = "tau_exec " + self.tauExecArgs + " -T " + libString
        return command

# All tau test builds will be shared until further notice
DefaultTauBuild = TauBuilder("DefaultTauBuild")
DefaultTauBuild.tauOptions.append("-optShared")
DefaultTauBuild.isShared = True
CompInstTauBuild = TauBuilder("CompInstTauBuild")
CompInstTauBuild.tauOptions.append("-optCompInst")
CompInstTauBuild.tauOptions.append("-optShared")
CompInstTauBuild.isShared = True

# LLVM plugin-based instrumentation. Automatically skipped unless the active
# TAU stub built TAU_LLVM_PLUGIN and the plugin .so exists on disk.
LLVMTauBuild = TauBuilder("LLVMTauBuild")
LLVMTauBuild.tauOptions.append("-optLLVMPluginInst")
LLVMTauBuild.tauOptions.append("-optShared")
LLVMTauBuild.isShared = True
LLVMTauBuild.requiresLLVMPlugin = True

# SALT-FM (Source-to-source Annotation and Loop Transformation) instrumentation.
# Automatically skipped unless 'saltfm' is available in PATH / spackEnv.
SALTTauBuild = TauBuilder("SALTTauBuild")
SALTTauBuild.tauOptions.append("-optSaltInst")
SALTTauBuild.tauOptions.append("-optShared")
SALTTauBuild.isShared = True
SALTTauBuild.requiresSalt = True

#SharedTauBuild = TauBuilder("SharedTauBuild")
# SharedTauBuild.tauOptions.append("-optShared")
#SharedTauBuild.isShared = True

noExec = TauExec("", "noExec")
base = " -io "
# TEST LACK OF IO
#base = "" # -syscall  " #WARNING, WE MAY NEED THIS BACK
# if config.execMemory == True:
#    base = base + " -memory "
ioMemExec = TauExec(base + " -memory ", "ioMemExec")  # -memory
# ioMemExec=TauExec(" -io ","ioMemExec")
ioMemExec.useTauExec = True
ioMemExec.useMemory = True
base = base + "  -ebs "

#ioMemEbsExec = TauExec(base, "ioMemEbsExec")  # -memory
ioMemEbsExec=TauExec("-ebs -io -memory ","ioMemEbsExec")
ioMemEbsExec.useTauExec = True
ioMemEbsExec.useMemory = True
ioMemEbsExec.useEBS = True


ebsExec = TauExec("  -ebs ", "ebsExec")  # -memory -syscall
# ioMemEbsExec=TauExec("-ebs -io ","ioMemEbsExec")
ebsExec.useTauExec = True
ebsExec.useEBS = True

#cudaExec = TauExec("-cuda", "cudaExec")
#cudaExec.useTauExec = True
#cudaExec.gpu = True
cuptiExec = TauExec(" -cupti", "cuptiExec") #-syscall
cuptiExec.useTauExec = True
cuptiExec.gpu = True
cuptiExec.gpuBackend = "cuda"

cuptiPcExec = TauExec(" -cupti_pc", "cuptiPcExec")
cuptiPcExec.useTauExec = True
cuptiPcExec.gpu = True
cuptiPcExec.requiresCudaPcSampling = True
cuptiPcExec.isGpuPcSampling = True
cuptiPcExec.gpuBackend = "cuda"

rocmActivityExec = TauExec(" -rocm", "rocmActivityExec")
rocmActivityExec.useTauExec = True
rocmActivityExec.gpuBackend = "rocm"

rocmExec = TauExec(" -rocm_pc", "rocmExec") #-syscall
rocmExec.useTauExec = True
rocmExec.requiresRocmPcSampling = True
rocmExec.isGpuPcSampling = True
rocmExec.gpuBackend = "rocm"

oneAPIExec = TauExec(" -l0", "oneAPIExec") #-syscall
oneAPIExec.useTauExec = True
oneAPIExec.gpuBackend = "l0"

class TestApp:
    def __init__(self, buildDir, binName, tauExample=False, name=""):
        self.tauExample=tauExample
        self.buildDir = buildDir
        self.binDir = buildDir
        self.binName = binName
        # Canonical unique identifier for filtering (--tests / --skip-tests) and
        # per-platform config.skip_tests.  Defaults to buildDir; set explicitly
        # when multiple TestApps share a buildDir (e.g. ebs_stress_mpi, mm_serial).
        self.name = name or buildDir
        self.arguments = ""
        self.buildCommand = "make clean; make"

        # , SharedTauBuild] #All builds shared for now
        self.tauBuilders = [DefaultTauBuild, CompInstTauBuild]

        self.tauExec = [noExec, ioMemExec, ebsExec, ioMemEbsExec]  # ,ioMemExec ioMemEbsExec

        self.tauEnv = [defaultEnv, mergedEnv, otf2Env, perfettoEnv]  # compEnv, ,callEnv,papiEnv
        self.testEnv = {}
        self.useMPI = False
        self.useTauComp = False
        # Base directory containing buildDir:
        #   "examples"       -> <TAU_ROOT>/examples/<buildDir> (default)
        #   "tests/programs" -> <TAU_ROOT>/tests/programs/<buildDir>
        #   "programs"       -> <TEST_ROOT>/programs/<buildDir> (tau2-testsuite harness tests)
        self.rootDir = "examples"
        # Dict of config attribute name -> required value. Tests are skipped
        # when any requirement does not match the active Configuration.
        self.configRequirements = {}
        # List of TAU stub Makefile variable names that must be non-empty in
        # the active TAU_MAKEFILE (e.g. ["TAU_F90"], ["TAU_F90", "PDTDIR"]).
        self.stubRequirements = []
        # Per-invocation execution timeout in seconds (default 180s).
        self.timeout = 180
        # Set expectProfile=False for standalone unit-test harnesses (e.g.
        # examples/selective_instrumentation/run_all.sh) that do not emit TAU
        # profile.* files.
        self.expectProfile = True
        # Optional post-run checks: expected stdout substring, EBS sample verification,
        # and deterministic measurement correctness validators.
        self.expectedStdout = ""
        self.requireSamples = False
        self.ioMemVerify = ""
        self.papiVerify = ""
        self.gpuVerify = ""
        self.requireGpuPcSamples = False
        self.gpuMultiRankVerify = ""
        self.mpiMsgVerify = False
        self.selectVerify = False
        self.throttleVerify = False
        self.phaseVerify = False
        self.openmpVerify = False
        self.pythonVerify = ""
        self.dyninstVerify = False
        self.expectedThreadsPerRank = 0
        self.ompColdStartVerify = False
        self.lifecycleMemVerify = False
        self.shlibBfdVerify = False
        self.llvmMinInstVerify = ""
        self.traceExpectedFuncs = []

    def matches(self, selector):
        """Return True if selector matches this test's canonical name or buildDir."""
        return selector == self.name or selector == self.buildDir

class OutputTester:
    def __init__(self, testCommands):
        self.testCommands = testCommands

rocmTest = TestApp("gpu/roctx", "./MT", tauExample=True)
rocmTest.buildCommand = "make"  #"hipcc MatrixTranspose.cpp -o MT -I$(hipconfig --rocmpath)/roctracer/include/ -I$(hipconfig --rocmpath)/include/roctracer -L$(hipconfig --rocmpath)/roctracer/lib/ -L$(hipconfig --rocmpath)/lib/ -lroctx64 -lroctracer64"
#"hipcc MatrixTranspose.cpp -o MT -I/opt/rocm/roctracer/include/ -L/opt/rocm/roctracer/lib/ -lroctx64 -lroctracer64"
rocmTest.tauBuilders.remove(CompInstTauBuild)
rocmTest.tauExec.clear()
rocmTest.tauExec.append(rocmActivityExec)
rocmTest.tauExec.append(rocmExec)
rocmTest.expectedStdout = "PASSED!"

rocmHipVecAdd = TestApp("gpu/hip/vectorAdd", "./vectoradd_hip.exe", tauExample=True)
rocmHipVecAdd.buildCommand = "make clean; make ./vectoradd_hip.exe"
rocmHipVecAdd.useTauComp = False
rocmHipVecAdd.tauBuilders = [DefaultTauBuild]
rocmHipVecAdd.tauExec = [rocmActivityExec, rocmExec]
rocmHipVecAdd.tauEnv = [defaultEnv, otf2Env]
rocmHipVecAdd.expectedStdout = "PASSED!"

oneAPITest = TestApp("gpu/oneapi/complex_mult", "./complex_mult.exe", tauExample=True)
oneAPITest.buildCommand = "make"
oneAPITest.tauBuilders.remove(CompInstTauBuild)
oneAPITest.tauExec.clear()
oneAPITest.tauExec.append(oneAPIExec)
oneAPITest.expectedStdout = "Complex multiplication successfully run on the device"

phaseTestCpp = TestApp("phase/c++", "./simple")
phaseTestCpp.expectedStdout = "Iteration 4"
phaseTestCpp.phaseVerify = True
pthreadTestCpp = TestApp("threads_clean", "./hello", tauExample=True)
# pthreadTestCpp.tauExec.remove(ioMemExec)
# pthreadTestCpp.tauExec.remove(ioMemEbsExec)
pthreadTestCpp.useTauComp = True
pthreadTestCpp.tauEnv = list(pthreadTestCpp.tauEnv) + [nullPluginEnv]
pthreadTestCpp.expectedStdout = "Exiting main ..."
minimalHello = TestApp("instrument_clean", "./simple", tauExample=True)
minimalHello.useTauComp = True
minimalHello.tauBuilders = list(minimalHello.tauBuilders) + [SALTTauBuild, LLVMTauBuild]
minimalHello.tauEnv = list(minimalHello.tauEnv) + [
    papiMultiplexEnv, nullPluginEnv, compEnv, callsiteEnv,
    heapHeadroomEnv, ebsUnwindEnv, memLeakEnv, throttleEnv,
]
minimalHello.expectedStdout = "Using quicksort,"
minimalHello.traceExpectedFuncs = ["main"]

minimalHelloNoPdt = TestApp("instrument_clean", "./simple", tauExample=True, name="instrument_clean_no_pdt")
minimalHelloNoPdt.useTauComp = True
minimalHelloNoPdt.tauBuilders = [CompInstTauBuild]
minimalHelloNoPdt.tauExec = [noExec, ebsExec, ioMemExec]
minimalHelloNoPdt.tauEnv = [defaultEnv]
minimalHelloNoPdt.expectedStdout = "Using quicksort,"

forkTest = TestApp("fork_test", "./fork_test", tauExample=False)
forkTest.rootDir = "programs"
forkTest.useTauComp = False
forkTest.tauBuilders = [DefaultTauBuild]
forkTest.tauExec = [noExec]
forkTest.tauEnv = [smokeEnv]
forkTest.expectedStdout = "FORK_TEST_OK"

mpiModernTest = TestApp("mpi_modern", "./mpi_modern", tauExample=False)
mpiModernTest.rootDir = "programs"
mpiModernTest.useMPI = True
mpiModernTest.useTauComp = True
mpiModernTest.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
mpiModernTest.tauExec = [noExec]
mpiModernTest.tauEnv = [defaultEnv, mergedEnv, otf2Env, perfettoEnv, mpitPvarEnv]
mpiModernTest.expectedStdout = "MPI_MODERN_OK"
mpiModernTest.mpiMsgVerify = True
mpiModernTest.traceExpectedFuncs = ["main", "MPI_Send", "MPI_Recv", "MPI_Allreduce"]

mpiF08Test = TestApp("mpi_f08", "./mpi_f08_test", tauExample=False)
mpiF08Test.rootDir = "programs"
mpiF08Test.useMPI = True
mpiF08Test.useTauComp = True
mpiF08Test.configRequirements = {"use_mpi_f08": True}
mpiF08Test.stubRequirements = ["TAU_F90"]
mpiF08Test.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
mpiF08Test.tauExec = [noExec]
mpiF08Test.tauEnv = [smokeEnv, mergedEnv]
mpiF08Test.expectedStdout = "MPI_F08_OK"

def _make_validate_app(subdir, use_mpi=False, stub_reqs=None, build_cmd=None,
                       expected_stdout=""):
    """Create a lightweight TestApp for a non-redundant examples/validate/* test."""
    app = TestApp("validate/" + subdir, "./simple", tauExample=True)
    app.useMPI = use_mpi
    app.useTauComp = False
    app.tauBuilders = [DefaultTauBuild]
    app.tauExec = [noExec]
    app.tauEnv = [smokeEnv]
    if stub_reqs:
        app.stubRequirements = list(stub_reqs)
    if build_cmd:
        app.buildCommand = build_cmd
    if expected_stdout:
        app.expectedStdout = expected_stdout
    return app

# Non-redundant examples/validate/* tests covering static $(TAU_LIBS) manual APIs,
# Fortran/mixed-language linking, Fortran CompInst & PDT parsers, and select.tau.
validateC = _make_validate_app("c", expected_stdout="Hello, world")
validateCpp = _make_validate_app("cpp", expected_stdout="Hello, world:")
validateFflink = _make_validate_app("fflink", stub_reqs=["TAU_F90"], expected_stdout="Iteration =")
validateFclink = _make_validate_app("fclink", stub_reqs=["TAU_F90"], expected_stdout="407")
validateFcpplink = _make_validate_app("fcpplink", stub_reqs=["TAU_F90"], expected_stdout="407")
validateCompF = _make_validate_app(
    "compf", stub_reqs=["TAU_F90", "TAU_COMPINST_OPTION"], expected_stdout="407",
)
validatePdtC = _make_validate_app("pdtc", stub_reqs=["PDTDIR"], expected_stdout="Hello, world")
validatePdtF = _make_validate_app(
    "pdtf", stub_reqs=["TAU_F90", "PDTDIR"],
    build_cmd="make clean; rm -f *.inst.*; make",
    expected_stdout="407",
)
validatePdtGF = _make_validate_app(
    "pdtgf", stub_reqs=["TAU_F90", "PDTDIR"],
    build_cmd="make clean; rm -f *.inst.*; make",
    expected_stdout="407",
)
validateMpiC = _make_validate_app("mpic", use_mpi=True, expected_stdout="wall clock time for 1")
validateMpiF = _make_validate_app("mpif", use_mpi=True, stub_reqs=["TAU_F90"], expected_stdout="done.")
validatePdtMpiGF = _make_validate_app(
    "pdtmpigf", use_mpi=True, stub_reqs=["TAU_F90", "PDTDIR"], expected_stdout="done.",
)

# ---------------------------------------------------------------------------
# Harness-owned stress tests (tau2-testsuite/programs/)
# ---------------------------------------------------------------------------
ebsStressPthread = TestApp("ebs_stress", "./ebs_stress_pthread", tauExample=False, name="ebs_stress_pthread")
ebsStressPthread.rootDir = "programs"
ebsStressPthread.buildCommand = "make clean; make pthread"
ebsStressPthread.useTauComp = True
ebsStressPthread.tauBuilders = [DefaultTauBuild]
ebsStressPthread.tauExec = [ebsExec, ioMemEbsExec]
ebsStressPthread.tauEnv = [ebsStressEnv, ebsStressMeasureTauEnv, ebsStressPapiOverflowEnv]
ebsStressPthread.timeout = 120
ebsStressPthread.expectedStdout = "STRESS_TEST_OK"
ebsStressPthread.requireSamples = True

ebsStressMpi = TestApp("ebs_stress", "./ebs_stress_mpi", tauExample=False, name="ebs_stress_mpi")
ebsStressMpi.rootDir = "programs"
ebsStressMpi.buildCommand = "make clean; make mpi"
ebsStressMpi.useMPI = True
ebsStressMpi.useTauComp = True
ebsStressMpi.tauBuilders = [DefaultTauBuild]
ebsStressMpi.tauExec = [ebsExec, ioMemEbsExec]
ebsStressMpi.tauEnv = [ebsStressEnv, ebsStressMeasureTauEnv]
ebsStressMpi.timeout = 120
ebsStressMpi.expectedStdout = "STRESS_TEST_OK"
ebsStressMpi.requireSamples = True

ebsStressOmp = TestApp("ebs_stress", "./ebs_stress_omp", tauExample=False, name="ebs_stress_omp")
ebsStressOmp.rootDir = "programs"
ebsStressOmp.buildCommand = "make clean; make omp"
ebsStressOmp.useTauComp = True
ebsStressOmp.tauBuilders = [DefaultTauBuild]
ebsStressOmp.tauExec = [ebsExec]
ebsStressOmp.tauEnv = [ebsStressEnv]
ebsStressOmp.timeout = 120
ebsStressOmp.expectedStdout = "STRESS_TEST_OK"
ebsStressOmp.requireSamples = True

lockStressPthread = TestApp("lock_stress", "./lock_stress_pthread", tauExample=False, name="lock_stress_pthread")
lockStressPthread.rootDir = "programs"
lockStressPthread.buildCommand = "make clean; make pthread"
lockStressPthread.useTauComp = True
lockStressPthread.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
lockStressPthread.tauExec = [noExec, ioMemExec]
lockStressPthread.tauEnv = [lockStressEnv, lockStressTraceOtf2Env, lockStressTracePerfettoEnv]
lockStressPthread.timeout = 60
lockStressPthread.expectedStdout = "LOCK_STRESS_OK"

lockStressOmp = TestApp("lock_stress", "./lock_stress_omp", tauExample=False, name="lock_stress_omp")
lockStressOmp.rootDir = "programs"
lockStressOmp.buildCommand = "make clean; make omp"
lockStressOmp.useTauComp = True
lockStressOmp.tauBuilders = [DefaultTauBuild]
lockStressOmp.tauExec = [noExec]
lockStressOmp.tauEnv = [lockStressEnv]
lockStressOmp.timeout = 60
lockStressOmp.expectedStdout = "LOCK_STRESS_OK"

# Deterministic lifecycle & concurrency regression tests (runtime-lifecycle-fixes)
teardownStress = TestApp("teardown_stress", "./teardown_stress", tauExample=False, name="teardown_stress")
teardownStress.rootDir = "programs"
teardownStress.buildCommand = "make clean; make"
teardownStress.useTauComp = True
teardownStress.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
teardownStress.tauExec = [ioMemExec, ioMemEbsExec]
teardownStress.tauEnv = [teardownStressEnv]
teardownStress.timeout = 90
teardownStress.expectedStdout = "TEARDOWN_STRESS_OK"
teardownStress.requireSamples = True

mpiPthreadCheck = TestApp("mpi_pthread_check", "./mpi_pthread_check", tauExample=False, name="mpi_pthread_check")
mpiPthreadCheck.rootDir = "programs"
mpiPthreadCheck.buildCommand = "make clean; make"
mpiPthreadCheck.useMPI = True
mpiPthreadCheck.useTauComp = True
mpiPthreadCheck.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
mpiPthreadCheck.tauExec = [noExec, ioMemExec]
mpiPthreadCheck.tauEnv = [smokeEnv, mergedEnv]
mpiPthreadCheck.timeout = 90
mpiPthreadCheck.expectedStdout = "MPI_PTHREAD_CHECK_OK"
mpiPthreadCheck.expectedThreadsPerRank = 3

ompColdStart = TestApp("omp_cold_start", "./omp_cold_start", tauExample=False, name="omp_cold_start")
ompColdStart.rootDir = "programs"
ompColdStart.buildCommand = "make clean; make"
ompColdStart.useTauComp = True
ompColdStart.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
ompColdStart.tauExec = [noExec]
ompColdStart.tauEnv = [smokeEnv]
ompColdStart.timeout = 90
ompColdStart.expectedStdout = "OMP_COLD_START_OK"
ompColdStart.ompColdStartVerify = True

# Broad C++/glibc memory-wrapper (atexit/on_exit/thread_local) & exit() flush check
lifecycleMemCheck = TestApp("lifecycle_mem_check", "./lifecycle_mem_check", tauExample=False, name="lifecycle_mem_check")
lifecycleMemCheck.rootDir = "programs"
lifecycleMemCheck.buildCommand = "make clean; make"
lifecycleMemCheck.useTauComp = True
lifecycleMemCheck.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
lifecycleMemCheck.tauExec = [ioMemExec]
lifecycleMemCheck.tauEnv = [ioMemCheckEnv]
lifecycleMemCheck.timeout = 90
lifecycleMemCheck.expectedStdout = "LIFECYCLE_MEM_CHECK_OK"
lifecycleMemCheck.lifecycleMemVerify = True

# Shared-library (DT_NEEDED + dlopen) CompInst / TauBfd ELF VMA symbol resolution check
shlibBfdCheck = TestApp("shlib_bfd_check", "./shlib_bfd_check", tauExample=False, name="shlib_bfd_check")
shlibBfdCheck.rootDir = "programs"
shlibBfdCheck.buildCommand = "make clean; make"
shlibBfdCheck.useTauComp = True
shlibBfdCheck.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
shlibBfdCheck.tauExec = [noExec]
shlibBfdCheck.tauEnv = [smokeEnv]
shlibBfdCheck.timeout = 90
shlibBfdCheck.expectedStdout = "SHLIB_BFD_CHECK_OK"
shlibBfdCheck.shlibBfdVerify = True

overheadBenchPthread = TestApp("overhead_bench", "./overhead_bench_pthread", tauExample=False)
overheadBenchPthread.rootDir = "programs"
overheadBenchPthread.buildCommand = "make clean; make pthread"
overheadBenchPthread.useTauComp = False
overheadBenchPthread.tauBuilders = [DefaultTauBuild]
overheadBenchPthread.tauExec = [noExec]
overheadBenchPthread.tauEnv = [
    overheadFlatEnv, overheadCallpathEnv, overheadPapiEnv,
    overheadOtf2Env, overheadPerfettoEnv,
]
overheadBenchPthread.timeout = 90
overheadBenchPthread.expectedStdout = "TAU_OVERHEAD_SAMPLE="

ioMemCheckSerial = TestApp("io_mem_check", "./io_mem_check_serial", tauExample=False, name="io_mem_check_serial")
ioMemCheckSerial.rootDir = "programs"
ioMemCheckSerial.buildCommand = "make clean; make serial"
ioMemCheckSerial.useTauComp = True
ioMemCheckSerial.tauBuilders = [DefaultTauBuild]
ioMemCheckSerial.tauExec = [ioMemExec]
ioMemCheckSerial.tauEnv = [ioMemCheckEnv, ioMemDbgLeakEnv]
ioMemCheckSerial.timeout = 60
ioMemCheckSerial.expectedStdout = "IO_MEM_CHECK_OK"
ioMemCheckSerial.ioMemVerify = "serial"

ioMemCheckPthread = TestApp("io_mem_check", "./io_mem_check_pthread", tauExample=False, name="io_mem_check_pthread")
ioMemCheckPthread.rootDir = "programs"
ioMemCheckPthread.buildCommand = "make clean; make pthread"
ioMemCheckPthread.useTauComp = True
ioMemCheckPthread.tauBuilders = [DefaultTauBuild]
ioMemCheckPthread.tauExec = [ioMemExec]
ioMemCheckPthread.tauEnv = [ioMemCheckEnv]
ioMemCheckPthread.timeout = 60
ioMemCheckPthread.expectedStdout = "IO_MEM_CHECK_OK"
ioMemCheckPthread.ioMemVerify = "pthread"

ioMemCheckCpp = TestApp("io_mem_check", "./io_mem_check_cpp", tauExample=False, name="io_mem_check_cpp")
ioMemCheckCpp.rootDir = "programs"
ioMemCheckCpp.buildCommand = "make clean; make cpp"
ioMemCheckCpp.useTauComp = True
ioMemCheckCpp.tauBuilders = [DefaultTauBuild]
ioMemCheckCpp.tauExec = [ioMemExec]
ioMemCheckCpp.tauEnv = [ioMemCheckEnv]
ioMemCheckCpp.timeout = 60
ioMemCheckCpp.expectedStdout = "IO_MEM_CHECK_CPP_OK"
ioMemCheckCpp.ioMemVerify = "cpp"

# Deterministic PAPI hardware counter accuracy tests (programs/papi_check/)
papiCheckSerial = TestApp("papi_check", "./papi_check_serial", tauExample=False, name="papi_check_serial")
papiCheckSerial.rootDir = "programs"
papiCheckSerial.buildCommand = "make clean; make serial"
papiCheckSerial.useTauComp = True
papiCheckSerial.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
papiCheckSerial.tauExec = [noExec]
papiCheckSerial.tauEnv = [papiCheckEnv, papiCheckMultiplexEnv, papiFpEnv]
papiCheckSerial.timeout = 60
papiCheckSerial.expectedStdout = "PAPI_CHECK_OK"
papiCheckSerial.papiVerify = "serial"

papiCheckPthread = TestApp("papi_check", "./papi_check_pthread", tauExample=False, name="papi_check_pthread")
papiCheckPthread.rootDir = "programs"
papiCheckPthread.buildCommand = "make clean; make pthread"
papiCheckPthread.useTauComp = True
papiCheckPthread.tauBuilders = [DefaultTauBuild]
papiCheckPthread.tauExec = [noExec]
papiCheckPthread.tauEnv = [papiCheckEnv]
papiCheckPthread.timeout = 60
papiCheckPthread.expectedStdout = "PAPI_CHECK_OK"
papiCheckPthread.papiVerify = "pthread"

# Deterministic selective instrumentation & runtime throttling tests
selectCheck = TestApp("select_check", "./select_check", tauExample=False, name="select_check")
selectCheck.rootDir = "programs"
selectCheck.buildCommand = "make clean; make"
selectCheck.useTauComp = True
selectCheck.tauBuilders = [DefaultTauBuild, CompInstTauBuild, SALTTauBuild, LLVMTauBuild]
selectCheck.tauExec = [noExec]
selectCheck.tauEnv = [selectCompileEnv, selectRuntimeEnv]
selectCheck.timeout = 60
selectCheck.expectedStdout = "SELECT_CHECK_OK"
selectCheck.selectVerify = True

# Explicit TAU_COMPILER_MIN_INSTRUCTION_COUNT override checks (LLVM plugin only)
llvmMinInstLow = TestApp(
    "llvm_min_inst_check", "./llvm_min_inst_low", tauExample=False, name="llvm_min_inst_low"
)
llvmMinInstLow.rootDir = "programs"
llvmMinInstLow.buildCommand = "make clean; make low"
llvmMinInstLow.useTauComp = True
llvmMinInstLow.tauBuilders = [LLVMTauBuild]
llvmMinInstLow.tauExec = [noExec]
llvmMinInstLow.tauEnv = [smokeEnv]
llvmMinInstLow.timeout = 60
llvmMinInstLow.expectedStdout = "LLVM_MIN_INST_CHECK_OK"
llvmMinInstLow.llvmMinInstVerify = "low"

llvmMinInstHigh = TestApp(
    "llvm_min_inst_check", "./llvm_min_inst_high", tauExample=False, name="llvm_min_inst_high"
)
llvmMinInstHigh.rootDir = "programs"
llvmMinInstHigh.buildCommand = "make clean; make high"
llvmMinInstHigh.useTauComp = True
llvmMinInstHigh.tauBuilders = [LLVMTauBuild]
llvmMinInstHigh.tauExec = [noExec]
llvmMinInstHigh.tauEnv = [smokeEnv]
llvmMinInstHigh.timeout = 60
llvmMinInstHigh.expectedStdout = "LLVM_MIN_INST_CHECK_OK"
llvmMinInstHigh.llvmMinInstVerify = "high"

# TAU's built-in selective-instrumentation parser unit suite across all consumers
# (pdt, dyninst, runtime-plugin, llvm, shell, salt).
selectParserSuite = TestApp(
    "selective_instrumentation", "bash", tauExample=True, name="selective_instrumentation"
)
selectParserSuite.arguments = "./run_all.sh"
selectParserSuite.buildCommand = "true"
selectParserSuite.useTauComp = False
selectParserSuite.tauBuilders = [DefaultTauBuild]
selectParserSuite.tauExec = [noExec]
selectParserSuite.tauEnv = [unitScriptEnv]
selectParserSuite.testEnv = {"PDTDIR": TAU_DYNAMIC_TOK_PREFIX + "PDTDIR" + TAU_DYNAMIC_TOK_SUFFIX}
selectParserSuite.stubRequirements = ["PDTDIR"]
selectParserSuite.expectProfile = False
selectParserSuite.timeout = 120
selectParserSuite.expectedStdout = "failed=0"

throttleCheck = TestApp("throttle_check", "./throttle_check", tauExample=False, name="throttle_check")
throttleCheck.rootDir = "programs"
throttleCheck.buildCommand = "make clean; make"
throttleCheck.useTauComp = True
throttleCheck.tauBuilders = [DefaultTauBuild, CompInstTauBuild]
throttleCheck.tauExec = [noExec]
throttleCheck.tauEnv = [throttleEnv]
throttleCheck.timeout = 60
throttleCheck.expectedStdout = "THROTTLE_CHECK_OK"
throttleCheck.throttleVerify = True

# Deterministic Dyninst binary rewriting (tau_run / TauHooks.cpp) test
dyninstCheck = TestApp("dyninst_check", "./run_dyninst.sh", tauExample=False, name="dyninst_check")
dyninstCheck.rootDir = "programs"
dyninstCheck.buildCommand = "make clean; make"
dyninstCheck.useTauComp = False
dyninstCheck.tauBuilders = [DefaultTauBuild]
dyninstCheck.tauExec = [noExec]
dyninstCheck.tauEnv = [smokeEnv]
dyninstCheck.configRequirements = {"use_dyninst": True}
dyninstCheck.timeout = 120
dyninstCheck.expectedStdout = "DYNINST_CHECK_OK"
dyninstCheck.dyninstVerify = True

# Deterministic GPU activity, memcpy, annotation, and PC sampling accuracy tests
gpuCheckCuda = TestApp("gpu_check/cuda", "./gpu_check_cuda", tauExample=False, name="gpu_check_cuda")
gpuCheckCuda.rootDir = "programs"
gpuCheckCuda.buildCommand = "make clean; make"
gpuCheckCuda.useTauComp = False
gpuCheckCuda.tauBuilders = [DefaultTauBuild]
gpuCheckCuda.tauExec = [cuptiExec, cuptiPcExec]
gpuCheckCuda.tauEnv = [defaultEnv, gpuUmEnv, otf2Env, perfettoEnv]
gpuCheckCuda.timeout = 120
gpuCheckCuda.expectedStdout = "GPU_CHECK_OK"
gpuCheckCuda.gpuVerify = "cuda"
gpuCheckCuda.requireGpuPcSamples = True

gpuCheckHip = TestApp("gpu_check/hip", "./gpu_check_hip", tauExample=False, name="gpu_check_hip")
gpuCheckHip.rootDir = "programs"
gpuCheckHip.buildCommand = "make clean; make"
gpuCheckHip.useTauComp = False
gpuCheckHip.tauBuilders = [DefaultTauBuild]
gpuCheckHip.tauExec = [rocmActivityExec, rocmExec]
gpuCheckHip.tauEnv = [defaultEnv, otf2Env, perfettoEnv]
gpuCheckHip.timeout = 120
gpuCheckHip.expectedStdout = "GPU_CHECK_OK"
gpuCheckHip.gpuVerify = "rocm"
gpuCheckHip.requireGpuPcSamples = True

gpuCheckL0 = TestApp("gpu_check/l0", "./gpu_check_l0", tauExample=False, name="gpu_check_l0")
gpuCheckL0.rootDir = "programs"
gpuCheckL0.buildCommand = "make clean; make"
gpuCheckL0.useTauComp = False
gpuCheckL0.tauBuilders = [DefaultTauBuild]
gpuCheckL0.tauExec = [oneAPIExec]
gpuCheckL0.tauEnv = [defaultEnv, otf2Env, perfettoEnv]
gpuCheckL0.timeout = 120
gpuCheckL0.expectedStdout = "GPU_CHECK_OK"
gpuCheckL0.gpuVerify = "l0"

matmultF90 = TestApp("mm", "./matmult", name="mm_mpi")
matmultF90.useMPI = True
matmultF90.useTauComp = True
matmultF90.tauBuilders = list(matmultF90.tauBuilders) + [SALTTauBuild, LLVMTauBuild]
matmultF90.expectedStdout = "Done."

mmC = TestApp("mm", "./matmult", name="mm_c")
mmC.useMPI = True
mmC.useTauComp = True
mmC.expectedStdout = "Done."

matmultF90ProfileOnlyMPI = TestApp("mm", "./matmult", name="mm_mpi_profile_only")
matmultF90ProfileOnlyMPI.useMPI = True
matmultF90ProfileOnlyMPI.useTauComp = False
# matmultF90ProfileOnlyMPI.tauBuilders.remove(SharedTauBuild)
matmultF90ProfileOnlyMPI.tauExec.remove(ebsExec)
matmultF90ProfileOnlyMPI.tauEnv.remove(mergedEnv)
matmultF90ProfileOnlyMPI.tauBuilders.remove(CompInstTauBuild)
matmultF90ProfileOnlyMPI.tauExec.remove(ioMemExec)
matmultF90ProfileOnlyMPI.expectedStdout = "Done."

# Add the MPIT environment here
matmultF90ProfileOnlyMPIWithMPIT = TestApp("mm", "./matmult", name="mm_mpi_mpit")
matmultF90ProfileOnlyMPIWithMPIT.useMPI = True
matmultF90ProfileOnlyMPIWithMPIT.useTauComp = False
# matmultF90ProfileOnlyMPIWithMPIT.tauBuilders.remove(SharedTauBuild)
matmultF90ProfileOnlyMPIWithMPIT.tauExec.remove(ebsExec)
matmultF90ProfileOnlyMPIWithMPIT.tauEnv.remove(mergedEnv)
matmultF90ProfileOnlyMPIWithMPIT.tauBuilders.remove(CompInstTauBuild)
matmultF90ProfileOnlyMPIWithMPIT.tauExec.remove(ioMemExec)
matmultF90ProfileOnlyMPIWithMPIT.tauEnv.append(mpitEnv)
matmultF90ProfileOnlyMPIWithMPIT.expectedStdout = "Done."

matmultF90Serial = TestApp("mm", "./matmult", name="mm_serial")
matmultF90Serial.useMPI = False
matmultF90Serial.useTauComp = True
matmultF90Serial.expectedStdout = "Done."

gompWrapper = TestApp("gomp_wrapper", "./matmult")
gompWrapper.useMPI = False
gompWrapper.useTauComp = True
gompWrapper.expectedStdout = "Done."

# Python instrumentation tests.  No compilation step is needed; the TAU
# Python module is loaded at runtime via tau_python or the pytau import.
pythonAutoTest = TestApp("python", "python3", tauExample=True, name="python_auto")
pythonAutoTest.arguments = "auto.py"
pythonAutoTest.buildCommand = "true"  # no compilation
pythonAutoTest.useTauComp = False
pythonAutoTest.tauBuilders = [DefaultTauBuild]
pythonAutoTest.tauExec = [noExec]
pythonAutoTest.testEnv = {"PYTHONPATH": TAU_PYTHON_BINDINGS_DIR}
pythonAutoTest.configRequirements = {"use_libpython": True}
pythonAutoTest.expectedStdout = "Inside f2: sleeping for 2 secs..."
pythonAutoTest.pythonVerify = "python_auto"

pythonManualTest = TestApp("python", "python3", tauExample=True, name="python_manual")
pythonManualTest.arguments = "manual.py"
pythonManualTest.buildCommand = "true"  # no compilation
pythonManualTest.useTauComp = False
pythonManualTest.tauBuilders = [DefaultTauBuild]
pythonManualTest.tauExec = [noExec]
pythonManualTest.testEnv = {"PYTHONPATH": TAU_PYTHON_BINDINGS_DIR}
pythonManualTest.configRequirements = {"use_libpython": True}
pythonManualTest.expectedStdout = "Sleeping for 2 secs ..."
pythonManualTest.pythonVerify = "python_manual"

pythonTauPythonTest = TestApp("python", "tau_python", tauExample=True, name="python_tau_python")
pythonTauPythonTest.arguments = "-T serial,python firstprime.py"
pythonTauPythonTest.buildCommand = "true"  # no compilation
pythonTauPythonTest.useTauComp = False
pythonTauPythonTest.tauBuilders = [DefaultTauBuild]
pythonTauPythonTest.tauExec = [noExec]
pythonTauPythonTest.expectedStdout = "The first prime number after"
pythonTauPythonTest.pythonVerify = "python_tau_python"

ompCxx = TestApp("openmp/multitask_openmp", "./multitask_openmp", tauExample=True)
ompCxx.useMPI = False
ompCxx.useTauComp = True
ompCxx.expectedStdout = "Normal end of execution."
ompCxx.openmpVerify = True

NPBBT = TestApp("NPB3.4-MPI", "./bin/bt.W.x", tauExample=True)
NPBBT.useMPI = True
NPBBT.useTauComp = True
NPBBT.buildCommand = "make clean; make bt NPROCS=4 CLASS=W"
NPBBT.tauEnv = list(NPBBT.tauEnv) + [papiMultiplexEnv]
NPBBT.expectedStdout = "Verification Successful"
# TESTING NPB ALONE
# NPBBT.tauBuilders.remove(DefaultTauBuild)
# NPBBT.tauExec.remove(noExec)
# NPBBT.tauExec.remove(ioMemExec)
# NPBBT.tauEnv.remove(defaultEnv)
# NPBBT.tauEnv.remove(mergedEnv)
# NPBBT.tauEnv.remove(callEnv)
# NPBBT.tauEnv.remove(compEnv)

cudaStream = TestApp("gpu/cuda/cuda_streaming", "./matmult", tauExample=True)
cudaStream.tauExec.remove(noExec)
cudaStream.tauExec.remove(ioMemExec)
cudaStream.tauExec.remove(ebsExec)
# cudaStream.tauExec.append(cudaExec)
cudaStream.tauExec.append(cuptiExec)
cudaStream.tauExec.append(cuptiPcExec)
# Only shared seems to work so remove these two
#cudaStream.tauBuilders.remove(DefaultTauBuild)
cudaStream.tauBuilders.remove(CompInstTauBuild)
cudaStream.expectedStdout = "blocks:"
cudaStream.requireGpuPcSamples = True

cudaMpiTest = TestApp("gpu/cuda/mpi_cuda", "./add", tauExample=True)
cudaMpiTest.useMPI = True
cudaMpiTest.useTauComp = False
cudaMpiTest.tauBuilders = [DefaultTauBuild]
cudaMpiTest.tauExec = [cuptiExec]
cudaMpiTest.tauEnv = [defaultEnv, mergedEnv, otf2Env]
cudaMpiTest.expectedStdout = "Test PASSED"
cudaMpiTest.gpuMultiRankVerify = "cuda"

cudaOMP = TestApp("gpu/cuda/hybrid_omp_cuda", "./matmult", tauExample=True)
cudaOMP.tauExec.remove(noExec)
cudaOMP.tauExec.remove(ioMemExec)
cudaOMP.tauExec.remove(ebsExec)
# cudaOMP.tauExec.append(cudaExec)
cudaOMP.tauExec.append(cuptiExec)
# Only shared seems to work so remove these two
cudaOMP.tauBuilders.remove(DefaultTauBuild)
#cudaOMP.tauBuilders.remove(CompInstTauBuild)
cudaOMP.useTauComp = True

class TAUConfiguration:
    def __init__(self, arguments, execArgs, tests):
        self.arguments = arguments
        self.execArgs = execArgs
        self.tests = tests
        self.stub = ""


# ["NPB-MZ/BT","NPB-MZ/IS"])
OpariMPIConf = TAUConfiguration([mpi, opari], "OPARI", [matmultF90])
OpenMPMPIConf = TAUConfiguration([mpi, openmp], "OPENMP,OMPT", [
                                 matmultF90])  # ["NPB-MZ/BT","NPB-MZ/IS"])
# ["NPB-OMP/BT","NPB-OMP/IS"])
OpariConf = TAUConfiguration([opari], "SERIAL,OPARI", [
                             matmultF90Serial, ompCxx, ompColdStart])
OpenMPConf = TAUConfiguration([openmp], "SERIAL,OPENMP,OMPT", [
                              ompCxx, matmultF90Serial, gompWrapper,
                              ompColdStart,
                              ebsStressOmp, lockStressOmp])  # ["NPB-OMP/BT","NPB-OMP/IS"])
MPIPthreadConf = TAUConfiguration([mpi, pthread], "PTHREAD", [matmultF90])

CudaConf = TAUConfiguration(
    [cuda, opari], "SERIAL,CUPTI,PDT,OPENMP,OPARI", [gpuCheckCuda, cudaStream, cudaOMP])
CudaMPIConf = TAUConfiguration(
    [mpi, cuda], "MPI,CUPTI,PDT", [cudaMpiTest])

RocmConf = TAUConfiguration([rocm], "SERIAL,ROCM", [gpuCheckHip, rocmTest, rocmHipVecAdd])

oneAPIConf = TAUConfiguration(["level_zero"],"SERIAL,LEVEL_ZERO",[gpuCheckL0, oneAPITest])

# ,PAPI "NPB-MPI/BT","NPB-MPI/IS"
MPIConf = TAUConfiguration([mpi], "MPI,PDT", [
    matmultF90, NPBBT, validateMpiC, validateMpiF, validatePdtMpiGF,
    mpiModernTest, mpiF08Test, mpiPthreadCheck, ebsStressMpi,
])
#MVAPICHConf = TAUConfiguration([mpi], "MVAPICH2,MPI,PDT", [matmultF90ProfileOnlyMPI])

MVAPICHWithMPITConf = TAUConfiguration([mpi], "MVAPICH2,MPIT,MPI,PDT", [
                                       matmultF90ProfileOnlyMPIWithMPIT, matmultF90ProfileOnlyMPI])

MPCConf = TAUConfiguration([mpi], "MPI,PDT", [mmC])

# TESTING NPB ALONE
# MPIConf=TAUConfiguration([mpi],"MPI,PDT",[NPBBT])
# vtf,TRACE ,PAPI "NPB-SER/BT","NPB-SER/IS"
MinimalSerConf = TAUConfiguration([], "SERIAL,PDT", [minimalHello])
NoPdtConf = TAUConfiguration([no_pdt], "SERIAL", [minimalHelloNoPdt])
SerConf = TAUConfiguration([], "SERIAL,PDT", [
    minimalHello,
    forkTest,
    papiCheckSerial,
    selectCheck,
    llvmMinInstLow,
    llvmMinInstHigh,
    selectParserSuite,
    throttleCheck,
    ioMemCheckSerial,
    ioMemCheckCpp,
    shlibBfdCheck,
    validateC, validateCpp,
    validateFflink, validateFclink, validateFcpplink,
    validateCompF, validatePdtC, validatePdtF, validatePdtGF,
])
PhaseConf = TAUConfiguration([phase], "SERIAL,PHASE", [phaseTestCpp])
PThreadConf = TAUConfiguration([pthread], "SERIAL,PTHREAD", [
                               pthreadTestCpp, matmultF90Serial,
                               papiCheckPthread,
                               ebsStressPthread, lockStressPthread,
                               teardownStress,
                               lifecycleMemCheck,
                               ioMemCheckPthread,
                               overheadBenchPthread])

PythonConf = TAUConfiguration([python], "SERIAL,PYTHON",
                              [pythonAutoTest, pythonManualTest, pythonTauPythonTest])

DyninstConf = TAUConfiguration([dyninst], "SERIAL,DYNINST", [dyninstCheck])

#ScorepConf = TAUConfiguration([scorep], "SCOREP,SERIAL", [minimalHello])



def build_app_list(useOpenMPOMPT=True, cuda="", rocm="", level_zero="",
                   minimal=False, python="", mpi_opt="", test_no_pdt=False,
                   use_dyninst=False, dyninst_opt=""):
    apps = [SerConf, PhaseConf, PThreadConf, OpariConf, MPIConf, OpariMPIConf]
    if test_no_pdt:
        apps.append(NoPdtConf)
    if useOpenMPOMPT:
        apps += [OpenMPConf, OpenMPMPIConf]
    if cuda:
        apps.append(CudaConf)
        if mpi_opt:
            apps.append(CudaMPIConf)
    if rocm:
        apps.append(RocmConf)
    if level_zero:
        apps.append(oneAPIConf)
    if python:
        apps.append(PythonConf)
    if use_dyninst and dyninst_opt:
        apps.append(DyninstConf)
    if minimal:
        apps = [MinimalSerConf]
    return apps



#system("which amdclang")

##################
# buildApps=[([mpi],["NPB-MPI/BT","NPB-MPI/IS"]),([mpi,opari],["NPB-MZ/BT","NPB-MZ/IS"]),([],["NPB-SER/BT","NPB-SER/IS"]),([opari],["NPB-OMP/BT","NPB-OMP/IS"]),([cuda],["CUDA"])([phase],["PHASE"])]
# buildApps=[MPIConf,OpenMPIConf,OMPConf,SerConf,CudaConf,PhaseConf]
# NORMAL
#buildApps = [SerConf, PhaseConf, PThreadConf, OpariConf, MPIConf, OpariMPIConf] #Redundant: MPIPthreadConf,  ScorepConf,
#buildApps = [PThreadConf]
#if config.useOpenMPOMPT is True:
#    buildApps.append(OpenMPConf)
#    buildApps.append(OpenMPMPIConf)
#if config.cuda:
#    buildApps.append(CudaConf)
	
#if config.rocm:
#    buildApps.append(RocmConf)
#if config.level_zero:
#    buildApps.append(oneAPIConf)

# MAKING MODIFICATIONS TO SUIT MY USE CASE
#if(config == configs.cerberusMVAPICH):
#    buildApps = [MVAPICHWithMPITConf]  # MVAPICHConf,
#if(config == configs.cerberusMPC):
#    buildApps = [MPCConf]
# PTHREADS:
# buildApps=[MPIPthreadConf,PThreadConf]
# TESTING MPI
# buildApps=[MPIConf]
# buildApps=[CudaConf]
#if config.minimal:
#    buildApps = [SerConf]
