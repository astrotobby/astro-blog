"""Push a workflow-created commit with bounded retries for concurrent main updates."""

from __future__ import annotations

import argparse
import re
import subprocess
import time


_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _validate_branch(branch: str) -> str:
    value = str(branch or "").strip()
    if (
        not _BRANCH_RE.fullmatch(value)
        or ".." in value
        or "//" in value
        or value.endswith("/")
        or value.endswith(".")
        or value.endswith(".lock")
        or "@{" in value
    ):
        raise ValueError("A valid Git branch name is required.")
    return value


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def push_with_rebase_retry(
    branch: str,
    *,
    attempts: int = 4,
    base_delay_seconds: float = 1.0,
) -> int:
    """Fetch/rebase and retry a normal fast-forward push after concurrent writes.

    This never force-pushes. A fetch or rebase failure stops immediately so that
    conflicts and permission errors remain visible instead of being overwritten.
    Returns the successful push attempt number.
    """
    target = _validate_branch(branch)
    if not isinstance(attempts, int) or not 1 <= attempts <= 10:
        raise ValueError("attempts must be an integer between 1 and 10")
    if base_delay_seconds < 0:
        raise ValueError("base_delay_seconds cannot be negative")

    for attempt in range(1, attempts + 1):
        fetched = _git("fetch", "--no-tags", "origin", target)
        if fetched.returncode:
            raise RuntimeError(
                f"git fetch failed (exit {fetched.returncode}); push was not attempted."
            )

        rebased = _git("rebase", f"origin/{target}")
        if rebased.returncode:
            # Leave the checkout clean and do not try to resolve or discard conflicts.
            _git("rebase", "--abort")
            raise RuntimeError(
                f"git rebase onto origin/{target} failed; conflict was not discarded."
            )

        pushed = _git("push", "origin", f"HEAD:refs/heads/{target}")
        if pushed.returncode == 0:
            print(f"Workflow commit pushed to {target} (attempt {attempt}/{attempts}).")
            return attempt

        if attempt < attempts:
            print(
                f"Push raced with another branch update "
                f"(attempt {attempt}/{attempts}); fetching and rebasing again."
            )
            time.sleep(base_delay_seconds * attempt)

    raise RuntimeError(
        f"git push was rejected after {attempts} bounded attempts; "
        "no force push was attempted."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", required=True, help="Target Git branch.")
    parser.add_argument("--attempts", type=int, default=4, help="Maximum push attempts (1-10).")
    args = parser.parse_args()
    push_with_rebase_retry(args.branch, attempts=args.attempts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
