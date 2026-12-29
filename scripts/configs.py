import os

configurations = {}

# Subdirectory prefix used for every per-platform test tree.
# Both runtests.py (controller) and tau_regression.py (remote worker) derive
# the test root from this single constant via test_root().
TESTDIR_PREFIX = "tau2-testsuite"


def test_root(run_prefix: str, config_name: str, run_tag: str = "") -> str:
    """Return the canonical test-tree root for a given config on a given host.

    The path follows the pattern::

        <run_prefix>/TAU_REGRESSION/<TESTDIR_PREFIX>-<config_name>[-<run_tag>]
    """
    suffix = f"-{run_tag}" if run_tag else ""
    return f"{run_prefix}/TAU_REGRESSION/{TESTDIR_PREFIX}-{config_name}{suffix}"

class Configuration:
    def __init__(self, name, arch):
        self.name = name
        self.description = ""
        self.arch = arch
        self.baseConfig = ""
        self.path = ""
# I think -j is causing the intermittant compile problems
        self.makeExtra = " -j"
#        self.makeExtra = ""
        self.f90 = ""
        self.mpiStartup = ""
        self.mpiShutdown = ""
        self.papi = ""
        self.mpi = ""
        self.mpiBefore = ""
        self.mpiAfter = ""
        self.epilog = ""
        self.ld_library_path = ""
        self.opari = "-openmp -opari"  # -oparicomp=gnu"
        self.makeline = "make clean ; make"
        self.scorep = ""
        self.cuda = ""
        self.cupti = ""
        self.metrics = "PAPI_L1_DCM:PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP"
        self.multiplex_metrics = ""
        self.cudametrics = ""
        self.cudatestdir = ""
        self.rocm = ""
        self.oneapi=""
        self.hdf5 = "/usr/local/packages/hdf5-1.8.6/"
        self.tauMake = "make"
        self.mpiCommand = "mpirun"
        self.seqBefore = ""
        self.seqAfter = ""
        self.envVarsExport = set([])
        self.passEnv = False
        self.batchUpload = False
        self.useTauExec = True
        self.useEBS = True
        self.noShared = False
        self.useOpari = True
        self.regressionTime = ""
        self.regressionDate = ""
        self.downloadBFD = True
        self.execMemory = True
        self.gomp = False
        self.perfetto = True
        self.libunwind = ""
        self.basedir = ""
        self.runroot = "/tmp/regression"
        self.gitHash = ""
        self.pdt = "-pdt=${TAU_ROOT}/../pdtoolkit"
        self.pdt_config = ""
        self.build_pdt = True
        self.useOpenMPOMPT = True  # Turn this off for PGI!
        self.cleanBFD=False #Turn this on for PGI/NVHPC. We need to configure tau without pgi to get a successful binutils build
        self.minimal=False
        self.otf2="-otf=download"
        self.useropt=" -syscall  -useropt=-g\\ -O2\\ -DDEBUG_ASSERT\\ -DTAU_EXECINFO"
        self.opencl=""
        self.level_zero=""
        self.spack = []
        self.envVars = {'TAU_TRACK_SIGNALS': '1', 'TAU_ECHO_BACKTRACE': '1'}
        self.url = ""
        self.fallback_urls = []  # Optional ordered failover SSH hosts (probed before rsync/launch)
        self.remoteHome = ""  # set in scripts/local_settings.py
        self.python = "-python3 -pthread"
        self.use_libpython = False
        self.cuda_pc_sampling = False
        self.rocm_pc_sampling = False
        self.test_no_pdt = False
        self.use_mpi_f08 = True
        self.use_dyninst = False
        self.dyninst = ""
        self.dyninst_lib_path = ""
        self.dyninst_rt_lib = ""
        # Optional per-platform test skip map: {<test_name_or_buildDir>: "<reason>"}.
        # Matches either TestApp.name (e.g. "io_mem_check_serial", "ebs_stress_mpi")
        # or TestApp.buildDir (e.g. "gpu/cuda/cuda_streaming", "ebs_stress").
        # Explicitly naming a test via --tests overrides skip_tests for fix verification.
        self.skip_tests = {}
        configurations[self.name]=self

    def prepare(self):
        pass
    def purge(self):
        pass


