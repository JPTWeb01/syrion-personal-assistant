#!/usr/bin/env bash
# Reads a pull request's changed paths, one per line, on stdin, and prints "false" only when every
# path is one the Python tests never read: the dashboard, docs/ or a top-level Markdown file.
# Anything else, a path git had to quote or with .. in it, or no paths at all prints "true", so when in doubt the
# Python tests run. CI runs them on every push to main whatever this says.
set -euo pipefail

safe='^(apps/dashboard/|docs/)|^[^/]+\.md$'
seen=false
while IFS= read -r path || [ -n "$path" ]; do
  [ -z "$path" ] && continue
  seen=true
  if [[ $path == *..* ]] || ! [[ $path =~ $safe ]]; then
    echo true
    exit 0
  fi
done
if [ "$seen" = true ]; then echo false; else echo true; fi
