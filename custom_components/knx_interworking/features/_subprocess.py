"""Run a patch script as a child process — without Home Assistant imports, so it can be tested on its own.

Why this is its own module
--------------------------
On 2026-12-03, right after a Home Assistant restart, the ``--status`` call of the climate status-text patch hit its
30 s limit: Home Assistant was busy starting dozens of integrations, the script itself needs under a second. The
timeout branch then called ``proc.kill()`` on a process that had exited in the meantime, and asyncio raised
``ProcessLookupError``. The feature was marked as failed and stayed so until the next restart.

Two rules follow from that, and both live here:

* A process that finished while we were giving up on it must not raise ``ProcessLookupError``. Its output is not
  trusted either — the cancelled read may already have consumed it — so it is reported as a timeout as well, and the
  caller checks again.
* A timeout is reported as :class:`ScriptTimeout`, not folded into "file missing" or an exception text, so the caller
  can tell "busy, try again" from "the patch does not fit".
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence


class ScriptTimeout(Exception):
    """The script did not finish within the time limit (it was stopped)."""


async def run_script(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """Run ``argv``, return (returncode, stdout+stderr). Raises :class:`ScriptTimeout`."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass  # exited between the timeout and the kill — nothing to stop, nothing trustworthy to read
        else:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)  # reap, but never hang
            except TimeoutError:
                pass  # child is defunct/unreapable — don't block the loop on it
        raise ScriptTimeout(f"script timed out after {timeout:.0f} s") from None
    return proc.returncode or 0, out.decode(errors="replace").strip()
