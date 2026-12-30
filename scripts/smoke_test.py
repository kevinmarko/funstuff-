#!/usr/bin/env python3
"""
Runtime smoke test for the Code Reviewer Managed Agent.

Confirms the agent can reach GitHub (via the vault's MCP credential) and
read a target repo, without running an actual review. Sends the exact
kickoff text documented in code-reviewer.README.md.

Requires:
  - .managed-agents.env (written by `scripts/setup.sh --apply`)
  - GitHub credential added to the vault (`scripts/add_github_credential.sh`)
  - `pip install anthropic`
  - ANTHROPIC_API_KEY set, or `ant auth login` already run

Usage:
  python scripts/smoke_test.py OWNER/REPO
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import anthropic
except ImportError:
    print("error: the 'anthropic' package is required — run: pip install anthropic", file=sys.stderr)
    sys.exit(1)

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".managed-agents.env"


def load_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        print(f"error: {path} not found. Run 'scripts/setup.sh --apply' first.", file=sys.stderr)
        sys.exit(1)
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def kickoff_text(owner_repo: str) -> str:
    # Mirrors the multi-line text block in code-reviewer.README.md exactly
    # (three lines, not one paragraph) so the two stay in sync.
    return (
        f"Confirm you can reach GitHub via the MCP tools and read the repository at {owner_repo}.\n"
        "List the 3 most recent open pull requests with their number and title.\n"
        "Do not start reviewing anything yet — I just want to confirm access."
    )


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/smoke_test.py OWNER/REPO", file=sys.stderr)
        return 1
    owner_repo = sys.argv[1]

    env = load_env_file(ENV_FILE)
    for required in ("AGENT_ID", "AGENT_VERSION", "ENV_ID", "VAULT_ID"):
        if required not in env:
            print(f"error: {required} missing from {ENV_FILE}", file=sys.stderr)
            return 1

    client = anthropic.Anthropic()

    print(f"Creating session (agent={env['AGENT_ID']} v{env['AGENT_VERSION']}, env={env['ENV_ID']}) ...")
    session = client.beta.sessions.create(
        agent={"type": "agent", "id": env["AGENT_ID"], "version": int(env["AGENT_VERSION"])},
        environment_id=env["ENV_ID"],
        vault_ids=[env["VAULT_ID"]],
        title="smoke test",
    )
    print(f"Session: {session.id}")

    got_response = False
    saw_error = False
    final_stop_reason = None
    needs_approval = False
    github_calls: dict[str, str] = {}  # event id -> tool name
    github_ok = 0
    last_tool = None

    # Stream-first: open the stream, then send — sending first risks missing
    # events emitted before the SSE connection is live.
    with client.beta.sessions.events.stream(session_id=session.id) as stream:
        client.beta.sessions.events.send(
            session_id=session.id,
            events=[
                {
                    "type": "user.message",
                    "content": [{"type": "text", "text": kickoff_text(owner_repo)}],
                }
            ],
        )

        for event in stream:
            if event.type == "agent.message":
                for block in event.content:
                    if block.type == "text" and block.text:
                        got_response = True
                        print(block.text, end="", flush=True)
            elif event.type == "agent.mcp_tool_use":
                last_tool = getattr(event, "name", None)
                github_calls[event.id] = last_tool or "?"
            elif event.type == "agent.mcp_tool_result":
                if not getattr(event, "is_error", False):
                    github_ok += 1
            elif event.type == "session.error":
                saw_error = True
                message = event.error.message if event.error else "unknown error"
                print(f"\n[session.error] {message}", file=sys.stderr)
            elif event.type == "session.status_idle":
                # "requires_action" means the session is waiting for THIS
                # script: a tool call needs approval. The smoke test never
                # approves anything, so waiting on would hang for good —
                # stop and say so. Any other idle ends the turn.
                final_stop_reason = event.stop_reason
                if event.stop_reason is not None and event.stop_reason.type == "requires_action":
                    needs_approval = True
                break
            elif event.type == "session.status_terminated":
                break

    print()  # newline after streamed text

    if saw_error:
        print("FAIL: session reported an error.", file=sys.stderr)
        return 1

    if needs_approval:
        tool = f" ({last_tool})" if last_tool else ""
        print(f"FAIL: the agent is waiting for approval of a tool call{tool}.", file=sys.stderr)
        print(
            "  code-reviewer.agent.yaml lets only the named GitHub read tools run without asking.\n"
            "  If the agent was created before that list existed, update it:\n"
            "    ant beta:agents update --agent-id \"$AGENT_ID\" --version N < code-reviewer.agent.yaml\n"
            "  and put the new version in .managed-agents.env. If this tool only reads, add its name to the list.\n"
            f"  The session is left waiting: {session.id}",
            file=sys.stderr,
        )
        return 1

    if not got_response:
        print("FAIL: no agent.message text received before the session went idle.", file=sys.stderr)
        if final_stop_reason is not None:
            print(f"  stop_reason: {final_stop_reason.type}", file=sys.stderr)
        return 1

    # A reply alone proves nothing: "I can't access that repository" is a reply too.
    if github_ok == 0:
        tried = ", ".join(sorted(set(github_calls.values()))) or "none"
        print(f"FAIL: the agent replied, but no GitHub tool call succeeded (tools tried: {tried}).", file=sys.stderr)
        print("  Check the vault's GitHub credential (scripts/add_github_credential.sh) and the repository name.", file=sys.stderr)
        return 1

    print(f"PASS: {github_ok} GitHub tool call(s) succeeded and the agent replied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
