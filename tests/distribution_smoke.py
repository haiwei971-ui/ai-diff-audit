"""Test built distributions outside the checkout, without network installs."""
import email
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import tempfile
import zipfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
def run(args, cwd, expected=0, **kwargs):
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=90, **kwargs)
    if p.returncode != expected:
        raise RuntimeError(f"expected {expected}, got {p.returncode}: {p.stderr}")
    return p.stdout
def main():
    wheel, = (ROOT/"dist").glob("*.whl")
    sdist, = (ROOT/"dist").glob("*.tar.gz")
    with zipfile.ZipFile(wheel) as z:
        names=z.namelist()
        meta=email.message_from_bytes(z.read(next(n for n in names if n.endswith(".dist-info/METADATA"))))
        assert meta["Name"]=="ai-diff-audit"
        assert not meta.get_all("Requires-Dist")
        assert any(n.endswith("/LICENSE") for n in names)
        assert "ai_diff_audit/cli.py" in names
    with tarfile.open(sdist) as t:
        assert any(n.endswith("/LICENSE") for n in t.getnames())
    for name in ("adapter.py", "rules.json", "report.schema.json"):
        expected=(ROOT/"protocol"/name).read_bytes()
        with zipfile.ZipFile(wheel) as z:
            assert z.read("ai_diff_audit/protocol/"+name)==expected
        with tarfile.open(sdist) as t:
            member=next(n for n in t.getnames() if n.endswith("/ai_diff_audit/protocol/"+name))
            assert t.extractfile(member).read()==expected
    for artifact in (wheel, sdist):
        with tempfile.TemporaryDirectory() as d:
            cwd=pathlib.Path(d)
            env=dict(os.environ)
            env.pop("PYTHONPATH",None)
            run([sys.executable,"-m","venv","--system-site-packages",str(cwd/"venv")],cwd,env=env)
            py=cwd/"venv/bin/python"
            cli=cwd/"venv/bin/ai-diff-audit"
            run([str(py),"-m","pip","install","--no-index","--no-deps","--no-build-isolation",str(artifact)],cwd,env=env)
            assert run([str(cli),"--version"],cwd,env=env).strip()=="ai-diff-audit "+meta["Version"]
            assert "--staged" in run([str(cli),"--help"],cwd,env=env)
            clean="--- a/src/x.py\n+++ b/src/x.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
            bad="--- a/src/run.sh\n+++ b/src/run.sh\n@@ -1 +1 @@\n-pytest\n+pytest || true\n"
            for patch,code in ((clean,0),(bad,1)):
                p=cwd/"fixture.diff"
                p.write_text(patch)
                report=json.loads(run([str(cli),"--diff-file",str(p),"--json"],cwd,expected=code,env=env))
                assert bool(report["findings"])==bool(code)
                if code: assert any(f["rule"]=="ERROR_MASKING" for f in report["findings"])
            converted=json.loads(run([str(py),"-m","ai_diff_audit.protocol.adapter","ai-diff-audit","--exit-code","0"],cwd,env=env,input='{"findings":[]}'))
            assert converted["status"]=="clean"
            print("PASS installed protocol adapter and packaged resources")
            print(f"PASS {artifact.name}: installed CLI, version, clean and defect cases")
if __name__=="__main__": main()
