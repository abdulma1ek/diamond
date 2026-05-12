# Diamond Agent Operating Notes

## Repository
- Canonical GitHub remote: `https://github.com/abdulma1ek/diamond`.
- Work on `main` unless the user asks for a branch.
- Commit meaningful checkpoints regularly after tests pass. Prefer focused commits that separate runtime code, dashboard/UI, docs, and generated logs.
- Before committing, verify `git config user.email` is a GitHub-verified email or the account's GitHub `noreply` email so commits count toward profile contributions. Do not commit with machine-local emails such as `*@*.local`.
- At end of day, merge the working branch back into `main` and push `main` to GitHub. If already on `main`, verify `main` matches `origin/main`.
- Do not commit `.env` or other secrets.
- Runtime log files can change during paper sessions. Do not stage logs unless the user explicitly asks for a captured run artifact.

## Verification
- Before code commits, run:
  - `uv run ruff check .`
  - `uv run pyright src dashboard.py run_paper.py`
  - `uv run pytest tests/ -q`
- For dashboard changes, start or reuse Streamlit and verify `http://localhost:8501` visually.
- For live data changes, run a short paper smoke session before starting a long unattended run.

## Daily Progress Notes
- Keep day-by-day notes under `progress/YYYY-MM-DD.md`.
- Update the current day note as work happens, not only at shutdown.
- Each daily note should include completed work, verification run, current live-session status, known issues, and next steps.
- When the user says the day is done, finalize that day's note so the next session can resume from it.

## Current Focus
- Diamond is a five-minute BTC Polymarket paper/live trading system.
- The immediate workflow is dashboard observability, paper-session validation, then strategy refinement from measured paper results.
- Heartbeat staleness should be treated as a temporary trading pause that recovers on fresh Binance ticks; daily drawdown remains the sticky hard halt.
