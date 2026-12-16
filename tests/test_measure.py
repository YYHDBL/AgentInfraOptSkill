import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/inference-tuning/scripts/measure.py"
sys.path.insert(0, str(SCRIPT.parent))
import measure


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        workspace = ROOT / ".test-work"
        workspace.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=workspace)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def pack(self, name, duration=4, shift=0, missing=False, digest=None, unsent=False):
        path = self.root / name
        path.mkdir()
        second = 10**9
        window = dict(segment_id="R1", origin_ns=0, measure=[second, 3*second],
                      total_with_drain=[second, int(duration*second)])
        rows, slots = [], []
        for i, (start, end, n) in enumerate([(0,1.5,10),(1,2,20),(2,duration,40)]):
            h = hashlib.sha256(str(i).encode()).hexdigest()
            phase = "measure" if i else "warmup"
            slots.append(dict(sample_id=i, phase=phase, logical_payload_sha256=h,
                              arrival_ns=start*second))
            arrival = start*second + (shift if i==2 else 0)
            rows.append(dict(sample_id=i, phase=phase, segment_id="R1", status="ok",
                             business_arrival_ns=arrival, end_ns=int(end*second),
                             http_send_ns=arrival, logical_payload_sha256=h,
                             payload_sha256=digest or h, completion_tokens_actual=n))
        (path/"workload.json").write_text(json.dumps({"rounds":{"1":slots}}))
        (path/"windows.jsonl").write_text(json.dumps(window))
        if missing:
            rows.pop()
        if unsent:
            rows[-1].update(status="not_sent",http_send_ns=None,payload_sha256=None,
                            completion_tokens_actual=None)
        (path/"requests.jsonl").write_text("\n".join(map(json.dumps, rows)))
        return path

    def test_window_and_drain(self):
        stats = measure.load_run(self.pack("a"))[0]["segments"]["R1"]
        self.assertEqual(stats["output_tok_s"],20)
        self.assertEqual(stats["window_output_tok_s"],15)
        self.assertEqual(stats["warmup"],1)
        self.assertEqual(stats["drain_s"],1)
        self.assertEqual(stats["ok"],2)

    def test_comparable(self):
        result = measure.compare(measure.load_run(self.pack("a")),measure.load_run(self.pack("b",5)))
        self.assertEqual(result["comparison_blockers"],[])
        self.assertEqual(result["change_pct"]["output_tok_s"],-25)

    def test_changed_payload_or_schedule_or_missing_row(self):
        a = measure.load_run(self.pack("a"))
        for name, kw in [("delay",dict(shift=10)),("lost",dict(missing=True)),("body",dict(digest="f"*64))]:
            result = measure.compare(a,measure.load_run(self.pack(name,**kw)))
            self.assertTrue(result["comparison_blockers"])
            self.assertNotIn("change_pct",result)

    def test_missing_is_not_zero(self):
        rows = [measure.normalize(dict(status="ok",completion_tokens=1,tpot_ms=0)),
                measure.normalize(dict(status="timeout",sent=True))]
        s = measure.summarize(rows,4,100)
        self.assertEqual(s["failed_or_unsent"],1)
        self.assertEqual(s["tpot_ms"]["n"],0)
        for k in ("cache_fraction","sent","qualified_s"):
            self.assertIsNone(s[k])

    def test_unsent_request_blocks_comparison(self):
        result = measure.compare(measure.load_run(self.pack("a")),measure.load_run(self.pack("b",unsent=True)))
        self.assertNotIn("change_pct",result)
        stats = result["candidate"]["segments"]["R1"]
        self.assertEqual((stats["observed"],stats["sent"],stats["failed_or_unsent"]),(2,1,1))

    def test_overlapping_or_invalid_clocks(self):
        with self.assertRaisesRegex(ValueError,"invalid replay window"):
            measure.load_run(self.pack("short",duration=2.5))
        with self.assertRaisesRegex(ValueError,"positive duration"):
            measure.load_run(self.pack("zero",duration=1))

    def test_plain_cli(self):
        path = self.root/"one.jsonl"
        path.write_text(json.dumps(dict(status="ok",sent=True,e2e_ms=120,ttft_ms=20,
                                        completion_tokens=6,quality_ok=True))+"\n"+
                        json.dumps(dict(status="not_sent",sent=False)))
        out = subprocess.check_output([sys.executable,"-B",str(SCRIPT),str(path),
                                       "--seconds","2","--slo-ms","150"])
        s = json.loads(out)["segments"]["R1"]
        self.assertEqual(s["tpot_ms"]["p50"],20)
        self.assertEqual((s["observed"],s["sent"],s["qualified_s"]),(2,1,.5))

    def test_corrupt_success(self):
        for bad in ({"sse_complete":False},{"e2e_ms":5,"ttft_ms":6},{"completion_tokens":-1},
                    {"sent":False},{"prompt_tokens":2,"cached_tokens":3}):
            with self.assertRaises(ValueError):
                measure.normalize({"status":"ok", **bad})


if __name__ == "__main__":
    unittest.main()