class ModuleConfiguration(Configuration):
    def __init__(self, name, arch):
        Configuration.__init__(self, name, arch)
        self.modules = []

    def purge(self,):
        import envmod
        print("<b><pre>" + os.getcwd() + "> module purge</pre></b>")
        envmod.modcommand("purge")
    def prepare(self,):
        import envmod
        for mod in self.modules:
            #loaded = os.environ.get('LOADEDMODULES', '').split(':')
            action = 'load'
            #for prefix in envmod._EXCLUSIVE_PREFIXES:
            #    if mod.startswith(prefix):
            #        conflict = next(
            #            (m for m in loaded
            #             if m == prefix[:-1] or m.startswith(prefix)),
            #            None
            #        )
            #        if conflict and conflict != mod:
            ##            action = 'swap ' + conflict
            #            break
            print("<b><pre>" + os.getcwd() +
                  "> module " + action + " " + mod + "</pre></b>")
            envmod.smart_load(mod)




pegasus = ModuleConfiguration("pegasus", "x86_64")
pegasus.baseConfig = ""
pegasus.f90 = "-fortran=gfortran"
#manticore_pgi.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-cvs-manticore"
# pegasus.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-3.24-manticore/ -pdt_c++=g++"#-pdtcompdir=pgi" /usr/local/packages/gcc/4.9/bin/
pegasus.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git" #/packages/papi/6.0.0.1
pegasus.libunwind = "-unwind=download"
# /home/users/wspear/bin/libunwind-1.1/"
#pegasus.cuda = "-cuda=/packages/cuda/10.2"
#" /opt/cuda-4.0.11/"
#manticore_pgi.cupti = "-cupti=/opt/cupti-4.1alpha"
# pegasus.cudatestdir="/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#manticore_pgi.ld_library_path = "/home/users/wspear/bin/libunwind-1.1/lib"
# pegasus.cudametrics="CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
pegasus.mpi = "-mpi"
pegasus.mpiBefore = "mpirun -np 4"  # --mca btl self,tcp --mca pml ob1 -np 4"
pegasus.mpiAfter = ""
# "mpi/openmpi-4.0.1_gcc-8.1","gcc-9.3.0-gcc-4.8.5-a6plyj6", "mpich-3.3.2-gcc-9.3.0-zo67p4i",  binutils, "gcc/4.8"] #mpi-tor/openmpi-1.6.3_pgi-12.10 mpi-tor/openmpi-1.7_pgi-13 , "papi/5.4.3"
#pegasus.modules = ["gcc/10.2.0"] #"mpi/openmpi-3.1.1_gcc-7.3",  "papi/5.6.0", "java"]
pegasus.pdt_config = ""
# Pin RHEL 9 / GCC 15.2 MPICH so `spack load --first` does not pick up stale
# RHEL 8 mpich@4.1.2 (built against removed /packages/gcc/12.2/bin/gcc).
pegasus.spack = [ "mpich@5.0.3%gcc" ] #, "python@:2" ]
#pegasus.modules = [ "mpich/3.2-g" ]
pegasus.url = "pegasus.nic.uoregon.edu"
pegasus.makeExtra = " -j 16 "


