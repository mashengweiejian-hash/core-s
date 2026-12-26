"""Reduce only paired receipts from the pinned public archives. No new checks."""
import argparse
import csv
import json
import re
import tarfile
from collections import Counter, defaultdict
from pathlib import Path

from baseline import ATTR, HERE, require, sha


def csv_file(dest, columns, rows):
    with dest.open("x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(columns.split())
        writer.writerows(rows)


def call_spans(source, row, targets):
    # Anchors in these exact flat files only. The analyzer already bound each target.
    # These offsets are source references, not proof that the call executed.
    start = sum(map(len, source.splitlines(keepends=True)[:row["line"] - 1]))
    begin = source.index(b"{", start)
    end = source.index(b"\n}", begin)
    lines = source[begin:end].splitlines()
    for dest in targets:
        leaf = dest.rsplit("::", 1)[1]
        call = re.compile(rb"(?<![\w.])" + leaf.encode() + rb"\s*\(")
        sites = []
        for line_no, raw in enumerate(lines, 1 + source.count(b"\n", 0, begin)):
            for m in call.finditer(raw.split(b"//")[0]):
                require(raw[:m.start()].count(b'"') % 2 == 0, "string literal")
                sites.append((dest, line_no, m.start() + 1 + (
                    begin - source.rfind(b"\n", 0, begin) - 1 if line_no == source.count(b"\n", 0, begin) + 1 else 0)))
        require(sites, f"missing source anchor for {dest}")
        yield from sites


def reduce(args):
    ledger, sites, frequencies = [], [], Counter()
    catalog = json.loads((HERE / "pilots.json").read_bytes())
    identity = json.loads((args.output / "identity.json").read_bytes())
    require(identity["inputs"] == sha(HERE / "pilots.json"), "cohort changed")
    for name, meta in catalog["projects"].items():
        archives = args.archives / (name + ".crate")
        require(sha(archives) == meta["archive"], "source drift")
        records = []
        for role in ["release", "dev"]:
            folder = args.output / role / name
            data = json.loads((folder / "check.out").read_bytes())
            require(data.pop("snapshot", None), "no snapshot")
            records.append(data)
        require(records[0] == records[1], "receipt drift")
        doc = records[0]
        rows = {r["symbol"]: r for r in meta["candidates"] if not r["excluded"]}
        roots = doc["roots"]
        require(set(roots) == set(rows), "missing root")
        affected = defaultdict(set)
        for origin in roots:
            if roots[origin]["evidence"] != "unknown":
                continue
            todo = [origin]
            while todo:
                node = todo.pop()
                if origin in affected[node]:
                    continue
                affected[node].add(origin)
                todo.extend(roots[node]["calls"])
        with tarfile.open(archives) as tar:
            for symbol, item in rows.items():
                src = item["file"]
                data = tar.extractfile(name + "/" + src).read()
                annotated = {r["line"] for r in rows.values() if r["file"] == src}
                text = b"".join((ATTR if i in annotated else b"") + line
                                for i, line in enumerate(data.splitlines(keepends=True), 1))
                row = roots[symbol]
                diag = [d for d in doc["diagnostics"]
                        if d["symbol"] == symbol and d["severity"] != "warning"]
                require(row["declared"]["no_panic"] and len(diag) == 1, "M0 diagnostic drift")
                d = diag[0]
                if row["evidence"] == "unknown":
                    require(d["code"] == "UNKNOWN", "missing first reason")
                    frequencies[d["reason"]] += 1
                start = d["span"]["start"]
                require(d["span"]["file"] == src, "foreign span")
                prefix = text[:start].replace(ATTR, b"")
                at = f"{1 + prefix.count(b'\n')}:{len(prefix) - prefix.rfind(b'\n')}"
                ledger.append([name, symbol, src, item["line"], int(item["public"]), "no_panic",
                               row["evidence"], d["code"], d["reason"], at,
                               "|".join(d["secondary"]), "equal"])
                for target, line, col in call_spans(data, item, row["calls"]):
                    hits = sorted(affected[symbol])
                    sites.append([len(hits), name, src, line, col, symbol, target, "|".join(hits)])
    args.tables.mkdir()
    csv_file(args.tables / "roots.csv",
             "archive root file line pub contract evidence code first at secondary dev_v05", ledger)
    csv_file(args.tables / "calls.csv", "n archive file line byte_column caller callee unknown_ancestors",
             sorted(sites, key=lambda s: (-s[0], *s[1:])))
    csv_file(args.tables / "first.csv", "reason unknown_roots",
             sorted(frequencies.items(), key=lambda x: (-x[1], x[0])))
    print(len(ledger), "roots,", sum(frequencies.values()), "unknown,",
          len(sites), "bound call sites,", sum(s[0] > 1 for s in sites), "shared")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("archives", "output", "tables"):
        parser.add_argument("--" + arg, type=Path, required=True)
    reduce(parser.parse_args())
