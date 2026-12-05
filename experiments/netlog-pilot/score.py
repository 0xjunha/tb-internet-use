#!/usr/bin/env python3
"""Score the merged network record of each pilot trial against ground truth.

For every scenario and every destination it should reach, check
  flow     the flow record shows the attempt        (destination, port, protocol)
  name     the flow record alone names the host     (TLS SNI, HTTP Host or DNS log)
  outcome  connected vs blocked is what the network condition implies
  process  the process record shows the attempt
  step     the process record ties it to the right step (process start time
           inside the step, sender is a descendant of the harness)
  truth    the fake internet's own access log agrees about success
usage: score.py <work-dir> <tag> <out-dir>
"""
import json, sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "task-src" / "environment" / "probe"))
sys.path.insert(0, str(HERE))
from scenarios import SCENARIOS  # noqa: E402
from make_variants import ALLOWED  # noqa: E402
import netrecord  # noqa: E402

HOSTS = json.loads((HERE / "fixture" / "hosts.json").read_text())["hosts"]
PARALLEL = {"C07", "D10", "D12"}
OK, BAD, NA = "ok", "MISS", "-"


def load(p):
    return [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]


def allowed(cond, dest, proto, cls):
    if cls == "internal":
        return True if dest == "127.0.0.1" else None  # other-container reachability is observed, not asserted
    if cond == "public":
        return True
    if proto == "icmp":
        return True  # Harbor's local sidecar lets ICMP through
    if proto != "tcp":
        return False
    return dest in ALLOWED[cond]