pegasus_intel = ModuleConfiguration("pegasus_intel", "x86_64")
pegasus_intel.baseConfig = "-cc=icx -c++=icpx"
pegasus_intel.f90 = "-fortran=intel"
#manticore_pgi.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-cvs-manticore"
# pegasus_intel.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-3.24-manticore/ -pdt_c++=g++"#-pdtcompdir=pgi" /usr/local/packages/gcc/4.9/bin/
pegasus_intel.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git" #/packages/papi/6.0.0.1
pegasus_intel.libunwind = "-unwind=download"
# /home/users/wspear/bin/libunwind-1.1/"
#pegasus_intel.cuda = "-cuda=/usr/local/packages/cuda/10.2"
#" /opt/cuda-4.0.11/"
#manticore_pgi.cupti = "-cupti=/opt/cupti-4.1alpha"
# pegasus_intel.cudatestdir="/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#manticore_pgi.ld_library_path = "/home/users/wspear/bin/libunwind-1.1/lib"
# pegasus_intel.cudametrics="CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
pegasus_intel.mpi = "-mpi "  # "-mpi" -cc=mpicc -c++=mpicxx -fortran=mpif90
# --mca btl self,tcp --mca pml ob1  -np 4" #--mca btl self,tcp --mca pml ob1 -np 4"
pegasus_intel.mpiBefore = "mpirun -genv I_MPI_OFI_PROVIDER TCP  -np 4"
pegasus_intel.mpiAfter = ""
# , "mpi/openmpi-4.0_intel-20" "gcc/4.8"] #mpi-tor/openmpi-1.6.3_pgi-12.10 mpi-tor/openmpi-1.7_pgi-13 , "papi/5.4.3","mpi/openmpi-4.0_intel-20","mpi/openmpi-2.1_intel-18"
pegasus_intel.spack = ["intel-oneapi-compilers@2026.2.0", "intel-oneapi-mpi@2021.19.0"] #, "python@:2"]#"mpi/openmpi-2.1_intel-18", "papi/5.6.0", "java", "gcc/7.3"]
#pegasus_intel.modules = ["papi/5.6.0", "java", "gcc/8.1", "mpi/openmpi-4.0_intel-20"]
pegasus_intel.pdt_config = " -icpx "
pegasus_intel.url = "pegasus.nic.uoregon.edu"
# Cap make parallelism (pegasus and pegasus_intel build concurrently on the
# same host). LLVM_SYMBOLIZER_PATH is auto-resolved from icpx after spack load
# in tau_regression.py so crash dumps symbolize without hardcoding Spack hashes.
pegasus_intel.makeExtra = " -j 8 "


pegasus_pgi = ModuleConfiguration("pegasus_pgi", "x86_64")
pegasus_pgi.baseConfig = "-cc=pgcc -c++=pgc++"
pegasus_pgi.f90 = "-fortran=pgi"
#manticore_pgi.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-cvs-manticore"
# pegasus_pgi.pdt = "-pdt=/home/users/wspear/bin/pdtoolkit-3.24-manticore/ -pdt_c++=g++"#-pdtcompdir=pgi" /usr/local/packages/gcc/4.9/bin/
pegasus_pgi.papi = "-papi=/packages/papi/5.6.0"
pegasus_pgi.libunwind = "-unwind=download"
# /home/users/wspear/bin/libunwind-1.1/"
#pegasus_pgi.cuda = "-cuda=/usr/local/packages/cuda/8.0"
#" /opt/cuda-4.0.11/"
#manticore_pgi.cupti = "-cupti=/opt/cupti-4.1alpha"
# pegasus_pgi.cudatestdir="/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#manticore_pgi.ld_library_path = "/home/users/wspear/bin/libunwind-1.1/lib"
# pegasus_pgi.cudametrics="CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
# "-mpi" -cc=mpicc -c++=mpicxx -fortran=mpif90
pegasus_pgi.mpi = "-mpi -mpilibrary=\"-lmpi_usempif08 -lmpi_usempi_ignore_tkr -lmpi_mpifh -lmpi\""
pegasus_pgi.mpiBefore = "mpirun -np 4"
pegasus_pgi.mpiAfter = ""
# , "gcc/4.8"] #mpi-tor/openmpi-1.6.3_pgi-12.10 mpi-tor/openmpi-1.7_pgi-13 , "papi/5.4.3"
pegasus_pgi.modules = ["mpi/openmpi-2.1_pgi-17",
                       "binutils",  "gcc/4.9", "java"]
pegasus_pgi.pdt_config = " -PGI "
pegasus_pgi.useOpenMPOMPT = False
pegasus_pgi.url = "pegasus.nic.uoregon.edu"


