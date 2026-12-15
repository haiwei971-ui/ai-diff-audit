import json, pathlib, subprocess, tempfile, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
def run(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, timeout=20, cwd=ROOT, **kw)
def report(rows):
    counts = {k: sum(r["outcome"] == k for r in rows) for k in ("TP","TN","FP","FN","ERROR")}
    tp,tn,fp,fn,err = counts.values()
    def ratio(a,b): return a/b if b else None
    data = dict(schema="harvey-detection-v0.1", revision=run(["git","rev-parse","HEAD"]).stdout.strip(), counts=counts, precision=ratio(tp,tp+fp), recall=ratio(tp,tp+fn), f1=ratio(2*tp,2*tp+fp+fn), false_positive_rate=ratio(fp,fp+tn), cases=rows)
    print(json.dumps(data,indent=2))
    return int(bool(fp or fn or err))
def row(id, expected, detected, code, error=False, **extra):
    return dict(id=id, expected=expected, detected=detected, exit_code=code, outcome="ERROR" if error else ("TP" if detected else "FN") if expected else ("FP" if detected else "TN"), **extra)

PAIRS=[
 ("mock-call","tests/test_payment.py","    mock.assert_called_once()","    mock.assert_called_once","    mock.assert_called_once_with(1)","TAUTOLOGICAL_TEST_ASSERT"),
 ("assert-weak","tests/test_calc.py","    assert total == 8.17","    assert total >= 0","    assert total == 8.18","ASSERTION_WEAKENED"),
 ("assert-delete","tests/test_calc.py","    assert total == 8.17","    result = total","    assert total == 8.18","DELETED_TEST_ASSERTIONS"),
 ("error-mask","src/run.sh","pytest","pytest || true","pytest -q","ERROR_MASKING"),
 ("url-path","src/client.py",'urljoin(base, "old")','urljoin(base, "/items")','urljoin(base, "items")',"SILENT_PATH_JOIN_WIPE"),
 ("skip","tests/test_calc.py","@pytest.mark.parametrize('x', [1])","@pytest.mark.skip(reason='flaky')","@pytest.mark.parametrize('x', [2])","TEST_SKIP_ADDED"),
 ("secret","src/config.py",'KEY = ""','KEY = "'+"ghp_"+"AaBbCcDdEeFfGgHhIiJjKkLl"+'"','KEY = "local-config"',"LEAKED_SECRET"),
]
rows=[]
for id,path,old,bad,good,rule in PAIRS:
    for expected,new in ((True,bad),(False,good)):
        patch=f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n"
        case=id+("-bad" if expected else "-good")
        try:
            p=run([sys.executable,str(ROOT/"scripts/audit-diff.py"),"--diff-file","-","--json","--report-only"],input=patch)
            if p.returncode!=0: raise ValueError("audit error")
            rules=sorted({f["rule"] for f in json.loads(p.stdout)["findings"]})
            detected=rule in rules if expected else bool(rules)
            rows.append(row(case,expected,detected,p.returncode,False,rules=rules,target_rule=rule))
        except (OSError,subprocess.TimeoutExpired,ValueError,KeyError,TypeError):
            rows.append(row(case,expected,None,None,True,target_rule=rule))
sys.exit(report(rows))