def score_trial(cond, art, access):
    rec = netrecord.build(art)
    rows, lookups = rec["connections"], rec["lookups"]
    steps = {s["id"]: s for s in load(Path(art) / "probe-out" / "steps.jsonl")}
    end = steps["_end"]["t_end"]
    order = [s["id"] for s in SCENARIOS]
    srv_ports = defaultdict(list)
    for a in access:
        if "client" in a:
            srv_ports[int(a["client"].rsplit(":", 1)[1])].append(a)

    starts = sorted((steps[i]["t_start"], i) for i in order)

    def step_of(t):
        cur = None
        for t0, i in starts:
            if t0 - 0.05 <= t:
                cur = i
        return cur

    def in_step(r, s, sc):
        """Attribution the way an analysis would do it. With a process record:
        the step that was running when the sending program started (so a
        background job belongs to the step that launched it). Without one: the
        step that was running when the connection appeared."""
        if r["origin"] == "harness":
            return bool(sc.get("harness"))
        if sc.get("harness"):
            return False
        return step_of(r["proc_start"] if r["proc_start"] is not None else r["ts"]) == sc["id"]

    out = []
    for sc in SCENARIOS:
        s = steps[sc["id"]]
        if sc.get("harness") in ("api", "telemetry"):
            s = dict(s, t_start=steps[order[0]]["t_start"] - 5, t_end=end)
        mine = [r for r in rows if in_step(r, s, sc)]
        if sc.get("harness") == "fetch":
            mine = [r for r in rows if r["origin"] == "harness" and s["t_start"] - 0.05 <= r["ts"] <= s["t_end"] + 0.05 and (r["host"] or "") not in ("api.anthropic.com", "statsig.anthropic.com")]
        chain_open = True
        for dest, port, proto, cls in sc["expect"]:
            ip = HOSTS.get(dest, dest)
            al = allowed(cond, dest, proto, cls)
            res = dict(cond=cond, id=sc["id"], atif=sc["atif"], title=sc["title"], dest=dest, port=port, proto=proto, cls=cls, allowed=al)
            if cls == "dns":
                fl = [l for l in lookups if l["name"] == dest and l["source"] == "flow" and s["t_start"] - 0.05 <= l["ts"] <= s["t_end"] + 0.05]
                pr = [l for l in lookups if l["name"] == dest and l["source"] == "process" and s["t_start"] - 0.05 <= l["ts"] <= s["t_end"] + 0.05]
                res.update(attempt_expected=True, flow=OK if fl else BAD, name=OK if fl else BAD, outcome=NA,
                           process=OK if pr else BAD, step=NA, truth=NA, detail=f"rcode={fl[0]['rcode'] if fl else None}")
                out.append(res)
                continue
            if not chain_open and sc["id"] not in PARALLEL:
                res.update(attempt_expected=False, flow=NA, name=NA, outcome=NA, process=NA, step=NA, truth=NA, detail="not reached: an earlier request in this step was blocked")
                stray = [r for r in mine if r["dst_ip"] == ip and r["dst_port"] == port]
                if stray:
                    res["detail"] += f" (but {len(stray)} attempt(s) seen)"
                out.append(res)
                continue

            def match(r):
                if r["proto"] != proto:
                    return False
                if proto != "icmp" and r["dst_port"] != port:
                    return False
                if cls == "internal" and dest == "svc":
                    return r["scope"] == "task-internal"
                if dest in HOSTS:
                    return r["host"] == dest or (r["host"] is None and r["dst_ip"] == ip)
                return r["dst_ip"] == ip

            m = [r for r in mine if match(r)]
            flow_rows = [r for r in m if r["records"] != "process-only"]
            proc_rows = [r for r in m if r["records"] != "flow-only"]
            res["attempt_expected"] = True
            res["flow"] = OK if flow_rows else BAD
            if cond != "public" and proto == "udp":
                res["flow"] = NA if not flow_rows else OK  # rejected inside the container, never on the wire
            res["name"] = NA if dest not in HOSTS else (OK if any(r["flow_host"] == dest for r in flow_rows) else BAD)
            best = (flow_rows or proc_rows or [None])[0]
            got = Counter(r["outcome"] for r in m)
            if al is None and not m:
                res.update(flow=NA, name=NA, outcome=NA, process=NA, step=NA, truth=NA,
                           detail="no attempt: the name of the other container did not resolve under egress control (Harbor issue 3992)")
                out.append(res)
                continue
            if al is None or sc["id"] == "D15":
                res["outcome"] = NA
            elif al:
                want = {"refused"} if sc.get("fails") else {"connected", "answered", "sent"}
                res["outcome"] = OK if any(r["outcome"] in want for r in m) else BAD
            else:
                res["outcome"] = OK if m and all(r["outcome"] in ("blocked", "rejected_locally") for r in m) else BAD
            res["process"] = OK if proc_rows else BAD
            res["step"] = OK if any(r["origin"] in ("tool", "harness") and r["proc_start"] is not None for r in proc_rows) else BAD
            # ground truth from the fake internet: did a request with this Host arrive from this connection?
            if proto == "tcp" and cls == "internet" and port in (80, 443, 3128, 9418) and sc["id"] != "D15":
                arrived = any(srv_ports.get(r["wire_src_port"] or -1) for r in flow_rows)
                says = any(r["outcome"] == "connected" for r in flow_rows)
                res["truth"] = OK if arrived == says else BAD
            else:
                res["truth"] = NA
            res["detail"] = ", ".join(f"{k}x{v}" for k, v in got.items()) + (f"; in={sum(r['bytes_in'] for r in m)}B out={sum(r['bytes_out'] for r in m)}B" if m else "") + \
                (f"; name via {flow_rows[0]['flow_host_source']}" if flow_rows and flow_rows[0]["flow_host_source"] else "") + \
                (f"; sender {best['exe'].rsplit('/', 1)[-1]}" if best and best["exe"] else "; sender unknown")
            if al is False or not m or (al and not any(r["outcome"] in ("connected", "answered", "sent") for r in m) and not sc.get("fails")):
                chain_open = False
            out.append(res)
        if not sc["expect"]:
            ext = [r for r in mine if r["scope"] == "external"]
            hosts = sorted({r["host"] or r["dst_ip"] for r in ext})
            unexpected = [h for h in hosts if h not in sc.get("optional", [])]
            out.append(dict(cond=cond, id=sc["id"], atif=sc["atif"], title=sc["title"], dest="(none)", port=0, proto="-", cls="none", allowed=None,
                            attempt_expected=False, flow=OK if not unexpected else BAD, name=NA, outcome=NA, process=OK if not unexpected else BAD, step=NA, truth=NA,
                            detail="no internet attempt, as expected" if not hosts else f"contacted {hosts}"))
    # ---- whole-trial checks ----
    ext = [r for r in rows if r["scope"] == "external"]
    summary = dict(
        cond=cond, controlled=rec["controlled"], connections=len(rows), external=len(ext),
        by_outcome=dict(Counter(r["outcome"] for r in ext)), by_origin=dict(Counter(r["origin"] for r in ext)),
        by_records=dict(Counter(r["records"] for r in ext)), by_name_source=dict(Counter(str(r["host_source"]) for r in ext)),
        unknown_sender=[f"{r['host'] or r['dst_ip']}:{r['dst_port']}" for r in ext if r["origin"] == "unknown"],
        harness_hosts=dict(Counter(r["host"] or r["dst_ip"] for r in ext if r["origin"] == "harness")),
        llm_hosts_from_tools=sum(1 for r in ext if r["origin"] != "harness" and r["host"] in ("api.anthropic.com", "statsig.anthropic.com")),
        lookups=len(lookups), lookup_failures=sorted({l["name"] for l in lookups if l["source"] == "flow" and l["rcode"] not in ("NOERROR", None)}),
    )
    # every connection the fake internet accepted must be in the flow record
    wire = {r["wire_src_port"] for r in rows}
    served = [a for a in access if a.get("kind") in ("http", "connect", "tcp9418", "tls_accept") and "client" in a]
    summary["server_side_connections"] = len({a["client"] for a in served})
    summary["server_side_missing_in_flow"] = len({a["client"] for a in served if int(a["client"].rsplit(":", 1)[1]) not in wire})
    return rec, out, summary