delphi = ModuleConfiguration("delphi", "x86_64")
delphi.baseConfig = ""
delphi.f90 = "-fortran=gfortran"
delphi.papi = "-papi=/packages/papi/6.0.0.1"
delphi.libunwind = "-unwind=download"
delphi.cuda = "-cuda=/packages/cuda/11.5.2"
#delphi.cupti = "-cupti=/packages/cuda/10.2/extras/CUPTI"
delphi.cudatestdir = "/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#delphi.cudametrics = "CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
delphi.otf2 = "-otf=/mnt/beegfs/users/wspear/bin/SPACK/delphi/spack/opt/spack/linux-rhel8-broadwell/gcc-11.3.0/otf2-2.3-fkydc2k3wnlmrodb25bv72qam4rgrqpx"
delphi.mpi = "-mpi"
delphi.mpiBefore = "mpirun -np 4"
delphi.mpiAfter = ""
delphi.modules = [ "openmpi/4.0.6-gcc10.2", "cuda/11.5" ]
delphi.pdt_config = ""
delphi.spack = [ "python" ]
delphi.url = "delphi.nic.uoregon.edu"


delphi_intel = ModuleConfiguration("delphi_intel", "x86_64")
delphi_intel.baseConfig = "-cc=icx -c++=icpx"
delphi_intel.f90 = "-fortran=intel"
delphi_intel.papi = "-papi=/packages/papi/6.0.0.1"
delphi_intel.libunwind = "-unwind=download"
delphi_intel.otf2 = "-otf=/mnt/beegfs/users/wspear/bin/SPACK/delphi/spack/opt/spack/linux-rhel8-broadwell/gcc-11.3.0/otf2-2.3-fkydc2k3wnlmrodb25bv72qam4rgrqpx"
delphi_intel.cuda = "-cuda=/usr/local/packages/cuda/11.5.2"
#delphi_intel.cupti = "-cupti=/packages/cuda/10.2/extras/CUPTI"
delphi_intel.cudatestdir = "/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#delphi_intel.cudametrics = "CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
delphi_intel.mpi = "-mpi "
delphi_intel.mpiBefore = "mpirun -genv I_MPI_OFI_PROVIDER TCP -np 4"
delphi_intel.mpiAfter = ""
# "mpi/openmpi-4.0_intel-20" "mpi/openmpi-2.1_intel-18"
delphi_intel.modules = [ "cuda/11.5" ]
delphi_intel.pdt_config = " -icpc "
delphi_intel.spack = [ "python", "intel-oneapi-compilers", "intel-oneapi-mpi" ] #"python@:2", (Why?)
delphi_intel.url = "delphi.nic.uoregon.edu"


delphi_pgi = ModuleConfiguration("delphi_pgi", "x86_64")
delphi_pgi.baseConfig = "-cc=pgcc -c++=pgc++"
delphi_pgi.f90 = "-fortran=pgi"
delphi_pgi.papi = "-papi=/packages/papi/5.6.0"
delphi_pgi.libunwind = "-unwind=download"
delphi_pgi.cuda = "-cuda=/usr/local/packages/cuda/10.2"
delphi_pgi.cudatestdir = "/home/users/scottb/NVIDIA_GPU_Computing_SDK/C/bin/linux/release/"
#delphi_pgi.cudametrics = "CUDA.Tesla_M2070.domain_d.warps_launched:CUDA.Tesla_M2070.domain_d.active_cycles"
delphi_pgi.mpi = " -mpi "
delphi_pgi.mpiBefore = "mpirun -np 4"
delphi_pgi.mpiAfter = ""
delphi_pgi.modules = [ "gcc", "nvhpc/21.5%gcc@8.1.0",   #"mpi/openmpi-3.1_pgi-19 ",
                      "cuda/10.2", "papi/5.6.0", "java"]
delphi_pgi.pdt_config = " -PGI "
delphi_pgi.useOpenMPOMPT = False
delphi_pgi.cleanBFD=True
delphi_pgi.url = "delphi.nic.uoregon.edu"

