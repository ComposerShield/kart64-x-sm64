#!/usr/bin/env bash
# Stage the parent's updated gitlinks first. Bundles include committed changes
# since the public base only, never working-tree files or other branches.
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p forks
scratch=$(mktemp -d forks/.snapshot.XXXXXX)
trap 'rm -rf "$scratch"' EXIT

snapshot() {
    local name=$1 base=$2 path="external/$1" pin
    pin=$(git rev-parse ":$path")
    if [[ $(git -C "$path" rev-parse HEAD) != "$pin" ]]; then
        echo "$path HEAD differs from the staged gitlink. Stage the intended commit before snapshotting." >&2
        exit 1
    fi
    git -C "$path" merge-base --is-ancestor "$base" HEAD
    git -C "$path" bundle create "$PWD/$scratch/$name.bundle" "$base..HEAD"
    git -C "$path" bundle verify "$PWD/$scratch/$name.bundle"
}

snapshot SpaghettiKart ce0f9358f0505bbdeb76b1aff7a25556cda3fdef
snapshot sm64coopdx 8cd6e5977d9f920d51ca71f2c61801d019ed79c6
mv "$scratch"/*.bundle forks/
