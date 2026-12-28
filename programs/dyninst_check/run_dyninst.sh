#!/usr/bin/env bash
set -euo pipefail

# Binary-rewrite ./dyninst_check with tau_run and execute the instrumented copy.
# Resolves TAU_SUFFIX, DYNINSTDIR, and TAU_LIB_DIR from TAU_MAKEFILE so this
# works seamlessly with both prebuilt Dyninst trees and Spack Dyninst installs.

if [ -z "${TAU_MAKEFILE:-}" ] || [ ! -f "${TAU_MAKEFILE}" ]; then
    echo "ERROR: TAU_MAKEFILE is not set or missing: '${TAU_MAKEFILE:-}'" >&2
    exit 1
fi

mk_base="$(basename "${TAU_MAKEFILE}")"
tau_suffix="${mk_base#Makefile.tau}"

read_mk_var() {
    local var="$1"
    awk -v k="$var" '
        $0 ~ "^[[:space:]]*" k "[[:space:]]*=" {
            sub("^[[:space:]]*" k "[[:space:]]*=[[:space:]]*", "")
            val = $0
        }
        END { print val }
    ' "${TAU_MAKEFILE}" | sed 's/[[:space:]]*$//'
}

tau_lib_dir="$(dirname "${TAU_MAKEFILE}")"
dyninst_dir="${DYNINSTDIR:-$(read_mk_var DYNINSTDIR)}"

extra_ld="${tau_lib_dir}"
if [ -n "${TAU_DYNINST_LIB_PATH:-}" ]; then
    extra_ld="${TAU_DYNINST_LIB_PATH}:${extra_ld}"
fi
if [ -n "${dyninst_dir}" ]; then
    for sub in lib lib64; do
        if [ -d "${dyninst_dir}/${sub}" ]; then
            extra_ld="${dyninst_dir}/${sub}:${extra_ld}"
        fi
    done
fi
export LD_LIBRARY_PATH="${extra_ld}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"

if [ -z "${DYNINSTAPI_RT_LIB:-}" ] && [ -n "${dyninst_dir}" ]; then
    for cand in "${dyninst_dir}/lib/libdyninstAPI_RT.so" "${dyninst_dir}/lib64/libdyninstAPI_RT.so"; do
        if [ -f "${cand}" ]; then
            export DYNINSTAPI_RT_LIB="${cand}"
            break
        fi
    done
fi

if ! command -v tau_run >/dev/null 2>&1; then
    echo "ERROR: tau_run not found in PATH (${PATH})" >&2
    exit 1
fi

rm -f ./dyninst_check.inst
tau_run "-XrunTAUsh${tau_suffix}" -o ./dyninst_check.inst ./dyninst_check
exec ./dyninst_check.inst
