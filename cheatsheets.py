#!/usr/bin/env python3
"""Planet cheatsheets for an archived Wookieepedia vault.

    cheatsheets.py VAULT [--style callouts|tabs] [--min-fields 5]

For each planet note (VAULT/<continuity>/Planets/*.md) this writes
VAULT/Cheatsheets/<continuity>/<planet> (cheatsheet).md: a one-screen summary in the
style of a game's system-info panel, built from the infobox properties (location,
world, people and power, trade), plus the per-era summaries from planet_eras.py
(VAULT/.eras/results) when there are any.

A planet gets a sheet if it has era summaries or at least --min-fields of the main
infobox fields; the rest are too thin to be worth one. Sheets are regenerated
from scratch on every run, so don't edit them by hand: edit the source notes, or
add your own notes alongside. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MAIN = ["region", "sector", "system", "grid_square", "climate", "terrain", "atmosphere",
        "government", "population", "native_species", "imports", "exports", "trade_routes",
        "affiliation"]
# properties copied into the sheet's frontmatter, so Bases can sort and filter on them
COPY = ["region", "sector", "system", "grid_square", "xyz", "trade_routes", "climate",
        "terrain", "government", "native_species", "imports", "exports", "affiliation"]
ERA_FIELDS = [("ruled_by", "Ruled by"), ("government", "Government"), ("factions", "Factions"),
              ("main_species", "Species"), ("environment", "Environment"),
              ("economy", "Economy"), ("imports", "Imports"), ("exports", "Exports")]
GENERATED = "cheatsheets.py"


# ---------------------------------------------------------------- reading
def frontmatter(text: str) -> tuple[dict, str]:
    """The subset of YAML fandom2obsidian writes: scalars and lists of quoted strings."""
    if not text.startswith("---\n") or "\n---\n" not in text:
        return {}, text
    head, body = text[4:].split("\n---\n", 1)
    out: dict = {}
    key = None
    for line in head.splitlines():
        if line.startswith("  - ") and key:
            out.setdefault(key, [])
            if isinstance(out[key], list):
                out[key].append(unquote(line[4:]))
        elif m := re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line):
            key, val = m.groups()
            out[key] = unquote(val) if val else []
    return out, body


def unquote(v: str) -> str:
    v = v.strip()
    if v.startswith('"'):
        try:
            return json.loads(v)
        except ValueError:
            return v.strip('"')
    return v


def as_list(v) -> list[str]:
    return [x for x in (v if isinstance(v, list) else [v] if v else []) if x]


# ---------------------------------------------------------------- writing
def q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def join(v, limit: int = 0) -> str:
    items = as_list(v)
    if limit and len(items) > limit:
        return ", ".join(items[:limit]) + f" and {len(items) - limit} more"
    return ", ".join(items)


def callout(kind: str, title: str, rows: list[tuple[str, str]], fold: str = "") -> list[str]:
    rows = [(k, v) for k, v in rows if v]
    if not rows:
        return []
    return [f"> [!{kind}]{fold} {title}", *[f"> **{k}:** {v}  " for k, v in rows], ""]


class Linker:
    """Wikilink a name the model gave when a note of that name exists in the vault."""

    def __init__(self, vault: Path):
        self.names = {p.stem: p.parent.name for p in vault.rglob("*.md")
                      if not p.parts[len(vault.parts)].startswith(".")}

    def note(self, name: str, cont: str, folder: str | None = None) -> str | None:
        """The vault note a plain name refers to, if any."""
        name = re.sub(r"\s*\(.*?\)\s*", " ", name).strip().strip(".")
        if not name:
            return None
        cands = [name, name[0].upper() + name[1:]]
        if name.endswith("s"):  # "Humans" -> "Human"
            cands += [name[:-1], name[0].upper() + name[1:-1]]
        for cand in cands:
            for c in ([f"{cand} - Legends", cand] if cont == "Legends" else [cand]):
                if c in self.names and (folder is None or self.names[c] == folder):
                    return c
        return None

    def __call__(self, name: str, cont: str) -> str:
        name = name.strip()
        target = self.note(name, cont) if "(" not in name else None
        if target:
            return f"[[{target}|{name}]]" if target != name else f"[[{name}]]"
        return name.replace("[", "\\[").replace("]", "\\]")


def era_block(era: dict, cont: str, link: Linker) -> list[str]:
    lines = []
    for key, label in ERA_FIELDS:
        v = era.get(key)
        if isinstance(v, list):
            v = ", ".join(link(x, cont) for x in v if x.strip())
        if v:
            lines.append(f"**{label}:** {v}  ")
    events = [e for e in era.get("key_events", []) if e.strip()]
    if events:
        lines += ["**Key events:**", *[f"- {e}" for e in events]]
    return lines


def era_has_content(era: dict) -> bool:
    return any((v.strip() not in ("", "[]") if isinstance(v, str) else any(x.strip() for x in v))
               for k, v in era.items() if k != "era")


def sheet(note: Path, fm: dict, eras: list[dict], meta: dict, style: str, link: Linker,
          sheet_name) -> str:
    title = note.stem
    name = fm.get("title") or title
    cont = fm.get("continuity") or note.parts[-3]
    props = [f"planet: {q(f'[[{title}]]')}", f"continuity: {q(cont)}"]
    for k in COPY:
        v = fm.get(k)
        if isinstance(v, list) and v:
            props += [f"{k}:", *[f"  - {q(x)}" for x in v]]
        elif v:
            props.append(f"{k}: {q(v)}")
    # plain note names, so a Base in the sidebar can find "planets with this species/on this route"
    def names(values, folder=None):
        out = []
        for v in values:
            n = re.sub(r"^\[\[|\]\]$", "", v).split("|")[0] if v.startswith("[[") else link.note(v, cont, folder)
            if n and n not in out:
                out.append(n)
        return out
    era = lambda k: [x for e in eras for x in (e.get(k) if isinstance(e.get(k), list) else [e.get(k) or ""]) if x]
    lookups = {
        "native_species_names": names(as_list(fm.get("native_species")), "Species"),
        "species_names": names(as_list(fm.get("native_species")) + as_list(fm.get("other_species"))
                               + era("main_species"), "Species"),
        "place_names": names(as_list(fm.get("region")) + as_list(fm.get("sector")) + as_list(fm.get("system"))),
        "route_names": names(as_list(fm.get("trade_routes"))),
        "ruler_names": names(as_list(fm.get("affiliation")) + era("ruled_by") + era("factions")),
    }
    goods = []
    for g in as_list(fm.get("imports")) + as_list(fm.get("exports")) + era("imports") + era("exports"):
        g = re.sub(r"\s*\(.*?\)", "", g).strip()
        if g and g.lower() not in [x.lower() for x in goods]:
            goods.append(g[0].upper() + g[1:])
    lookups["trade_goods"] = goods
    for k, v in lookups.items():
        if v:
            props += [f"{k}:", *[f"  - {q(x)}" for x in v]]
    props.append(f"eras_covered: {len(eras)}")
    if eras:
        props.append(f"summary_model: {q(meta.get('model', ''))}")
    props += [f"generated_by: {q(GENERATED)}", "tags:", "  - cheatsheet"]

    other = ""
    if cp := fm.get("counterpart"):
        target = re.sub(r"^\[\[|\]\]$", "", cp).split("|")[0]
        other = f" · Other version: [[{sheet_name(target)}|{'Legends' if cont == 'Canon' else 'Canon'} cheatsheet]]"
    moons = as_list(fm.get("moons"))
    out = ["---", *props, "---",
           f"*{cont}* · [[{title}|Full article]]{other}", ""]

    out += callout("abstract", "Location", [
        ("Grid square", fm.get("grid_square", "")),
        ("XYZ", fm.get("xyz", "")),
        ("Region", join(fm.get("region"))),
        ("Sector", join(fm.get("sector"))),
        ("System", join(fm.get("system"))),
        ("Suns", join(fm.get("suns"))),
        ("Orbits", join(fm.get("orbits"))),
        ("Orbital position", fm.get("orbital_position", "")),
        ("Moons", join(moons, 8)),
        ("Trade routes", join(fm.get("trade_routes"))),
        ("Distance from Core", fm.get("distance_from_core", "")),
    ])
    out += callout("note", "World", [
        ("Class", join(fm.get("class"))),
        ("Diameter", fm.get("diameter", "")),
        ("Gravity", fm.get("gravity", "")),
        ("Day / year", " / ".join(x for x in (fm.get("rotation_period", ""), fm.get("orbital_period", "")) if x)),
        ("Atmosphere", join(fm.get("atmosphere"))),
        ("Climate", join(fm.get("climate"))),
        ("Terrain", join(fm.get("terrain"))),
        ("Surface water", fm.get("surface_water", "")),
        ("Fauna", join(fm.get("fauna"), 8)),
        ("Flora", join(fm.get("flora"), 8)),
    ])
    out += callout("info", "People & power", [
        ("Population", "; ".join(as_list(fm.get("population")))),
        ("Native species", join(fm.get("native_species"))),
        ("Other species", join(fm.get("other_species"), 10)),
        ("Demonym", fm.get("demonym", "")),
        ("Languages", join(fm.get("languages"))),
        ("Government", join(fm.get("government"))),
        ("Affiliation", join(fm.get("affiliation"))),
    ])
    out += callout("tip", "Trade & places", [
        ("Imports", join(fm.get("imports"))),
        ("Exports", join(fm.get("exports"))),
        ("Major cities", join(fm.get("major_cities"), 10)),
        ("Points of interest", join(fm.get("points_of_interest"), 10)),
    ])

    out.append("## Through the eras")
    if not eras:
        out += ["", f"*The article has too little history for an era breakdown; see [[{title}]].*", ""]
        return "\n".join(out)
    out += ["", f"*AI summaries ({meta.get('model', 'local model')}) of the article's text. "
                f"Spot-check anything important against [[{title}]].*", ""]
    if style == "tabs":
        out.append("```tabs")
        for e in eras:
            out += [f"--- {e['era']}", *era_block(e, cont, link)]
        out += ["```", ""]
    else:
        for e in eras:
            out += [f"> [!example]- {e['era']}", *[f"> {x}" if x else ">" for x in era_block(e, cont, link)], ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vault", type=Path)
    ap.add_argument("--style", choices=["callouts", "tabs"], default="callouts",
                    help="per-era sections as collapsed callouts (default; links inside are "
                         "indexed) or a Markdown Tabs block (needs the Tabs plugin)")
    ap.add_argument("--min-fields", type=int, default=5,
                    help="planets without era summaries need this many main infobox fields (default 5)")
    a = ap.parse_args()
    vault = a.vault.expanduser()
    results = vault / ".eras" / "results"
    link = Linker(vault)

    notes = sorted(vault.glob("*/Planets/*.md"))
    picked = {}
    for note in notes:
        fm, _ = frontmatter(note.read_text(encoding="utf-8"))
        cont = fm.get("continuity") or note.parts[-3]
        res = results / f"{cont}--{note.stem}.json"
        if not res.exists():  # older run kept aside while a re-run is in progress
            res = results.with_name("results-v1") / res.name
        data = json.loads(res.read_text(encoding="utf-8")) if res.exists() else {}
        eras = [e for e in data.get("eras", []) if era_has_content(e)]
        if eras or sum(1 for k in MAIN if fm.get(k)) >= a.min_fields:
            picked[note.stem] = (note, fm, cont, eras, data.get("meta", {}))

    def sheet_name(stem: str) -> str:
        return f"{stem} (cheatsheet)" if stem in picked else stem

    written = unchanged = 0
    keep = set()
    for stem, (note, fm, cont, eras, meta) in picked.items():
        dest = vault / "Cheatsheets" / cont / f"{sheet_name(stem)}.md"
        keep.add(dest)
        text = sheet(note, fm, eras, meta, a.style, link, sheet_name) + "\n"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and dest.read_text(encoding="utf-8") == text:
            unchanged += 1
            continue
        dest.write_text(text, encoding="utf-8")
        written += 1
    removed = 0
    for old in (vault / "Cheatsheets").glob("*/*.md"):  # planets that no longer qualify
        if old not in keep and f'generated_by: "{GENERATED}"' in old.read_text(encoding="utf-8"):
            old.unlink()
            removed += 1
    with_eras = sum(1 for v in picked.values() if v[3])
    print(f"{len(picked)} cheatsheets ({with_eras} with era summaries) from {len(notes)} planets: "
          f"{written} written, {unchanged} unchanged, {removed} removed", file=sys.stderr)


if __name__ == "__main__":
    main()
