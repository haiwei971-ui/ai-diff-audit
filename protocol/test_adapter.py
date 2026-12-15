import json, pathlib, subprocess, sys, unittest
from adapter import convert, REGISTRY
ROOT=pathlib.Path(__file__).resolve().parents[1]
class Protocol(unittest.TestCase):
    def test_registry(self):
        ids=[r["id"] for r in REGISTRY]
        self.assertEqual(len(ids),len(set(ids)))
        schema=json.loads((ROOT/"protocol/report.schema.json").read_text())
        self.assertEqual(set(ids),set(schema["properties"]["findings"]["items"]["properties"]["rule_id"]["enum"]))
    def test_audit(self):
        f=dict(rule="ERROR_MASKING",severity="CRITICAL",file="x.sh",line=1,message="secret text",snippet="secret text")
        r=convert("ai-diff-audit",1,json.dumps(dict(findings=[f])))
        self.assertEqual(r["status"],"findings")
        self.assertEqual(r["findings"][0]["rule_id"],"HV.ERROR_MASKING")
        self.assertNotIn("secret text",json.dumps(r))
        self.assertEqual(convert("ai-diff-audit",0,'{"findings":[]}')["status"],"clean")
        self.assertEqual(convert("ai-diff-audit",2,"")["status"],"error")
        f["rule"]="UNKNOWN"
        self.assertEqual(convert("ai-diff-audit",1,json.dumps(dict(findings=[f])))["status"],"error")
    def test_guards(self):
        self.assertEqual(convert("ai-verify-guards",1,"[FAIL] x:1: Self-comparison tautology","py-test")["findings"][0]["rule_id"],"HV.TAUTOLOGICAL_TEST_ASSERT")
        self.assertEqual(convert("ai-verify-guards",1,"[FAIL] unknown","py-test")["status"],"error")
        self.assertEqual(convert("ai-verify-guards",1,"[FAIL] Strict pipeline failed","run-strict")["status"],"error")
        self.assertEqual(convert("ai-verify-guards",0,"[PASS] clean","py-test")["status"],"clean")
if __name__=="__main__": unittest.main()
