#!/usr/bin/env bash
#
# Adds a GitHub Copilot MCP OAuth credential to the vault created by
# scripts/setup.sh. This is what lets the Code Reviewer agent actually call
# GitHub MCP tools (read PRs, post review comments) — the agent config
# declares the MCP server but carries no auth by design.
#
# TOKEN HANDLING: run the script with no token and it asks for one without
# showing it. GITHUB_MCP_TOKEN is still read when it is already exported (from
# a secret manager, say), but do not type `GITHUB_MCP_TOKEN=ghp_... script`:
# that line lands in shell history. The token is never accepted as a CLI
# argument, never echoed or logged, and it is handed to `ant` on standard
# input, not on its command line, where other programs on the machine could
# read it while `ant` runs. One exception to "never in a file": replacing a
# token uses a here-string so that `ant` cannot miss the body (a missed body
# there would change nothing and still report success), and older bash keeps
# a here-string in a private temporary file for the moment `ant` starts.
#
# KNOWN GAP: this creates the credential WITHOUT a `refresh` block, so the
# token will not auto-renew — GitHub Copilot MCP's OAuth app registration
# details (token endpoint, client auth style) aren't available to verify
# from this environment. Until that's resolved, treat this as a manual
# rotation: re-run this script with a fresh token when the old one expires.
#
# The first run creates the credential and saves its id as GITHUB_CRED_ID in
# .managed-agents.env. Later runs replace the token of that credential: a
# vault takes only one active credential per MCP server address, so creating
# a second one is refused (409 conflict).
#
# Requires: `ant` CLI installed and authenticated; scripts/setup.sh already
# run with --apply (needs VAULT_ID from .managed-agents.env).
#
# Usage:
#   scripts/add_github_credential.sh        # asks for the token

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_ROOT/.managed-agents.env"
GITHUB_MCP_SERVER_URL="https://api.githubcopilot.com/mcp/"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "error: $ENV_FILE not found. Run 'scripts/setup.sh --apply' first." >&2
  exit 1
fi

# shellcheck source=/dev/null
source "$ENV_FILE"

if [[ -z "${VAULT_ID:-}" ]]; then
  echo "error: VAULT_ID not set in $ENV_FILE." >&2
  exit 1
fi

if [[ -z "${GITHUB_MCP_TOKEN:-}" ]]; then
  if [[ -t 0 ]]; then
    read -rs -p "GitHub token (not shown): " GITHUB_MCP_TOKEN
    echo
  fi
  if [[ -z "${GITHUB_MCP_TOKEN:-}" ]]; then
    echo "error: no token. Run this script in a terminal and type it when asked," >&2
    echo "or export GITHUB_MCP_TOKEN from your secret manager first." >&2
    exit 1
  fi
fi

# The token goes into a quoted YAML value below, so it may hold only the
# characters GitHub tokens are made of.
if [[ ! "$GITHUB_MCP_TOKEN" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  echo "error: that does not look like a GitHub token (letters, digits, _ . - only)." >&2
  exit 1
fi

if ! command -v ant >/dev/null 2>&1; then
  echo "error: 'ant' CLI not found. Install it first — see shared/anthropic-cli.md." >&2
  exit 1
fi

if [[ -n "${GITHUB_CRED_ID:-}" ]]; then
  echo "Replacing the token of credential $GITHUB_CRED_ID in vault $VAULT_ID ..."
  # Same auth type as it was created with: the address cannot be changed, only the token.
  # The request body is built by the shell itself and given to `ant` on standard input.
  body=$(printf 'auth:\n  type: mcp_oauth\n  access_token: "%s"\n' "$GITHUB_MCP_TOKEN")
  ant beta:vaults:credentials update \
    --vault-id "$VAULT_ID" \
    --credential-id "$GITHUB_CRED_ID" > /dev/null <<<"$body"
  echo "Token replaced."
else
  echo "Adding GitHub Copilot MCP credential to vault $VAULT_ID ..."

  # The request body is built by the shell itself and given to `ant` on
  # standard input, so the token is on no command line. `set +x` (already
  # off) and no `echo "$GITHUB_MCP_TOKEN"` anywhere in this file keeps it out
  # of script output.
  body=$(printf 'display_name: GitHub Copilot MCP\nauth:\n  type: mcp_oauth\n  mcp_server_url: "%s"\n  access_token: "%s"\n' \
    "$GITHUB_MCP_SERVER_URL" "$GITHUB_MCP_TOKEN")
  # Piped from printf, not a here-string: bash can put a here-string in a
  # temporary file. If `ant` should miss a piped body it stops ("Required
  # flag") and sends nothing, because `auth` is required here.
  if ! CRED_ID=$(printf '%s' "$body" | ant beta:vaults:credentials create \
    --vault-id "$VAULT_ID" \
    --transform id -r); then
    echo "error: the credential was not created." >&2
    echo "If the vault already holds a GitHub credential (409 conflict), find its id:" >&2
    echo "  ant beta:vaults:credentials list --vault-id \"$VAULT_ID\"" >&2
    echo "add a line GITHUB_CRED_ID=<that id> to $ENV_FILE and run this script again." >&2
    exit 1
  fi

  printf 'GITHUB_CRED_ID=%s\n' "$CRED_ID" >> "$ENV_FILE"
  echo "Credential created: $CRED_ID (id saved to $ENV_FILE)"
fi

echo
echo "NOTE: no refresh token configured — this credential will need to be"
echo "rotated manually (re-run this script) when it expires. See the"
echo "'KNOWN GAP' comment at the top of this file."
