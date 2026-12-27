#!/usr/bin/env bash
# One GitHub issue per failing image, found by its title `[vuln] <key>` (sbom.yml). A scan that fails again comments on
# the open issue instead of opening a second one; a scan that passes closes it. Uses the `gh` CLI with GH_TOKEN
# (the workflow token, `issues: write`) and GH_REPO or --repo from the checkout.
#   vuln-issue.sh open  KEY BODYFILE [RUN_URL]   open the issue, or comment on the open one (BODYFILE not empty)
#   vuln-issue.sh close KEY [RUN_URL]            close the open issue with a comment (nothing to do if none)
#   vuln-issue.sh prune LISTFILE [RUN_URL]       close the issues of images that are no longer deployed: LISTFILE is the JSON
#                                                array of scanned images. The key holds the tag, so a bump orphans its issue.
set -euo pipefail
# A transient API error (a 503 on `gh issue close` turned a clean scan red, #209) is retried: three attempts, with
# GH_RETRY_SLEEP seconds (default 5) times the attempt number between them. A permanent error still fails, after about 15 s.
# Not idempotent for `issue create`: a 503 sent after GitHub created the issue can leave two issues; the next run comments on the first.
gh_retry() {
  local i
  for i in 1 2 3; do
    "$@" && return 0
    [ "$i" = 3 ] || { echo "vuln-issue.sh: gh $2 $3 failed (attempt $i of 3), retrying" >&2; sleep $((i * ${GH_RETRY_SLEEP:-5})); }
  done
  return 1
}
cmd="${1:?open|close|prune}"; key="${2:?key}"
if [ "$cmd" = prune ]; then
  url="${3:-}"
  # A broken or empty list would close every issue: refuse it.
  jq -e 'type == "array" and length > 0 and all(.[]; type == "string")' "$key" >/dev/null 2>&1 ||
    { echo "vuln-issue.sh: '$key' is not a non-empty JSON array of images, nothing closed" >&2; exit 1; }
  # `VEX statements` is not an image and has its own job.
  open_issues="$(gh_retry gh issue list --state open --search '"[vuln]" in:title' --json number,title --limit 200)"
  gone="$(jq -r --slurpfile l "$key" '.[] | select(.title | startswith("[vuln] ")) | . + {k: (.title | ltrimstr("[vuln] "))}
    | select(.k != "VEX statements") | select(.k as $k | $l[0] | index($k) | not) | "\(.number)\t\(.k)"' <<<"$open_issues")"
  while IFS=$'\t' read -r n k; do
    [ -n "$n" ] || continue
    gh_retry gh issue close "$n" --comment "No longer deployed: \`$k\` is not in the inventory of $url. The image that replaced it has its own scan." >/dev/null
    echo "closed #$n ($k is no longer deployed)"
  done <<<"$gone"
  exit 0
fi
title="[vuln] $key"
# Exact title match: `gh issue list --search` is a text search and returns near matches.
number="$(gh_retry gh issue list --state open --search "\"$title\" in:title" --json number,title --limit 50 \
  | jq -r --arg t "$title" '[.[] | select(.title == $t)][0].number // empty')"
case "$cmd" in
  open)
    body="${3:?body file}"; url="${4:-}"
    # No report, no issue: a scan that did not run (#197) must not open an issue with an empty code block. The same file
    # holds the output of check-vex.py for the `VEX statements` key, hence the neutral wording.
    [ -s "$body" ] || { echo "vuln-issue.sh: no report in '$body' (missing or empty), nothing to report for $key" >&2; exit 1; }
    text="$(printf 'Scan failed again: %s\n\n%s\n' "$url" "$(head -c 20000 "$body")")"
    if [ -n "$number" ]; then
      gh_retry gh issue comment "$number" --body "$text" >/dev/null
      echo "commented on #$number"
    else
      gh_retry gh issue create --title "$title" --body "$(printf 'The image scan (CRITICAL with a fix upstream) fails for `%s`.\n\nRun: %s\n\nSeverity clock: docs/patching.md. Fix the image, or record a reasoned, dated waiver in `.vex/openaether-apps.openvex.json` (`scripts/check-vex.py` fails on an expired one).\n\n```\n%s\n```\n' "$key" "$url" "$(head -c 20000 "$body")")" >/dev/null
      echo "opened an issue for $key"
    fi ;;
  close)
    url="${3:-}"
    if [ -n "$number" ]; then
      gh_retry gh issue close "$number" --comment "The scan passes again: $url" >/dev/null
      echo "closed #$number"
    fi ;;
  *) echo "usage: $0 open|close KEY ... | prune LISTFILE [RUN_URL]" >&2; exit 2 ;;
esac
