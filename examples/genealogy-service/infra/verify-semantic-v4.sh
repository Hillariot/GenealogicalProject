#!/usr/bin/env bash
# Run inside an isolated acceptance container with the checkout and private inputs mounted.
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd -- "$here/.."
if [[ ! -r services/extraction/verify_semantic_v4.py ]]; then
  printf '%s\n' '{"status":"missing","resource":"checkout"}'
  exit 3
fi
export PYTHONPATH="$PWD/services/extraction/src:$PWD/services/genealogy/src:$PWD/services/recognition/src:$PWD/packages/models/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${SEMANTIC_ACCEPTANCE_PYTHON:-python}" services/extraction/verify_semantic_v4.py "$@"