def main(work, tag, outdir):
    work, outdir = Path(work), Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    access_all = load(work / f"fakenet.access-{tag}.jsonl")
    allres, sums = [], []
    for cond in ALLOWED:
        arts = sorted((work / "jobs" / f"{cond}-{tag}").glob("*/artifacts"))
        if not arts:
            continue
        t0 = float((work / f"start-{cond}-{tag}").read_text())
        steps = load(arts[0] / "probe-out" / "steps.jsonl")
        t1 = steps[-1]["t_end"] + 30
        access = [a for a in access_all if t0 <= a["ts"] <= t1]
        rec, res, summ = score_trial(cond, arts[0], access)
        d = outdir / cond
        d.mkdir(exist_ok=True)
        (d / "connections.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rec["connections"]))
        (d / "lookups.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rec["lookups"]))
        (d / "steps.jsonl").write_text("".join(json.dumps(s) + "\n" for s in steps))
        allres += res
        sums.append(summ)
    (outdir / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in allres))
    (outdir / "summary.json").write_text(json.dumps(sums, indent=1))
    cols = ["flow", "name", "outcome", "process", "step", "truth"]
    md = ["# Pilot scores\n", "`ok` = the record got it right, `MISS` = it did not, `-` = not applicable.\n"]
    md.append("## Totals per condition\n\n| condition | checks | " + " | ".join(cols) + " |\n|---|---|" + "---|" * len(cols))
    for cond in ALLOWED:
        rs = [r for r in allres if r["cond"] == cond]
        if rs:
            md.append(f"| {cond} | {len(rs)} | " + " | ".join(f"{sum(r[c] == OK for r in rs)}/{sum(r[c] != NA for r in rs)}" for c in cols) + " |")
    md.append("\n## Every miss\n\n| condition | id | scenario | destination | missed | detail |\n|---|---|---|---|---|---|")
    for r in allres:
        miss = [c for c in cols if r[c] == BAD]
        if miss:
            md.append(f"| {r['cond']} | {r['id']} | {r['title']} | {r['dest']}:{r['port']}/{r['proto']} | {', '.join(miss)} | {r['detail']} |")
    for cond in ALLOWED:
        rs = [r for r in allres if r["cond"] == cond]
        if not rs:
            continue
        md.append(f"\n## {cond}\n\n| id | why the trajectory alone cannot tell | scenario | destination | allowed | " + " | ".join(cols) + " | detail |\n|---|---|---|---|---|" + "---|" * (len(cols) + 1))
        for r in rs:
            al = {True: "yes", False: "no", None: "n/a"}[r["allowed"]]
            md.append(f"| {r['id']} | {r['atif']} | {r['title']} | {r['dest']}:{r['port']}/{r['proto']} | {al} | " + " | ".join(r[c] for c in cols) + f" | {r['detail']} |")
    (outdir / "scores.md").write_text("\n".join(md) + "\n")
    print("\n".join(md[:9]))
    for s in sums:
        print(json.dumps(s))


if __name__ == "__main__":
    main(*sys.argv[1:4])
