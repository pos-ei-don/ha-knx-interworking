"""run_script: a timeout is reported as ScriptTimeout, a process that exited meanwhile is not an error.

Anlass 2026-12-03: right after a restart the status check of the climate status-text patch exceeded 30 s; the
timeout branch killed a process that had already exited and asyncio raised ProcessLookupError, which marked the
feature as failed. The module has no Home Assistant imports, so it is loaded straight from its file.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = (
    Path(__file__).parent.parent
    / "custom_components/knx_interworking/features/_subprocess.py"
)
_spec = importlib.util.spec_from_file_location("knx_iw_subprocess", _PATH)
assert _spec is not None and _spec.loader is not None
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)


def test_normal_run_returns_output() -> None:
    rc, out = asyncio.run(
        sp.run_script([sys.executable, "-c", "print('applied')"], timeout=10)
    )
    assert (rc, out) == (0, "applied")


def test_timeout_raises_script_timeout() -> None:
    with pytest.raises(sp.ScriptTimeout):
        asyncio.run(
            sp.run_script(
                [sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3
            )
        )


class _ExitedMeanwhile:
    """A process whose first communicate() outlives the timeout and which is gone when kill() comes."""

    returncode = 0

    def __init__(self) -> None:
        self.calls = 0

    async def communicate(self) -> tuple[bytes, None]:
        self.calls += 1
        if self.calls == 1:
            await asyncio.sleep(10)
        return b"applied\n", None

    def kill(self) -> None:
        raise ProcessLookupError

    async def wait(self) -> int:
        return 0


def test_process_exited_before_kill_is_a_timeout_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = _ExitedMeanwhile()

    async def fake_exec(*_args: object, **_kwargs: object) -> _ExitedMeanwhile:
        return proc

    monkeypatch.setattr(sp.asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(sp.ScriptTimeout):
        asyncio.run(sp.run_script(["x"], timeout=0.1))
