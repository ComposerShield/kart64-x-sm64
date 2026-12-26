#!/usr/bin/env bash
# Populate missing forks from public history plus the local crossover commits.
# Never check out a different commit in an existing working tree.
set -euo pipefail
cd "$(dirname "$0")/.."

# A missing .git file does not mean the directory is unused. Even ignored
# files must survive when Git reattaches an existing submodule object store.
require_empty() {
    if [[ -e "$1" || -L "$1" ]]; then rmdir "$1"; fi
}

prepare_fork() (
    local name=$1 path="external/$1" pin url scratch= repo
    if [[ -e "$path/.git" ]]; then return; fi

    require_empty "$path"
    pin=$(git rev-parse ":$path")
    git submodule init -- "$path"
    url=$(git config --get "submodule.$path.url")
    repo=$(git rev-parse --git-path "modules/$path")
    if [[ ! -d "$repo" ]]; then
        # Prepare away from the destination so an interrupted fetch can be retried.
        mkdir -p external
        scratch=$(mktemp -d external/.bootstrap.XXXXXX)
        trap 'rm -rf "$scratch"' EXIT
        git clone --no-checkout -- "$url" "$scratch"
        repo=$scratch/.git
    fi

    if ! git --git-dir="$repo" cat-file -e "$pin^{commit}" 2>/dev/null; then
        git --git-dir="$repo" bundle unbundle "forks/$name.bundle"
    fi

    if [[ -n "$scratch" ]]; then
        git -C "$scratch" checkout --detach "$pin"
        mv "$scratch" "$path"
        git submodule absorbgitdirs -- "$path"
    else
        # A deinitialized submodule still has a local object store.
        git submodule update --init --checkout --no-fetch -- "$path"
    fi
)

prepare_nested() {
    local parent=$1 path
    [[ -f "$parent/.gitmodules" ]] || return 0
    # Read actual gitlinks, since .gitmodules can retain obsolete entries.
    while IFS= read -r path; do
        if [[ ! -e "$parent/$path/.git" ]]; then
            require_empty "$parent/$path"
            git -C "$parent" submodule update --init --checkout -- "$path"
        fi
        prepare_nested "$parent/$path"
    done < <(git -C "$parent" ls-files --stage | sed -n 's/^160000 [a-f0-9]* 0[[:space:]]//p')
}

prepare_fork SpaghettiKart
prepare_fork sm64coopdx
prepare_nested external/SpaghettiKart
