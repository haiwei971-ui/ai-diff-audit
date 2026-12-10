"""Verify the README's exact first receipt using the checked-out stable CLI."""

import re
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    cli = Path(sys.argv[1]).resolve()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    quick_start = readme.split("## Quick Start\n", 1)[1].split("\n## ", 1)[0]
    commands = re.findall(r"```bash\n(.*?)\n```", quick_start, re.DOTALL)
    receipts = re.findall(r"```text\n(.*?)\n```", quick_start, re.DOTALL)
    if len(commands) != 1 or len(receipts) != 1:
        raise ValueError("Expected one shell block and one exact receipt in Quick Start")
    shell = commands[0]
    expected_prefix = (
        "git clone --quiet --depth 1 --branch v1.6.2 https://github.com/haiwei971-ui/ai-diff-audit.git\n"
        "python3 ai-diff-audit/scripts/audit-diff.py --diff-file - --report-only <<'PATCH'\n"
    )
    if not shell.startswith(expected_prefix) or not shell.endswith("\nPATCH"):
        raise ValueError("Unexpected Quick Start command or release")
    patch = shell[len(expected_prefix):-len("\nPATCH")]
    version = subprocess.check_output([sys.executable, str(cli), "--version"], text=True).strip()
    if version != "ai-diff-audit 1.6.2":
        raise ValueError(f"Unexpected release under test: {version}")
    with tempfile.TemporaryDirectory() as empty:
        audit = subprocess.run(
            [sys.executable, str(cli), "--diff-file", "-", "--report-only"],
            input=patch + "\n", text=True, capture_output=True, check=True, cwd=empty, timeout=20,
        )
    if audit.stderr or audit.stdout.rstrip("\n") != receipts[0]:
        raise AssertionError("The published release does not reproduce the documented receipt")
    print("Quick Start reproduced the documented v1.6.2 receipt with exit 0.")


if __name__ == "__main__":
    main()
