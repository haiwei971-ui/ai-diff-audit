"""Verify candidate wheel, sdist, upgrade, and rollback from isolated environments."""

import argparse
from email import message_from_bytes
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
import venv
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.7.0"
STABLE_VERSION = "1.6.2"
PROTOCOL_FILES = ("__init__.py", "adapter.py", "report.schema.json", "rules.json")
ENV = {
    key: value for key, value in os.environ.items()
    if key not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV") and not key.startswith("PIP_")
}


def run(args, cwd, expected=0, **kwargs):
    result = subprocess.run(
        args, cwd=cwd, env=ENV, text=True, capture_output=True, timeout=120, **kwargs,
    )
    if result.returncode != expected:
        raise RuntimeError(f"{args[0]}: expected exit {expected}, got {result.returncode}\n{result.stderr}")
    return result.stdout


def verify_metadata(raw):
    meta = message_from_bytes(raw)
    assert meta["Name"] == "ai-diff-audit", meta["Name"]
    assert meta["Version"] == VERSION, meta["Version"]
    assert not meta.get_all("Requires-Dist"), "Unexpected runtime dependency"


def verify_archives(wheel, sdist):
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata, = [name for name in names if name.endswith(".dist-info/METADATA")]
        verify_metadata(archive.read(metadata))
        for name in PROTOCOL_FILES:
            assert archive.read(f"ai_diff_audit/protocol/{name}") == (ROOT / "ai_diff_audit/protocol" / name).read_bytes()
        assert "ai_diff_audit/python_checks.py" in names
        assert any(name.endswith("/LICENSE") for name in names)
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
        metadata, = [
            name for name in names
            if len(PurePosixPath(name).parts) == 2 and name.endswith("/PKG-INFO")
        ]
        verify_metadata(archive.extractfile(metadata).read())
        for name in PROTOCOL_FILES:
            member, = [n for n in names if n.endswith(f"/ai_diff_audit/protocol/{name}")]
            assert archive.extractfile(member).read() == (ROOT / "ai_diff_audit/protocol" / name).read_bytes()
        assert any(name.endswith("/ai_diff_audit/python_checks.py") for name in names)
        assert any(name.endswith("/LICENSE") for name in names)


def environment(cwd):
    target = cwd / "venv"
    venv.EnvBuilder(with_pip=True).create(target)
    if os.name == "nt":
        return target / "Scripts/python.exe", target / "Scripts/ai-diff-audit.exe"
    return target / "bin/python", target / "bin/ai-diff-audit"


def install(python, artifact, wheelhouse, cwd, *, replace=False):
    args = [
        str(python), "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
        "--no-index", "--no-deps", "--find-links", str(wheelhouse),
    ]
    if replace:
        args.append("--force-reinstall")
    run([*args, str(artifact)], cwd)


def report(cli, cwd, patch, *args, expected=0):
    return json.loads(
        run([str(cli), "--diff-file", "-", "--json", *args], cwd, expected, input=patch)
    )["summary"]


def verify_install(python, cli, cwd, patches, *, candidate):
    version_line = f"ai-diff-audit {VERSION if candidate else STABLE_VERSION}"
    assert run([str(cli), "--version"], cwd).strip() == version_line
    assert run([str(python), "-m", "ai_diff_audit", "--version"], cwd).strip() == version_line
    assert "--staged" in run([str(cli), "--help"], cwd)
    clean = report(cli, cwd, patches["updated-exact-expectation"])
    assert clean["verdict"] == "PASS", clean
    if not candidate:
        assert "gate" not in clean, "Expected the published baseline receipt"
        return

    assert clean["gate"]["status"] == "ALLOWED", clean
    weakened = patches["weaker-quantity-bound"]
    blocked = report(cli, cwd, weakened, expected=1)
    assert blocked["verdict"] == "FAIL" and blocked["gate"]["status"] == "BLOCKED", blocked
    advisory = report(cli, cwd, weakened, "--report-only")
    assert advisory["verdict"] == "FAIL" and advisory["gate"]["status"] == "NOT_ENFORCED", advisory
    adapter = [str(python), "-m", "ai_diff_audit.protocol.adapter", "ai-diff-audit"]
    for case, rule in (
        ("assertion-moved-to-called-helper", "ASSERTION_MOVED"),
        ("early-return-before-assertion", "TEST_ASSERTION_BYPASSED"),
    ):
        receipt = run([str(cli), "--diff-file", "-", "--json", "--report-only"], cwd, input=patches[case])
        converted = json.loads(run([*adapter, "--exit-code", "0"], cwd, input=receipt))
        assert converted["status"] == "findings", converted
        assert any(row["rule_id"] == f"HV.{rule}" for row in converted["findings"]), converted
    unknown = '{"findings":[{"rule":"UNKNOWN","severity":"WARNING","file":"test.py","line":1}]}'
    converted = json.loads(run([*adapter, "--exit-code", "0"], cwd, expected=2, input=unknown))
    assert converted["status"] == "error", converted
    malformed = "--- a/tests/x.py\n+++ b/tests/x.py\n"
    assert run([str(cli), "--diff-file", "-", "--json"], cwd, expected=2, input=malformed) == ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--stable-source", type=Path, required=True)
    args = parser.parse_args()
    wheelhouse, stable = args.wheelhouse.resolve(), args.stable_source.resolve()
    source = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([^"]+)"$', source, re.MULTILINE)[1] == VERSION
    assert run([sys.executable, str(ROOT / "scripts/audit-diff.py"), "--version"], ROOT).strip() == f"ai-diff-audit {VERSION}"
    wheel, = (ROOT / "dist").glob("*.whl")
    sdist, = (ROOT / "dist").glob("*.tar.gz")
    verify_archives(wheel, sdist)
    fixtures = json.loads((ROOT / "benchmarks/review_cases.json").read_text(encoding="utf-8"))
    patches = {case["id"]: "\n".join(case["patch"]) + "\n" for case in fixtures["cases"]}

    for artifact in (wheel, sdist):
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            python, cli = environment(cwd)
            install(python, artifact, wheelhouse, cwd)
            verify_install(python, cli, cwd, patches, candidate=True)
            print(f"PASS fresh install: {artifact.name}")

    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory)
        python, cli = environment(cwd)
        install(python, stable, wheelhouse, cwd)
        verify_install(python, cli, cwd, patches, candidate=False)
        install(python, wheel, wheelhouse, cwd, replace=True)
        verify_install(python, cli, cwd, patches, candidate=True)
        print("PASS upgrade from v1.6.2: candidate gate receipts are active")
        install(python, stable, wheelhouse, cwd, replace=True)
        verify_install(python, cli, cwd, patches, candidate=False)
        print("PASS rollback: stable v1.6.2 receipt restored")


if __name__ == "__main__":
    main()