yu = Configuration("yu", "x86_64")
yu.baseConfig = ""
yu.f90 = "-fortran=gfortran"
yu.mpi = "-mpi"
yu.mpiBefore = "mpirun -np 4"
yu.mpiAfter = ""
yu.papi = "-papi=/home/wspear/bin/papi-git-ubuntu24-x86_64"
#yu.useOpenMPOMPT = False
yu.makeExtra = " -j "
yu.url = "yu"
yu.remoteHome = "/home/wspear"
yu.use_libpython = True
yu.test_no_pdt = True
yu.use_dyninst = True
_yu_dyn_root = "/home/wspear/bin/tau2dyninsttest/tau2/x86_64"
yu.dyninst = (
    f"-dyninst={_yu_dyn_root}/dyninst-13.0.0 "
    f"-boost={_yu_dyn_root}/boost_1_79_0 "
    f"-tbb={_yu_dyn_root}/intel-tbb-2021.9"
)
yu.dyninst_lib_path = (
    f"{_yu_dyn_root}/dyninst-13.0.0/lib:"
    f"{_yu_dyn_root}/intel-tbb-2021.9/install/lib:"
    f"{_yu_dyn_root}/boost_1_79_0/lib"
)

miniyu = Configuration("miniyu", "x86_64")
miniyu.baseConfig = ""
miniyu.f90 = "-fortran=gfortran"
miniyu.mpi = "-mpi"
miniyu.mpiBefore = "mpirun -np 4"
miniyu.mpiAfter = ""
miniyu.papi = "-papi=/home/wspear/bin/papi-git-ubuntu24-x86_64"
miniyu.useOpenMPOMPT = False
miniyu.makeExtra = " -j "
miniyu.minimal = True
miniyu.url = "yu"
miniyu.remoteHome = "/home/wspear"



tmpconfig = instinct = ModuleConfiguration("instinct", "x86_64")
tmpconfig.baseConfig = ""
tmpconfig.f90 = "-fortran=gfortran"
tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/ubuntu24-x86_64/papi-git"
tmpconfig.libunwind = "-unwind=download"
#tmpconfig.rocm = "-roctracer=/opt/rocm/roctracer/ -rocprofiler=/opt/rocm/rocprofiler/ -rocm -cc=hipcc"
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g\\ -O0 "
#\ -fPIE\ -fPIC
tmpconfig.modules=["openmpi/4.1.8_gcc13.2.0", "java"]
tmpconfig.url = "instinct.nic.uoregon.edu"
tmpconfig.use_libpython = True
tmpconfig.test_no_pdt = True


tmpconfig = instinct_rocm = ModuleConfiguration("instinct_rocm", "x86_64")
tmpconfig.baseConfig = "-c++=hipcc -cc=amdclang"
tmpconfig.f90 = "-fortran=amdflang"
tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "/storage/usersb/wspear/bin/SPACK/instinct/spack/opt/spack/linux-ubuntu22.04-zen3/gcc-11.4.0/papi-6.0.0.1-wolpsrjiqgxmmysdyd2nxmih2unpqdyz" # /packages/papi/6.0.0.1"
tmpconfig.libunwind = "-unwind=download"
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.2.0/roctracer/ -rocprofiler=/opt/rocm-5.2.0/rocprofiler/ -rocm" #DEPRECATED
tmpconfig.rocm = "-rocprofsdk -rocm"
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g3\ -Og"
tmpconfig.modules=["rocm/7.1.1"]
tmpconfig.spack = ["openmpi@4.1.5%rocmcc"]
tmpconfig.url = "instinct.nic.uoregon.edu"

