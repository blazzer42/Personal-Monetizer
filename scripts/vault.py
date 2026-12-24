"""Open or seal the GitHub Pages bundle with STUDIO_CODE (see src/utils/vault.py).

    python scripts/vault.py open _pages_prev    # before a run: put the readable files back
    python scripts/vault.py seal _site          # after the build: leave only encrypted files
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils import vault


def _output(sealed: bool) -> None:
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"sealed={'true' if sealed else 'false'}\n")


def open_command(site: Path) -> None:
    codes = vault.codes_from_env()
    if codes:
        vault.check_strength(codes[0])  # refuse a weak code before any paid work is done
    vault.HEADER_FILE.unlink(missing_ok=True)
    if vault.is_sealed(site):
        header = vault.open_site(site, codes)
        vault.HEADER_FILE.parent.mkdir(parents=True, exist_ok=True)
        vault.HEADER_FILE.write_bytes(header)
        print("Published data decrypted for this run.")


def seal_command(site: Path) -> None:
    codes = vault.codes_from_env()
    header = vault.HEADER_FILE.read_bytes() if vault.HEADER_FILE.is_file() else None
    if not codes:
        if header:
            raise vault.VaultError("The site was encrypted and STUDIO_CODE is missing: nothing is published.")
        print("::warning::STUDIO_CODE is not set: drafts and charts are published readable by anyone.")
        _output(False)
        return
    if header and len(codes) > 1:
        header = None  # the code is being changed: start again from a new salt
    vault.seal_site(site, codes[0], header)
    print("Bundle encrypted.")
    _output(True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["open", "seal"])
    parser.add_argument("site", type=Path)
    args = parser.parse_args()
    try:
        (open_command if args.command == "open" else seal_command)(args.site)
    except vault.VaultError as exc:
        print(f"::error::{exc}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
