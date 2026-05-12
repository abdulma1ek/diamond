import subprocess
import sys
from pathlib import Path

from run_paper import _SinglePaperRunLock


def test_single_paper_run_lock_blocks_second_process(tmp_path: Path):
    lock_path = tmp_path / "paper_run.lock"
    first = _SinglePaperRunLock(lock_path)
    first.acquire(run_id="run-a", argv=["run_paper.py"])

    code = (
        "from pathlib import Path\n"
        "from run_paper import _SinglePaperRunLock, PaperRunAlreadyRunning\n"
        f"lock = _SinglePaperRunLock(Path({str(lock_path)!r}))\n"
        "try:\n"
        "    lock.acquire(run_id='run-b', argv=['run_paper.py'])\n"
        "except PaperRunAlreadyRunning as exc:\n"
        "    print(str(exc))\n"
        "    raise SystemExit(7)\n"
        "raise SystemExit(0)\n"
    )

    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        first.release()

    assert result.returncode == 7
    assert "run-a" in result.stdout
    assert "Another paper run is already active" in result.stdout


def test_single_paper_run_lock_can_be_reacquired_after_release(tmp_path: Path):
    lock_path = tmp_path / "paper_run.lock"

    first = _SinglePaperRunLock(lock_path)
    first.acquire(run_id="run-a", argv=["run_paper.py"])
    first.release()

    second = _SinglePaperRunLock(lock_path)
    try:
        second.acquire(run_id="run-b", argv=["run_paper.py"])
        assert "run-b" in lock_path.read_text()
    finally:
        second.release()