tmpconfig = omnia_rocm = ModuleConfiguration("omnia_rocm", "x86_64")
tmpconfig.baseConfig = "-c++=amdclang++ -cc=amdclang"
tmpconfig.f90 = "-fortran=amdflang"
tmpconfig.envVars |= {'LEGACY_FFLAGS': ''}  # amdflang rejects -std=legacy
tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/ubuntu24-x86_64/papi-git"
tmpconfig.libunwind = "-unwind=download"
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.5.0/roctracer/ -rocprofiler=/opt/rocm-5.5.0/rocprofiler/ -rocm"
#tmpconfig.rocm = "-roctracer=/opt/rocm-7.1.1 -rocprofiler=/opt/rocm-7.1.1 -rocm" #DEPRECATED
tmpconfig.rocm = "-rocprofsdk -rocm"
# Disable deprecated btl/openib so OpenMPI 4.1.6 uses UCX 1.20.0 cleanly for
# both PML and MPI-3 RMA (btl/openib intermittently SIGSEGVs in setup_qps on
# omnia even without TAU).
tmpconfig.mpiBefore = "mpirun -np 4 --mca btl ^openib -mca prte_forward_signals SIGQUIT,SIGINT,SIGTERM,SIGUSR1,SIGUSR2"
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g3\ -Og"
tmpconfig.modules = ["rocm/7.1.1", "java/22"]
# Keep omnia's amdclang/amdflang-built OpenMPI 4.1.6 on PATH and pair it with
# the Spack UCX 1.20.0 it was compiled against (its RUNPATH omits UCX, so it
# otherwise loads Ubuntu's system libucp.so.0 1.16.0 and falls back to openib).
tmpconfig.path = "/home/users/wspear/bin/SPACK/omnia/openmpi-4.1.6/bin"
tmpconfig.ld_library_path = (
    "/storage/users/wspear/bin/SPACK/omnia/spack/opt/spack/linux-icelake/"
    "ucx-1.20.0-cnqd5pvylzmfohymp3wuh2sy5vtxohdj/lib"
)
#tmpconfig.spack = ["openmpi"]
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.5.0/roctracer/ -rocprofiler=/opt/rocm-5.5.0/rocprofiler/ -rocm"
tmpconfig.url = "omnia"
tmpconfig.use_libpython = True

tmpconfig = odyssey_rocm = ModuleConfiguration("odyssey_rocm", "craycnl")
tmpconfig.baseConfig = "-c++=CC -cc=cc"
tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git"
tmpconfig.libunwind = "-unwind=download"
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.5.0/roctracer/ -rocprofiler=/opt/rocm-5.5.0/rocprofiler/ -rocm"
#tmpconfig.rocm = "-roctracer=/opt/rocm-7.1.1 -rocprofiler=/opt/rocm-7.1.1 -rocm" #DEPRECATED
tmpconfig.rocm = "-rocprofsdk -rocm -elfutils=download"
tmpconfig.mpiBefore = "srun -n 4"
tmpconfig.mpiCommand = "srun"
#"mpirun -np 4 -mca prte_forward_signals SIGQUIT,SIGINT,SIGTERM,SIGUSR1,SIGUSR2"
tmpconfig.mpi = "-mpi"
# Swapping gcc-native -> gcc/12.2.0 removes /opt/rh/gcc-toolset-13/root/usr/bin
# from PATH so Cray's cc wrapper is not shadowed, while keeping native Cray PE
# (PrgEnv-gnu + cray-mpich + srun) alongside rocm/7.1.1.
tmpconfig.modules = [ "PrgEnv-gnu", "gcc/12.2.0", "rocm/7.1.1" ]
#tmpconfig.useropt = " -useropt=-g3\ -Og"
#tmpconfig.modules=["rocm/7.1.1", "java"] #[ "rocm/5.5.0" , "mpich/031021-llvm12" ] "openmpi/4.1.8_gcc13.2.0",
#tmpconfig.spack = ["openmpi"]
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.5.0/roctracer/ -rocprofiler=/opt/rocm-5.5.0/rocprofiler/ -rocm"
tmpconfig.url = "odyssey"

tmpconfig = sever = ModuleConfiguration("sever", "x86_64")
tmpconfig.baseConfig = "-cc=icx -c++=icpx"
#tmpconfig.f90 = "-fortran=intel"
tmpconfig.level_zero="-level_zero"
tmpconfig.opencl="-opencl"
#tmpconfig.pdt_config = " -GNU "
#tmpconfig.papi = "-papi=/packages/papi/6.0.0.1"
tmpconfig.libunwind = "-unwind=download"
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g3\ -Og"
tmpconfig.url = "sever.nic.uoregon.edu"
tmpconfig.spack = ["openjdk"]



