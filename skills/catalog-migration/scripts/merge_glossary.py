#!/usr/bin/env python3
"""Merge a converted glossary into a namespace branch document, without removing anything.

    uv run --with pyyaml python -I merge_glossary.py --base branch.yaml --add glossary/<namespace>.yaml \
        --out merged.yaml [--source-system collibra]

`base` is the branch as `entropy-data semantics branches yaml` downloads it. `branches put` replaces the
branch with the document it gets, so the result keeps every concept of the base and adds or updates the
converted ones:

- A converted concept with the id of a base concept replaces it only when the base concept came from the
  same source element (same `<system>_asset_id`), which is the case on a rerun. Otherwise the base concept
  stays and the clash is reported.
- Base concepts from the source that the converted glossary no longer has are kept and reported, so the
  owner can decide about removing them.
- The root `name` stays as downloaded: it is the branch's own namespace id.

Prints a JSON summary; exits with 1 when the documents cannot be merged.
"""

import argparse
import json
import sys
from pathlib import Path

import yaml


def load(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        sys.exit(f"{path} is not an ontology document")
    data.setdefault("ontology", [])
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--add", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--source-system", default="collibra")
    args = parser.parse_args(argv)

    base, add = load(args.base), load(args.add)
    key = f"{args.source_system}_asset_id"

    def source_id(concept):
        return ((concept.get("annotations") or {}).get(key)) if isinstance(concept, dict) else None

    base_concepts = [c for c in base["ontology"] if isinstance(c, dict)]
    index = {c.get("concept"): i for i, c in enumerate(base_concepts)}
    add_ids = {c.get("concept") for c in add["ontology"]}
    add_sources = {source_id(c) for c in add["ontology"] if source_id(c)}

    merged = list(base_concepts)
    added, replaced, clashes = [], [], []
    for concept in add["ontology"]:
        cid = concept.get("concept")
        if cid in index:
            existing = merged[index[cid]]
            same_source = source_id(existing) and source_id(existing) == source_id(concept)
            # Groups carry the source's domain id instead of an asset id.
            same_group = (existing.get("annotations") or {}).get(f"{args.source_system}_domain_id") and (
                (existing.get("annotations") or {}).get(f"{args.source_system}_domain_id")
                == (concept.get("annotations") or {}).get(f"{args.source_system}_domain_id")
            )
            if same_source or same_group:
                merged[index[cid]] = concept
                replaced.append(cid)
            else:
                clashes.append(cid)
        else:
            merged.append(concept)
            added.append(cid)

    # The placeholder of an empty namespace is no concept of its own.
    merged = [
        c for c in merged
        if not (c.get("concept") == "Any" and not c.get("description") and not c.get("annotations") and not c.get("relationships") and len(merged) > 1)
    ]
    gone = sorted(
        c.get("concept") for c in base_concepts if source_id(c) and source_id(c) not in add_sources and c.get("concept") not in add_ids
    )

    result = dict(base)
    if not result.get("description") and add.get("description"):
        result["description"] = add["description"]
    annotations = dict(add.get("annotations") or {})
    annotations.update(base.get("annotations") or {})
    if annotations:
        result["annotations"] = annotations
    prefixes = dict(add.get("prefixes") or {})
    prefixes.update(base.get("prefixes") or {})
    if prefixes:
        result["prefixes"] = prefixes
    result["ontology"] = merged
    # Keep Ossie's key order: version, name, description, annotations, prefixes, ontology.
    order = ["version", "name", "description", "ai_context", "annotations", "prefixes", "requires", "ontology"]
    result = {k: result[k] for k in order if k in result} | {k: v for k, v in result.items() if k not in order}

    Path(args.out).write_text(yaml.safe_dump(result, sort_keys=False, allow_unicode=True, width=4096), encoding="utf-8")
    print(json.dumps({
        "out": args.out,
        "baseConcepts": len(base_concepts),
        "added": len(added),
        "replacedFromEarlierRun": len(replaced),
        "clashesKeptFromBase": clashes,
        "fromSourceButNoLongerConverted": gone,
        "concepts": len(merged),
    }, indent=2))


if __name__ == "__main__":
    main()
