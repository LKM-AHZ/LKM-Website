#!/usr/bin/env bash
# Install an explicitly pinned client into the ephemeral CI tool directory.
set -euo pipefail
version=${KUBECTL_VERSION:-v1.31.0}
[[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 2
directory=${RUNNER_TEMP:?}/lkm-tools
mkdir -p "$directory"
base="https://dl.k8s.io/release/$version/bin/linux/amd64"
curl --fail --silent --show-error --location "$base/kubectl" -o "$directory/kubectl"
curl --fail --silent --show-error --location "$base/kubectl.sha256" -o "$directory/kubectl.sha256"
read -r expected < "$directory/kubectl.sha256" || [[ -n "$expected" ]]
printf '%s  %s\n' "$expected" "$directory/kubectl" | sha256sum --check --status
chmod +x "$directory/kubectl"
printf '%s\n' "$directory" >> "${GITHUB_PATH:?}"