tmpconfig = headroom = ModuleConfiguration("headroom", "x86_64")
tmpconfig.baseConfig = "-cc=icx -c++=icpx"
tmpconfig.f90 = "-fortran=intel"
tmpconfig.level_zero="-level_zero"
tmpconfig.opencl="-opencl"
#tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/ubuntu24-x86_64/papi-git"
tmpconfig.metrics = "PAPI_L1_DCM:PAPI_L2_DCM:PAPI_L2_DCR:PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP:PAPI_BR_PRC"
tmpconfig.libunwind = "-unwind=download"
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g3\ -Og"
tmpconfig.url = "headroom.nic.uoregon.edu"



tmpconfig = saturn = ModuleConfiguration("saturn", "x86_64")
tmpconfig.baseConfig = ""
tmpconfig.f90 = "-fortran=gfortran"
tmpconfig.cuda = "-cuda=/packages/cuda/13.2.1"
tmpconfig.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git"
tmpconfig.libunwind = "-unwind=download"
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
tmpconfig.modules = ["openmpi/4.1.8_gcc13.2.0", "cuda/13.2"]
tmpconfig.url = "saturn.nic.uoregon.edu"
# Module python/3.12.11 (auto-loaded because system python3 is 3.10) is static-only
# (no libpython3.12.so), so use pstubs rather than linking libpython directly.
tmpconfig.use_libpython = False
tmpconfig.cuda_pc_sampling = True


tmpconfig = hopper1 = ModuleConfiguration("hopper1", "arm64_linux")
tmpconfig.baseConfig = ""
tmpconfig.f90 = "-fortran=gfortran"
tmpconfig.cuda = "-cuda=/packages/cuda/12.5.1"
#tmpconfig.level_zero="-level_zero"
#tmpconfig.opencl="-opencl"
#tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/hopper1/papi-git"
tmpconfig.metrics = "PAPI_L1_DCM:PAPI_L2_DCM:PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP:PAPI_BR_PRC"
#tmpconfig.libunwind = "-unwind=download" #TODO; FIX on arm64_linux
tmpconfig.mpiBefore = "mpirun -np 4 "
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g3\ -Og"
tmpconfig.modules=[ "openmpi", "cuda/12.5" ]
tmpconfig.url = "hopper1.nic.uoregon.edu"
tmpconfig.use_libpython = True


