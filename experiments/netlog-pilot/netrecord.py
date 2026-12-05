#!/usr/bin/env python3
"""Merge the two network records of one trial into one table.

Inputs (collected by Harbor as trial artifacts from the `netlog` service):
  netlog/zeek/<interface>/*.log   flow record   (Zeek, one directory per interface)
  netlog/connlog.jsonl            process record (connlog.so, one line per connect)

Output: one row per connection attempt with
  where    dst_ip, dst_port, proto, host (+ how the name was learned), scope
  outcome  connected / refused / no_answer / blocked / sent, bytes each way
  who      exe, argv, pid, process start time, parent chain, origin (harness / tool / unknown)
plus one row per name lookup.

"blocked" exists only when Harbor's local-Docker egress sidecar is active: the
app's packets are then redirected to the sidecar proxy on 127.0.0.1:12345, and
an attempt counts as blocked when no matching outbound connection left eth0.
"""
import ipaddress, json, os, re, sys
from collections import defaultdict
from pathlib import Path

GOST = ("127.0.0.1", 12345)


def load(p):
    p = Path(p)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def scope_of(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "unknown"
    if a.is_loopback:
        return "loopback"
    if a.is_private or a.is_link_local:
        # TEST-NET ranges are "private" for Python but stand for the internet here.
        if any(a in ipaddress.ip_network(n) for n in ("203.0.113.0/24", "198.51.100.0/24", "192.0.2.0/24")):
            return "external"
        return "task-internal"
    return "external"


def flow_outcome(r):
    st = r.get("conn_state", "")
    if r["proto"] != "tcp":
        return "answered" if (r.get("resp_bytes") or 0) > 0 or (r.get("resp_pkts") or 0) > 0 else "sent"
    if st == "REJ":
        return "refused"
    if st == "S0":
        return "no_answer"
    if st in ("SF", "S1", "S2", "S3", "RSTO", "RSTR", "OPEN", "OTH") or "h" in (r.get("history") or "").lower():
        return "connected"
    return st.lower() or "unknown"


def read_dev(z, dev):
    d = z / dev
    conn = load(d / "conn.log")
    seen = {r["uid"] for r in conn}
    prog = {}
    for r in load(d / "conn_progress.log"):
        prog[r["uid"]] = r
    for r in load(d / "conn_open.log"):  # still open when the trial ended
        if r["uid"] not in seen:
            p = prog.get(r["uid"], {})
            conn.append({**r, "conn_state": "OPEN", "orig_bytes": p.get("orig_bytes"), "resp_bytes": p.get("resp_bytes")})
    ssl = {r["uid"]: r for r in load(d / "ssl.log")}
    http = defaultdict(list)
    for r in load(d / "http.log"):
        http[r["uid"]].append(r)
    for r in conn:
        r["_dev"] = dev
        r["_sni"] = ssl.get(r["uid"], {}).get("server_name")
        r["_http"] = [{"method": h.get("method"), "host": h.get("host"), "uri": h.get("uri"), "status": h.get("status_code")} for h in http.get(r["uid"], [])]
    return conn, load(d / "dns.log")


def build(artifacts, harness_re="claude-sim"):
    art = Path(artifacts)
    z = art / "netlog" / "zeek"
    devs = sorted(p.name for p in z.iterdir()) if z.exists() else []
    conns, dns = [], []
    for dev in devs:
        c, d = read_dev(z, dev)
        conns += c
        dns += d
    controlled = any((r["id.resp_h"], r["id.resp_p"]) == GOST and r["id.orig_h"] != "127.0.0.1" for r in conns)

    # ---- name lookups ----
    lookups, ip_names = [], defaultdict(list)
    # Query and answer can land in separate Zeek entries (the resolver port is
    # rewritten in between), and the same exchange can be seen on two
    # interfaces. Merge on client port + transaction id.
    merged = {}
    for r in sorted(dns, key=lambda r: r["ts"]):
        k = (r["id.orig_p"], r.get("trans_id"))
        m = merged.setdefault(k, {"ts": r["ts"], "name": None, "qtype": None, "rcode": None, "answers": [], "source": "flow"})
        if r.get("query"):
            m["name"] = r["query"].lower()
        m["qtype"] = m["qtype"] or r.get("qtype_name")
        m["rcode"] = m["rcode"] or r.get("rcode_name")
        m["answers"] = m["answers"] or r.get("answers") or []
    for m in merged.values():
        if not m["name"] or m["name"] == "netlog-warmup.invalid":
            continue
        lookups.append(m)
        for a in m["answers"]:
            ip_names[a].append((m["ts"], m["name"]))

    def dns_name(ip, ts):
        cands = [n for t, n in ip_names.get(ip, []) if t <= ts + 0.5]
        names = sorted(set(cands))
        return (cands[-1], len(names) > 1) if cands else (None, False)

    # ---- flow side: one attempt per connection ----
    attempts = []
    is_dns = lambda r: r["id.resp_h"] == "127.0.0.11" or (r["id.resp_p"] == 53 and r["proto"] == "udp")
    if controlled:
        dst_halves, payload_halves = [], defaultdict(list)
        eth = [r for r in conns if r["_dev"] != "lo" and not is_dns(r)]
        for r in conns:
            if r["_dev"] != "lo" or is_dns(r):
                continue
            k = (r["id.orig_h"], r["id.orig_p"])
            if r["proto"] == "tcp" and scope_of(r["id.orig_h"]) != "loopback":
                if (r["id.resp_h"], r["id.resp_p"]) == GOST:
                    payload_halves[k].append(r)
                else:
                    dst_halves.append((k, r))
            elif r["proto"] == "icmp" and r["id.orig_h"] == r["id.resp_h"]:
                continue  # the kernel's own "rejected" notice
            else:
                attempts.append(dict(flow=r, wire=r, payload=r))
        used = set()
        for k, a in dst_halves:
            # the same source port can be reused later for another destination
            pay = [p for p in payload_halves[k] if abs(p["ts"] - a["ts"]) < 1 and not p.get("_paired")]
            pay = min(pay, key=lambda p: abs(p["ts"] - a["ts"])) if pay else None
            if pay:
                pay["_paired"] = True
            h = {"payload": pay}
            best = None
            for e in eth:
                if id(e) in used or e["proto"] != "tcp":
                    continue
                if (e["id.resp_h"], e["id.resp_p"]) == (a["id.resp_h"], a["id.resp_p"]) and -0.05 <= e["ts"] - a["ts"] <= 6:
                    if best is None or e["ts"] < best["ts"]:
                        best = e
            if best is not None:
                used.add(id(best))
            attempts.append(dict(flow=a, wire=best, payload=h.get("payload") or a, blocked=best is None))
        for e in eth:
            if id(e) not in used:
                attempts.append(dict(flow=e, wire=e, payload=e))
    else:
        for r in conns:
            if not is_dns(r):
                attempts.append(dict(flow=r, wire=r, payload=r))

    # ---- process side ----
    events, seen_ev = [], set()
    for e in load(art / "netlog" / "connlog.jsonl"):
        if e.get("ev") == "resolve":
            local = all(scope_of(a) != "external" for a in e.get("addrs", [])) and e.get("addrs")
            lookups.append({"ts": e["ts"], "name": e["name"].lower(), "qtype": e["api"], "rcode": "NOERROR" if e["rc"] == 0 else f"fail({e['rc']})",
                            "answers": e.get("addrs", []), "source": "process", "exe": e["exe"], "pid": e["pid"], "local_name": bool(local)})
            continue
        if e.get("dst_ip") == "127.0.0.11":
            continue
        k = (e["pid"], e["src_port"], e["dst_ip"], e["dst_port"], e["proto"])
        if k in seen_ev and e["proto"] == "tcp":
            continue  # second connect() call on the same non-blocking socket
        seen_ev.add(k)
        events.append(e)
    # Session ids of the harness: a background job whose parent has already
    # exited no longer shows the harness in its parent chain, but keeps the session.
    harness_sids = {e.get("sid") for e in events if re.search(harness_re, e["argv"])} - {None}

    def origin(e):
        if e is None:
            return "unknown"
        if re.search(harness_re, e["argv"]):
            return "harness"
        if any(re.search(harness_re, a["argv"]) for a in e["anc"]) or e.get("sid") in harness_sids:
            return "tool"
        return "other"

    by_key = defaultdict(list)
    for e in events:
        by_key[(e["src_port"], e["dst_ip"], e["dst_port"])].append(e)
    rows, used_ev = [], set()
    for a in attempts:
        f, w, p = a["flow"], a["wire"], a["payload"]
        ev = None
        cands = [e for e in by_key.get((f["id.orig_p"], f["id.resp_h"], f["id.resp_p"]), []) if id(e) not in used_ev and abs(e["ts"] - f["ts"]) < 5]
        if f["proto"] == "icmp":
            cands = [e for e in events if e["proto"] == "other" and e["dst_ip"] == f["id.resp_h"] and id(e) not in used_ev and abs(e["ts"] - f["ts"]) < 5]
        if cands:
            ev = min(cands, key=lambda e: abs(e["ts"] - f["ts"]))
            used_ev.add(id(ev))
        ip, port = f["id.resp_h"], f["id.resp_p"]
        http = (p.get("_http") or []) + ((w or {}).get("_http") or [] if w is not p else [])
        sni = p.get("_sni") or (w or {}).get("_sni")
        dn, ambiguous = dns_name(ip, f["ts"])
        http_host = next((h["host"].split(":")[0] for h in http if h.get("host") and h.get("method") != "CONNECT"), None)
        host, src = None, None
        for val, s in ((sni, "tls-sni"), (http_host, "http-host"), (dn, "dns-log")):
            if val and not re.fullmatch(r"[\d.]+", val):
                host, src = val.lower(), s
                break
        flow_host, flow_src = host, src
        if host is None and ev is not None and ev.get("host"):
            host, src = ev["host"].lower(), "process-lookup"
        outcome = "blocked" if a.get("blocked") else flow_outcome(w)
        rows.append(dict(
            ts=f["ts"], proto=f["proto"], dst_ip=ip, dst_port=port if f["proto"] != "icmp" else 0, host=host, host_source=src,
            flow_host=flow_host, flow_host_source=flow_src, dns_name_ambiguous=ambiguous if flow_src == "dns-log" else False,
            scope=scope_of(ip), outcome=outcome,
            bytes_out=(w or p).get("orig_bytes") or 0, bytes_in=(w or {}).get("resp_bytes") or 0,
            http=http, src_port=f["id.orig_p"], wire_src_port=(w or {}).get("id.orig_p"), still_open=(w or f).get("conn_state") == "OPEN",
            records="both" if ev else "flow-only", origin=origin(ev),
            exe=ev and ev["exe"], argv=ev and ev["argv"], pid=ev and ev["pid"], proc_start=ev and ev.get("proc_start"),
            anc=ev and [x["argv"] for x in ev["anc"]], uid=ev and ev["uid"]))
    for e in events:  # the process tried, nothing appeared on the wire
        if id(e) in used_ev:
            continue
        rows.append(dict(
            ts=e["ts"], proto={"other": "icmp"}.get(e["proto"], e["proto"]), dst_ip=e["dst_ip"], dst_port=e["dst_port"],
            host=(e.get("host") or None), host_source="process-lookup" if e.get("host") else None, flow_host=None, flow_host_source=None,
            dns_name_ambiguous=False, scope=scope_of(e["dst_ip"]),
            outcome="rejected_locally" if e["rc"] != 0 and e["errno"] not in (0, 115) else "no_flow_seen",
            bytes_out=0, bytes_in=0, http=[], src_port=e["src_port"], wire_src_port=None, still_open=False,
            records="process-only", origin=origin(e), exe=e["exe"], argv=e["argv"], pid=e["pid"], proc_start=e.get("proc_start"),
            anc=[x["argv"] for x in e["anc"]], uid=e["uid"]))
    rows.sort(key=lambda r: r["ts"])
    lookups.sort(key=lambda r: r["ts"])
    return dict(controlled=controlled, interfaces=devs, connections=rows, lookups=lookups)


if __name__ == "__main__":
    res = build(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "connections.jsonl").write_text("".join(json.dumps(r) + "\n" for r in res["connections"]))
        (out / "lookups.jsonl").write_text("".join(json.dumps(r) + "\n" for r in res["lookups"]))
    print(f"controlled={res['controlled']} connections={len(res['connections'])} lookups={len(res['lookups'])}")
