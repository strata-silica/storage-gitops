#!/usr/bin/env bash
set -euo pipefail
workflow=strata-silica/storage-gitops/.github/workflows/runtime-images.yml
gh attestation verify operations/images/lock.json -R strata-silica/storage-gitops --signer-workflow "$workflow" --source-ref refs/heads/main
python operations/interfaces/image_gate.py list > "$RUNNER_TEMP/runtime-refs"
test -s "$RUNNER_TEMP/runtime-refs"
export workflow
# A fresh Sigstore trust cache has a single writer.
xargs -n1 -P1 bash -ec '
  identity=(--certificate-identity "https://github.com/$workflow@refs/heads/main" --certificate-oidc-issuer https://token.actions.githubusercontent.com)
  cosign verify "${identity[@]}" "$1" >/dev/null
  cosign verify-attestation "${identity[@]}" --type https://strata-silica.github.io/storage-gitops/runtime-image/v1 "$1" >/dev/null
' _ < "$RUNNER_TEMP/runtime-refs"