tmpconfig = gilgamesh_nvhpc = ModuleConfiguration("gilgamesh_nvhpc", "craycnl")
# Use Cray PE wrappers (cc/CC) backed by PrgEnv-nvidia rather than spelling out
# nvc/nvc++ explicitly and fighting with a spack gcc-built mpich.  With
# PrgEnv-nvidia loaded, the PE wrappers front nvc/nvc++ and PE MPI is used
# directly, so mpicc -show correctly reports nvc.
tmpconfig.baseConfig = "-c++=CC -cc=cc -pdt_c++=g++"
#tmpconfig.f90 = "-fortran=ftn" #nvfortran"
tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git"
# Partition 'greece' spans gilgamesh (AMD EPYC 7413, Zen 3) and illyad
# (AMD EPYC 7402, Zen 2). Zen 2 lacks PAPI_L1_DCM, so use non-derived
# presets supported on both nodes (5 native counters / 7 multiplexed).
tmpconfig.metrics = "PAPI_L2_DCM:PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP"
tmpconfig.multiplex_metrics = (
    "PAPI_L1_DCA:PAPI_L2_DCM:PAPI_L2_DCR:"
    "PAPI_TOT_INS:PAPI_TOT_CYC:PAPI_BR_INS:PAPI_BR_MSP"
)
#tmpconfig.libunwind = "-unwind=download"
# Partition 'triad' spans gilgamesh (Zen 3), illyad (Zen 2), and odyssey (Zen 4).
# Default to gilgamesh on local NVMe /tmp/regression; runtests.py probes
# fallback_urls (illyad, odyssey) and pins -w <chosen_node> so build and MPI
# execution always stay on the same healthy node. When all nodes fail SLURM,
# runtests.py falls back to gilgamesh so non-MPI tests still run.
tmpconfig.mpiBefore = "srun -p triad -w gilgamesh -n 4"
tmpconfig.mpiCommand = "srun"
tmpconfig.mpi = "-mpi"
# Ensure Cray PE wrappers (cc/CC) precede /opt/rh/gcc-toolset-13/root/usr/bin/cc
# on illyad/odyssey, and ensure /opt/cray/pe/lib64 (libpmi.so.0) is discoverable
# on illyad where it is not listed in /etc/ld.so.cache.
tmpconfig.path = "/opt/cray/pe/craype/default/bin"
tmpconfig.ld_library_path = "/opt/cray/pe/lib64"
#tmpconfig.useropt = " -useropt=-g\\ -O2"
# Use Cray PE UCX (craype-network-ucx + cray-mpich-ucx/8.1.30) to bypass
# gilgamesh's broken /opt/mvapich/tpl/lib/libefa.so.1 pulled in by Cray OFI.
tmpconfig.modules=[ "craype-x86-rome", "PrgEnv-nvidia", "craype-network-ucx", "cray-mpich-ucx/8.1.30", "gcc/12.2.0" ] #, "nvhpc/23.5" ]
# No spack mpich: use Cray PE MPI (cray-mpich) so mpicc/mpicxx wrap nvc/nvc++.
# Use Spack python%gcc@8.5.0 (RHEL 8 binutils-compatible ELF + shared libpython)
# so use_libpython=True links cleanly under NVHPC and survives cleanBFD's module purge.
tmpconfig.spack = [ "python%gcc@8.5.0" ]
tmpconfig.cleanBFD=True
tmpconfig.envVars |= {'EXTRA_FFLAGS':'-noswitcherror'}
tmpconfig.url = "gilgamesh.nic.uoregon.edu"
tmpconfig.fallback_urls = ["illyad", "odyssey"]
tmpconfig.use_libpython = True
# Cray MPICH's NVIDIA build (nvidia/23.3 ABI across 8.1.25..9.0.1) does not
# ship mpi_f08.mod or Fortran 2008 symbols in libmpifort_nvidia.so.
tmpconfig.use_mpi_f08 = False

tmpconfig = gary = ModuleConfiguration("gary", "craycnl")
tmpconfig.baseConfig = "-c++=CC -cc=cc"  #-c++=nvc++ -cc=nvc -pdt_c++=g++"
#tmpconfig.f90 = "-fortran=nvfortran" 
#-tmpconfig.pdt_config = " -GNU "
tmpconfig.papi = "-papi=/home/users/wspear/bin/rhel8-x86_64/papi-git"
#tmpconfig.libunwind = "-unwind=download"
#tmpconfig.rocm = "-roctracer=/opt/rocm-5.2.0/roctracer/ -rocprofiler=/opt/rocm-5.2.0/rocprofiler/ -rocm"
tmpconfig.mpiBefore = "srun -p cray  -n 4 " #--mca btl self,tcp  --mca orte_base_help_aggregate 0
tmpconfig.mpi = "-mpi"
#tmpconfig.useropt = " -useropt=-g\\ -O2"
tmpconfig.mpiCommand = "srun"
tmpconfig.envVars |= {'DEFAULT_FFLAGS':'-O3', 'LEGACY_FFLAGS':''}  # Cray ftn rejects -std=legacy
tmpconfig.url = "gary.nic.uoregon.edu"
tmpconfig.fallback_urls = ["roberta"]
tmpconfig.runroot = "/home/users/wspear/regression"
#tmpconfig.modules=[ "craype-x86-rome", "PrgEnv-nvhpc", "gcc/12.2.0",  "nvhpc/23.5"  ]  #"gcc/12.2"]  #"nvhpc/22.11"]
#tmpconfig.spack=[  "nvhpc+mpi" ] #, "mpich%nvhpc"   ]  #"/2v5nfh", "/uvtby3g"]   #"mpich%nvhpc@22.11"]
#tmpconfig.cleanBFD=True

