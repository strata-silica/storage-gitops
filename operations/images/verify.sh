#!/usr/bin/env bash
set -euo pipefail
workflow=strata-silica/storage-gitops/.github/workflows/runtime-images.yml
gh attestation verify operations/images/lock.json -R strata-silica/storage-gitops --signer-workflow "$workflow" --source-ref refs/heads/main
python operations/interfaces/image_gate.py list > "$RUNNER_TEMP/runtime-refs"
test -s "$RUNNER_TEMP/runtime-refs"
