
# Phase 1 Plan: Infrastructure & Environment

This plan outlines the steps to verify the local environment, install dependencies, and prepare the project for development.

## 1. Environment Verification
- **Python Version:** Check that the active Python version is 3.10+ and matches the `.python-version` file (`3.12`).
  - Command: `python --version`
- **UV Installer:** Confirm that `uv` is installed and available in the path.
  - Command: `uv --version`

## 2. Dependency Installation
- Install the core dependencies using `uv`. This includes `nautilus_trader` with the necessary extras for Binance and Polymarket, and `python-dotenv` for secret management.
  - Command: `uv pip install "nautilus_trader[binance,polymarket]" python-dotenv`

## 3. Scaffolding & Secrets
- **Project Structure:** The required "Three-File Pattern" (`src/strategy.py`, `src/config.py`, `src/run.py`) and the verification test (`tests/verify_env.py`) are already in place. No action is needed.
- **Secrets File:** Create a `.env` file to store API keys and RPC endpoints. It will be ignored by git.
  - Content:
    ```
    # .env - Local secrets for development
    # DO NOT COMMIT THIS FILE
    BINANCE_API_KEY="YOUR_BINANCE_API_KEY"
    BINANCE_API_SECRET="YOUR_BINANCE_API_SECRET"
    POLYGON_RPC_URL="https://polygon-mainnet.g.alchemy.com/v2/YOUR_ALCHEMY_KEY"
    ```

## 4. Core Environment Test
- Execute the existing `tests/verify_env.py` script.
- **Success Criteria:** The script must complete without errors, printing "Environment verification successful". This proves that the `nautilus_trader` library and its Rust core components are correctly installed and linked.
- **Failure:** Any exception indicates a problem with the environment setup that must be resolved before proceeding.
  - Command: `python tests/verify_env.py`