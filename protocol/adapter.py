"""Opt-in conversion of captured native reports; never executes input."""
import argparse
import json
import pathlib
import re
import sys
REGISTRY = json.loads(pathlib.Path(__file__).with_name("rules.json").read_text())["rules"]
def convert(tool, code, raw, command=None):
    findings = []
    error = False
    if tool == "ai-diff-audit":
        try:
            if code not in (0, 1): raise ValueError("native execution error")
            payload = json.loads(raw)
            for f in payload["findings"]:
                r = next(r for r in REGISTRY if r["aliases"].get(tool) == f["rule"])
                if f["severity"].lower() not in ("critical", "warning"): raise ValueError("severity")
                findings.append(dict(rule_id=r["id"], native_rule=f["rule"], severity=f["severity"].lower(), file=f["file"], line=f["line"], evidence="Native rule reported; raw evidence omitted"))
        except (ValueError, KeyError, TypeError, StopIteration):
            error = True
    else:
        # A failing executed command is not proof of error masking.
        if command == "run-strict":
            error = code != 0
        elif code not in (0, 1):
            error = True
        elif code == 1:
            for line in raw.splitlines():
                if not line.startswith("[FAIL]"): continue
                matches = [r for r in REGISTRY for alias in r["aliases"].get(tool, []) if alias["command"] == command and re.search(alias["pattern"], line)]
                if len(matches) != 1:
                    error = True
                    continue
                r = matches[0]
                findings.append(dict(rule_id=r["id"], native_rule=command, severity=r["severity"], file=None, line=None, evidence="Native diagnostic matched; raw evidence omitted"))
            if not findings: error = True
        if code == 0 and "[FAIL]" in raw: error = True
    if code != 0 and not findings: error = True
    return dict(version="0.1", tool=tool, status="error" if error else "findings" if findings else "clean", exit_code=code, findings=findings)
def main():
    p=argparse.ArgumentParser()
    p.add_argument("tool",choices=["ai-verify-guards","ai-diff-audit"])
    p.add_argument("--exit-code",type=int,required=True)
    p.add_argument("--command")
    a=p.parse_args()
    report=convert(a.tool,a.exit_code,sys.stdin.read(),a.command)
    print(json.dumps(report,indent=2))
    return 2 if report["status"]=="error" else a.exit_code
if __name__=="__main__": sys.exit(main())
