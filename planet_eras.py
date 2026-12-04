#!/usr/bin/env python3
"""Per-era planet summaries from an archived Wookieepedia vault, using a local Ollama model.

    planet_eras.py prepare VAULT JOBS            # planet notes -> one small job file each
    planet_eras.py work JOBS RESULTS --ollama http://localhost:11434 --model gemma4:e4b \\
                   [--order largest|smallest] [--hours 22:00-08:00] [--sync HOST:DIR]

Several machines can share one job list: give them opposite --order values and let one
of them --sync results with the other (rsync, both ways, every few minutes). A result
file existing is the only "done" marker, so any worker can stop and resume at will.
Standard library only, so it runs on any machine with Python 3.11+.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ERAS = {
    "Canon": [
        "Ancient & Old Republic (before 500 BBY)",
        "High Republic (500-100 BBY)",
        "Fall of the Jedi & Clone Wars (100-19 BBY)",
        "Reign of the Empire (19-5 BBY)",
        "Age of Rebellion (5 BBY-5 ABY)",
        "New Republic (5-28 ABY)",
        "Rise of the First Order (28-35 ABY)",
        "After 35 ABY",
    ],
    "Legends": [
        "Pre-Republic & Old Republic (before 1,000 BBY)",
        "Late Republic & Clone Wars (1,000-19 BBY)",
        "Galactic Empire (19-0 BBY)",
        "Rebellion era (0-5 ABY)",
        "New Republic (5-25 ABY)",
        "New Jedi Order & Yuuzhan Vong War (25-40 ABY)",
        "Legacy era (after 40 ABY)",
    ],
}
SECTIONS = ["History", "Government", "Inhabitants", "Society", "Culture", "Economy",
            "Description", "Geography", "Climate"]
MAX_CHARS = 110_000  # ~28k tokens; fits a 32k context with room for the answer


# ------------------------------------------------------------------ prepare
def clean(md: str) -> str:
    md = re.sub(r"\[\^[^\]]*\]", "", md)                                   # footnote refs
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)|!\[\[[^\]]*\]\]", "", md)          # images
    md = re.sub(r"^> \[!quote\] Image text\n>[^\n]*\n?", "", md, flags=re.M)
    md = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", md)              # links -> text
    md = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", md)
    md = md.replace("\\[", "[").replace("\\]", "]")
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def sections(body: str) -> str:
    out = []
    for name in SECTIONS:
        m = re.search(rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)", body, re.M | re.S)
        if m and m.group(1).strip():
            out.append(f"## {name}\n{m.group(1).strip()}")
    return "\n\n".join(out)


def prepare(vault: Path, jobs: Path, min_chars: int):
    jobs.mkdir(parents=True, exist_ok=True)
    made = skipped = 0
    for note in sorted(vault.glob("*/Planets/*.md")):
        text = note.read_text(encoding="utf-8")
        if "\n---\n" not in text:
            continue
        head, body = text[4:].split("\n---\n", 1)
        cont = re.search(r'^continuity: "([^"]+)"', head, re.M)
        cont = cont.group(1) if cont else note.parts[-3]
        if cont not in ERAS:
            continue
        src = clean(sections(body))
        if len(src) < min_chars:
            skipped += 1
            continue
        job = {"id": f"{cont}--{note.stem}", "title": note.stem.removesuffix(" - Legends"),
               "continuity": cont, "note": str(note.relative_to(vault)), "chars": len(src),
               "text": src[:MAX_CHARS]}
        dest = jobs / f"{job['id']}.json"
        new = json.dumps(job, ensure_ascii=False)
        if not dest.exists() or dest.read_text(encoding="utf-8") != new:
            dest.write_text(new, encoding="utf-8")
        made += 1
    print(f"{made} jobs in {jobs} ({skipped} planets too short for the model)", file=sys.stderr)


# --------------------------------------------------------------------- work
def schema(cont: str) -> dict:
    s = {"type": "string"}
    names = {"type": "array", "items": s}
    return {"type": "object", "required": ["eras"], "properties": {"eras": {"type": "array",
            "items": {"type": "object",
                      "required": ["era", "ruled_by", "government", "factions", "main_species",
                                   "environment", "economy", "imports", "exports", "key_events"],
                      "properties": {"era": {"type": "string", "enum": ERAS[cont]},
                                     "ruled_by": s, "government": s, "factions": names,
                                     "main_species": names, "environment": s, "economy": s,
                                     "imports": names, "exports": names, "key_events": names}}}}}


def prompt(job: dict) -> str:
    return f"""You are building a quick-reference sheet about the planet {job['title']} \
({job['continuity']} continuity) for a tabletop roleplaying game, using the Wookieepedia text below.

For each era that the text actually covers, describe the planet AS IT WAS IN THAT ERA:
- ruled_by: the power in control (a proper name, e.g. "Galactic Empire", "Hutt Clan").
- government: the local form of government, under 15 words.
- factions: proper names of organisations active there (max 6). Names only, no sentences.
- main_species: names of sentient species living there (max 6), e.g. "Human", "Twi'lek". \
Never planet names.
- environment: terrain, climate, weather and any changes in that era, under 25 words.
- economy: main industries and trade, under 25 words.
- imports / exports: goods, names only.
- key_events: up to 4 events, each under 15 words.

Dates: BBY counts DOWN to 0 (so 32 BBY is before 19 BBY); ABY counts up after it. Put each \
fact in the era its date falls in. The Battle of Yavin is 0 BBY and the Battle of Endor 4 ABY.

