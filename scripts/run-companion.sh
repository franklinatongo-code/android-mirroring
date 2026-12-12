#!/usr/bin/env bash
# Start / stop / inspect the MirrorLink PC bridge using the bundled Python.
#
#   scripts/run-companion.sh            # same as: start
#   scripts/run-companion.sh status
#   scripts/run-companion.sh stop
#   scripts/run-companion.sh test
#   scripts/run-companion.sh clipboard-image ~/Pictures/pic.png
#
# Extra arguments are passed to `python -m scrcx.companion`. Set
# ANDROID_SERIAL when more than one phone is connected.
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"

PYTHON="${ROOT}/python/bin/python3"
if [[ ! -x "${PYTHON}" ]]; then
    PYTHON="$(command -v python3 || true)"
fi
if [[ -z "${PYTHON}" ]]; then
    echo "python3 not found" >&2
    exit 1
fi

export PYTHONPATH="${ROOT}${PYTHONPATH:+:${PYTHONPATH}}"
export PATH="${ROOT}/scrcpy:${ROOT}/scrcpy-bin:${PATH}"

args=("$@")
if [[ ${#args[@]} -eq 0 ]]; then
    args=(start)
fi
if [[ -n "${ANDROID_SERIAL:-}" ]]; then
    has_serial=false
    for a in "${args[@]}"; do
        [[ "$a" == "--serial" ]] && has_serial=true
    done
    $has_serial || args+=(--serial "${ANDROID_SERIAL}")
fi

exec "${PYTHON}" -m scrcx.companion "${args[@]}"
