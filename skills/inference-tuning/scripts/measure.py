"""Offline, read-only comparison of single runs and eval_ab result packs."""
import argparse
import hashlib
import json
import math
import statistics
from collections import Counter
from pathlib import Path


def lines(path):
    rows = []
    with path.open(encoding="utf-8") as stream:
        for i, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"{path.name} line {i} must be a JSON object")
            rows.append(row)
    if not rows:
        raise ValueError(f"empty input: {path.name}")
    return rows


def number(x, field, integer=False):
    if (type(x) not in (int, float) or not math.isfinite(x) or x < 0
            or (integer and type(x) is not int)):
        raise ValueError(f"invalid {field}")
    return x


def percentiles(values):
    a = sorted(v for v in values if v is not None)
    out = {"n": len(a)}
    for p in (50, 90, 95, 99):
        x = (len(a)-1)*p/100
        i = int(x)
        out[f"p{p}"] = (a[i] + (a[math.ceil(x)]-a[i])*(x-i)) if a else None
    return out


def normalize(row):
    r = dict(row)
    if not isinstance(r.get("status"), str) or not r["status"]:
        raise ValueError("missing status")
    phase = r.setdefault("phase", "measure")
    if phase not in ("warmup", "measure"):
        raise ValueError("unknown phase")
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens"):
        r[key] = r.get(key + "_actual", r.get(key))
        if r[key] is not None:
            number(r[key], key, integer=True)
    for key in ("ttft_ms", "e2e_ms", "tpot_ms", "service_ttft_ms"):
        if r.get(key) is not None:
            number(r[key], key)
    if "http_send_ns" in r:
        r["sent"] = r["http_send_ns"] is not None
        if r["sent"]:
            number(r["http_send_ns"], "http_send_ns", True)
    elif "sent" in r and type(r["sent"]) is not bool:
        raise ValueError("sent must be boolean")
    if r.get("sent") is False and r.get("payload_sha256"):
        raise ValueError("unsent row includes a sent payload digest")
    if r["status"] == "ok":
        if r.get("sent") is False or r.get("sse_complete") is False or r.get("sse_done_seen") is False:
            raise ValueError("success contradicts delivery metadata")
        if r["cached_tokens"] is not None and r["prompt_tokens"] is not None and r["cached_tokens"] > r["prompt_tokens"]:
            raise ValueError("cached_tokens exceeds prompt_tokens")
        if r.get("ttft_ms") is not None and r.get("e2e_ms") is not None:
            span = r["e2e_ms"] - r["ttft_ms"]
            if span < 0:
                raise ValueError("ttft exceeds total latency")
            n = r["completion_tokens"]
            if n is not None:
                r["tpot_ms"] = span/(n-1) if n > 1 else None
        if r["completion_tokens"] in (0, 1):
            r["tpot_ms"] = None
    return r


def total(rows, key):
    values = [r[key] for r in rows]
    return sum(values) if values and None not in values else None


def summarize(rows, seconds=None, slo=None):
    ok = [r for r in rows if r["status"] == "ok"]
    sent = [r.get("sent") for r in rows]
    output = total(ok, "completion_tokens")
    inputs = total(ok, "prompt_tokens")
    cached = total(ok, "cached_tokens")
    stats = {
        "observed": len(rows), "sent": sum(sent) if None not in sent else None,
        "ok": len(ok), "failed_or_unsent": len(rows)-len(ok),
        "status": dict(Counter(r["status"] for r in rows)),
        "finish": dict(Counter(r.get("finish_reason") or "unknown" for r in ok)),
        "input_tokens": inputs, "output_tokens": output,
        "cache_fraction": cached/inputs if inputs and cached is not None else None,
        "seconds_with_drain": seconds,
        "ok_requests_s": len(ok)/seconds if seconds else None,
        "output_tok_s": output/seconds if seconds and output is not None else None,
    }
    for key in ("ttft_ms", "service_ttft_ms", "tpot_ms", "e2e_ms", "completion_tokens"):
        stats[key] = percentiles(r.get(key) for r in ok)
    if slo is not None:
        valid = [r for r in ok if r.get("e2e_ms") is not None and r.get("quality_ok") is True]
        passed = sum(r["e2e_ms"] <= slo for r in valid)
        missing = sum(type(r.get("quality_ok")) is not bool or r.get("e2e_ms") is None for r in ok)
        stats.update(quality_or_latency_missing=missing, qualified=passed if not missing else None,
                     qualified_s=passed/seconds if seconds and not missing else None)
    return stats