Rules: use ONLY facts stated in the text. Use "" or [] when the text says nothing about a field \
for that era; never guess. Leave out eras the text doesn't cover. Eras, in order: {ERAS[job['continuity']]}

---
{job['text']}"""


def has_content(era: dict) -> bool:
    """Small models pad the answer with every era, empty; those carry nothing."""
    return any(v for k, v in era.items() if k != "era")


def ask(url: str, model: str, job: dict, ctx: int) -> dict:
    req = {"model": model, "prompt": prompt(job), "format": schema(job["continuity"]),
           "stream": False, "think": False, "keep_alive": "10m",
           "options": {"num_ctx": ctx, "temperature": 0.1}}
    r = urllib.request.urlopen(urllib.request.Request(
        url.rstrip("/") + "/api/generate", json.dumps(req).encode(),
        {"Content-Type": "application/json"}), timeout=7200)
    res = json.load(r)
    out = json.loads(res["response"])
    filler = re.compile(r"^(unknown|n/?a|none|not (stated|specified|mentioned)|unspecified|\[\s*\]|-)?\.?$", re.I)
    for e in out.get("eras", []):  # small models write "Unknown" where they should leave a blank
        for k, v in list(e.items()):
            if isinstance(v, list):
                e[k] = [x for x in v if x.strip() and not filler.match(x.strip())]
            elif isinstance(v, str) and k != "era" and filler.match(re.sub(r"\s*\(.*\)$", "", v.strip())):
                e[k] = ""
    order = ERAS[job["continuity"]]
    out["eras"] = sorted((e for e in out.get("eras", []) if e.get("era") in order and has_content(e)),
                         key=lambda e: order.index(e["era"]))
    out["meta"] = {"model": model, "prompt_tokens": res.get("prompt_eval_count"),
                   "output_tokens": res.get("eval_count"),
                   "seconds": round(res.get("total_duration", 0) / 1e9, 1),
                   "host": os.uname().nodename, "at": dt.datetime.now().isoformat(timespec="seconds")}
    return out


def in_window(spec: str | None) -> bool:
    if not spec:
        return True
    a, b = [dt.time.fromisoformat(x) for x in spec.split("-")]
    now = dt.datetime.now().time()
    return a <= now < b if a < b else (now >= a or now < b)


def sync_once(results: Path, remote: str, ssh: str | None):
    rsh = ["-e", ssh] if ssh else []
    for src, dst in ((f"{results}/", f"{remote}/"), (f"{remote}/", f"{results}/")):
        try:
            subprocess.run(["rsync", "-a", "--ignore-existing", *rsh, "--include=*.json",
                            "--exclude=*", src, dst], capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            pass


def sync_loop(results: Path, remote: str, ssh: str | None, stop: threading.Event):
    while not stop.is_set():
        sync_once(results, remote, ssh)
        stop.wait(300)


def work(args):
    jobs, results = Path(args.jobs), Path(args.results)
    results.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    if args.sync:
        threading.Thread(target=sync_loop, args=(results, args.sync, args.ssh, stop), daemon=True).start()
    done = 0
    try:
        while True:
            todo = [p for p in jobs.glob("*.json") if not (results / p.name).exists()]
            if not todo:
                if args.sync:
                    sync_once(results, args.sync, args.ssh)
                    todo = [p for p in jobs.glob("*.json") if not (results / p.name).exists()]
                if not todo:
                    print("all jobs done", file=sys.stderr)
                    break
            if not in_window(args.hours):
                print(f"{dt.datetime.now():%H:%M} outside {args.hours}, waiting", file=sys.stderr)
                time.sleep(300)
                continue
            todo.sort(key=lambda p: p.stat().st_size, reverse=args.order == "largest")
            path = todo[0]
            job = json.loads(path.read_text(encoding="utf-8"))
            t = time.time()
            try:
                out = ask(args.ollama, args.model, job, args.ctx)
            except Exception as e:  # leave it for a later pass
                print(f"{job['id']}: {e}", file=sys.stderr)
                time.sleep(30)
                continue
            if (results / path.name).exists():  # the other machine got there first
                continue
            tmp = results / (path.name + ".part")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, results / path.name)
            done += 1
            print(f"{dt.datetime.now():%H:%M} {job['id']}: {len(out['eras'])} eras, "
                  f"{time.time() - t:.0f}s ({len(todo) - 1} left)", file=sys.stderr, flush=True)
    finally:
        stop.set()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("vault", type=Path)
    p.add_argument("jobs", type=Path)
    p.add_argument("--min-chars", type=int, default=2500,
                   help="planets with less text than this skip the model (default 2500)")
    w = sub.add_parser("work")
    w.add_argument("jobs")
    w.add_argument("results")
    w.add_argument("--ollama", default="http://localhost:11434")
    w.add_argument("--model", default="gemma4:e4b")
    w.add_argument("--ctx", type=int, default=32768)
    w.add_argument("--order", choices=["largest", "smallest"], default="largest")
    w.add_argument("--hours", help="only start jobs in this local window, e.g. 22:00-08:00")
    w.add_argument("--sync", help="rsync results both ways with HOST:DIR every 5 minutes")
    w.add_argument("--ssh", help='ssh command for --sync, e.g. "ssh -i ~/.ssh/key"')
    a = ap.parse_args()
    if a.cmd == "prepare":
        prepare(a.vault, a.jobs, a.min_chars)
    else:
        work(a)


if __name__ == "__main__":
    main()