def load_run(path, duration=None, slo=None):
    pack = path.is_dir()
    if duration is not None and (pack or number(duration, "duration") == 0):
        raise ValueError("use a positive duration only for plain JSONL")
    if slo is not None:
        number(slo, "slo")
    rows = [normalize(r) for r in lines(path/"requests.jsonl" if pack else path)]
    segments = {}
    for row in rows:
        segments.setdefault(str(row.get("segment_id", "R1")), []).append(row)
    if not pack and len(segments) != 1:
        raise ValueError("multi-round input requires windows.jsonl in a pack")
    windows = {}
    plan = None
    expected = {}
    if pack:
        for window in lines(path/"windows.jsonl"):
            key = str(window["segment_id"])
            if key in windows:
                raise ValueError("duplicate segment window")
            windows[key] = window
        if windows.keys() != segments.keys():
            raise ValueError("request/window segment mismatch")
        if (path/"workload.json").is_file():
            raw = (path/"workload.json").read_bytes()
            plan = hashlib.sha256(raw).hexdigest()
            workload = json.loads(raw)
            if not isinstance(workload, dict) or not workload:
                raise ValueError("empty or invalid workload")
            rounds = workload.get("rounds", {})
            if not isinstance(rounds, dict):
                raise ValueError("rounds must be an object")
            for index, slots in rounds.items():
                for slot in slots:
                    identity = ("R"+str(index), str(slot["sample_id"]))
                    if identity in expected:
                        raise ValueError("duplicate sample in plan")
                    expected[identity] = slot
    signature = []
    seen = set()
    problems = set()
    reports = {}
    for name, group in sorted(segments.items()):
        measured = [r for r in group if r["phase"] == "measure"]
        if not measured:
            raise ValueError("no measured requests")
        seconds = duration
        window = windows.get(name, {})
        if pack:
            start, end = window["total_with_drain"]
            seconds = (number(end, "end", True)-number(start, "start", True))/1e9
            if seconds <= 0:
                raise ValueError("window must have positive duration")
            for r in group:
                arrival = number(r["business_arrival_ns"], "business_arrival_ns", True)
                finish = number(r["end_ns"], "end_ns", True)
                if not arrival <= finish <= end or (r["phase"] == "measure" and arrival < start):
                    raise ValueError("measured request outside drain window")
                stamps = [arrival, r.get("http_send_ns"), r.get("first_effective_ns"), finish]
                stamps = [number(t,"timestamp",True) for t in stamps if t is not None]
                if stamps != sorted(stamps):
                    raise ValueError("non-monotonic request timestamps")
            if "measure" in window:
                left, right = (number(t, "measure", True) for t in window["measure"])
                origin = number(window["origin_ns"], "origin_ns", True)
                if origin > left or left != start or not left < right <= end:
                    raise ValueError("invalid replay window")
                if any((r["phase"]=="measure") != (left <= r["business_arrival_ns"] < right) for r in group):
                    raise ValueError("phase mismatch")
                signature.append((name, "", "window", "", left-window["origin_ns"], right-left))
        for r in group:
            sample = r.get("sample_id")
            digest = r.get("logical_payload_sha256") or r.get("payload_sha256")
            if sample is None or not str(sample) or not isinstance(digest, str) or len(digest) != 64 or any(
                    ch not in "0123456789abcdef" for ch in digest):
                problems.add("missing request identity or payload digest")
            elif (name, str(sample)) in seen:
                raise ValueError("duplicate sample_id within segment")
            seen.add((name, str(sample)))
            if r.get("payload_sha256") and digest != r["payload_sha256"]:
                problems.add("sent payload differs from plan")
            if r.get("sent") and not r.get("payload_sha256"):
                problems.add("missing sent payload digest")
            if pack and "sent" not in r:
                problems.add("missing dispatch status")
            if r.get("sent") is False:
                problems.add("unsent requests")
            offset = r.get("arrival_ns")
            if "origin_ns" in window:
                offset = r["business_arrival_ns"] - window["origin_ns"]
            slot = expected.get((name, str(sample)))
            if slot and (r["phase"] != slot["phase"] or digest != slot["logical_payload_sha256"]
                         or ("origin_ns" in window and offset != slot["arrival_ns"])):
                problems.add("record differs from frozen plan")
            signature.append((name, str(sample), r["phase"], digest, offset, r.get("sub_stream")))
        stats = summarize(measured, seconds, slo)
        if stats["failed_or_unsent"]:
            problems.add("failures or unsent requests affect the comparison")
        stats["warmup"] = len(group)-len(measured)
        if "measure" in window:
            stats["drain_s"] = (end-right)/1e9
            stats["window_s"] = (right-left)/1e9
            done = [r for r in group if left <= r["end_ns"] < right and r["status"] == "ok"]
            tokens = total(done, "completion_tokens")
            stats["completed_in_window"] = len(done)
            stats["window_output_tok_s"] = tokens/stats["window_s"] if tokens is not None else None
        labels = {str(r.get("sub_stream") or "other") for r in measured}
        if len(labels) > 1:
            stats["slices"] = {
                label: summarize([r for r in measured if str(r.get("sub_stream") or "other")==label], slo=slo)
                for label in sorted(labels)
            }
        reports[name] = stats
    if not plan:
        problems.add("no frozen workload file")
    elif not expected:
        problems.add("missing frozen sample list")
    elif seen != set(expected):
        problems.add("incomplete or unexpected sample set")
    medians = {}
    for key in ("output_tok_s", "ok_requests_s", "qualified_s", "ttft_ms.p95", "tpot_ms.p90", "e2e_ms.p95"):
        values = []
        for report in reports.values():
            metric, _, quantile = key.partition(".")
            value = report.get(metric)
            values.append(value[quantile] if quantile else value)
        if None not in values:
            medians[key] = statistics.median(values)
    summary = {"segments": reports, "median_across_segments": medians,
               "workload_sha256": plan, "evidence_gaps": sorted(problems)}
    return summary, (plan, sorted(signature, key=lambda x: x[:2])), problems


def compare(a, b):
    reasons = a[2] | b[2]
    if a[1][0] != b[1][0]:
        reasons.add("different workload files")
    if a[1][1] != b[1][1]:
        reasons.add("request identities, phases, payloads, slices or arrival offsets differ")
    output = {"baseline": a[0], "candidate": b[0], "comparison_blockers": sorted(reasons)}
    if not reasons:
        before, after = [r[0]["median_across_segments"] for r in (a,b)]
        output["change_pct"] = {key: (after[key]/val-1)*100 for key,val in before.items()
                                if val > 0 and key in after}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--seconds", type=float, help="measured wall time including drain, plain JSONL only")
    parser.add_argument("--candidate-seconds", type=float)
    parser.add_argument("--slo-ms", type=float, help="e2e deadline; requires quality_ok for goodput")
    args = parser.parse_args()
    if not args.candidate and args.candidate_seconds is not None:
        parser.error("--candidate-seconds requires a candidate")
    try:
        a = load_run(args.baseline, args.seconds, args.slo_ms)
        if args.candidate:
            result = compare(a, load_run(args.candidate, args.candidate_seconds, args.slo_ms))
        else:
            result = a[0]
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    except (KeyError, ValueError, TypeError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
