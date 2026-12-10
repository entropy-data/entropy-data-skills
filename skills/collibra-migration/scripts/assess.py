#!/usr/bin/env python3
"""Take stock of a catalog model (catalog.json) for the migration plan.

Read-only and offline. Standard library only:

    python3 -I assess.py --catalog catalog.json --out assessment.json

Prints a Markdown summary with counts (no names of people) and writes the details to assessment.json:
what each kind of element amounts to, what has no home in Entropy Data, and what needs a decision.
"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

CATEGORY_TARGET = {
    "glossary": "semantic concepts (glossary namespace)",
    "governance": "policies",
    "classification": "classification schemes",
    "quality": "quality rules in data contracts",
    "item": "data products and data contracts (agent drafts)",
    "technical": "not migrated: imported from the data platforms by the integrations",
    "organization": "teams",
    "other": "no home: left behind unless you decide otherwise",
}


def has_text(value):
    return bool(value and re.sub(r"<[^>]+>|\s", "", str(value)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--out", required=True, help="assessment.json")
    args = parser.parse_args(argv)
    c = json.loads(Path(args.catalog).read_text(encoding="utf-8"))

    groups = c.get("groups", [])
    terms = c.get("terms", [])
    policies = c.get("policies", [])
    classifications = c.get("classifications", [])
    rules = c.get("qualityRules", [])
    items = c.get("items", [])

    responsibilities = [r for g in groups for r in g.get("responsibilities") or []]
    for kind in (terms, policies, items):
        responsibilities += [r for e in kind for r in e.get("responsibilities") or []]
    emails = {r["email"].lower() for r in responsibilities if r.get("email")}
    group_holders = {r["group"] for r in responsibilities if r.get("group") and not r.get("email")}
    roles = Counter(r.get("role") or "(none)" for r in responsibilities)

    term_ids = {t["id"] for t in terms}
    names = Counter((t.get("name") or "").strip().lower() for t in terms)
    synonym_pairs = {tuple(sorted((t["id"], s))) for t in terms for s in t.get("synonymIds") or [] if s in term_ids}
    tables = [tb for i in items for tb in i.get("tables") or []]
    columns = [col for tb in tables for col in tb.get("columns") or []]

    a = {
        "source": c.get("source", {}),
        "organization": {
            "communities": sum(1 for g in groups if g.get("kind") == "community"),
            "rootCommunities": sum(1 for g in groups if g.get("kind") == "community" and not g.get("parentId")),
            "domains": sum(1 for g in groups if g.get("kind") == "domain"),
            "domainTypes": dict(Counter(g.get("domainType") or "(none)" for g in groups if g.get("kind") == "domain")),
            "people": len(emails),
            "groupsHoldingRoles": len(group_holders),
            "responsibilitiesByRole": dict(roles),
        },
        "glossary": {
            "terms": len(terms),
            "byType": dict(Counter(t.get("type") or "(none)" for t in terms)),
            "byStatus": dict(Counter(t.get("status") or "(none)" for t in terms)),
            "withoutDefinition": sum(1 for t in terms if not has_text(t.get("definition"))),
            "withSynonymNames": sum(1 for t in terms if t.get("synonyms")),
            "synonymRelations": len(synonym_pairs),
            "withBroader": sum(1 for t in terms if t.get("broaderIds")),
            "relatedRelations": sum(len(t.get("relatedIds") or []) for t in terms),
            "classified": sum(1 for t in terms if t.get("classificationIds")),
            "duplicateNames": sorted(n for n, k in names.items() if k > 1 and n),
            "domains": len({t.get("groupId") for t in terms}),
        },
        "policies": {
            "total": len(policies),
            "byType": dict(Counter(p.get("type") or "(none)" for p in policies)),
            "byStatus": dict(Counter(p.get("status") or "(none)" for p in policies)),
            "withoutDescription": sum(1 for p in policies if not has_text(p.get("description"))),
        },
        "classifications": {
            "schemes": dict(Counter(x.get("scheme") or "(none)" for x in classifications)),
            "total": len(classifications),
        },
        "qualityRules": {
            "total": len(rules),
            "withQuery": sum(1 for r in rules if r.get("query")),
            "withThreshold": sum(1 for r in rules if r.get("threshold") not in (None, "")),
            "byDimension": dict(Counter(r.get("dimension") or "(none)" for r in rules)),
            "notLinkedToAnyItem": sum(
                1
                for r in rules
                if not any(
                    r["id"] in (i.get("qualityRuleIds") or [])
                    or any(r["id"] in (tb.get("qualityRuleIds") or []) for tb in i.get("tables") or [])
                    or any(r["id"] in (col.get("qualityRuleIds") or []) for tb in i.get("tables") or [] for col in tb.get("columns") or [])
                    for i in items
                )
            ),
        },
        "marketplaceItems": {
            "total": len(items),
            "byType": dict(Counter(i.get("type") or "(none)" for i in items)),
            "byStatus": dict(Counter(i.get("status") or "(none)" for i in items)),
            "withoutTables": sum(1 for i in items if not i.get("tables")),
            "withoutDescription": sum(1 for i in items if not has_text(i.get("description"))),
            "withoutOwner": sum(1 for i in items if not any((r.get("role") or "").lower().endswith("owner") for r in i.get("responsibilities") or [])),
            "tables": len(tables),
            "columns": len(columns),
            "columnsWithTerm": sum(1 for col in columns if col.get("termIds")),
            "columnsWithDescription": sum(1 for col in columns if has_text(col.get("description"))),
            "columnsClassified": sum(1 for col in columns if col.get("classificationIds")),
            "sourceContracts": len(c.get("contracts") or []),
            "sourceContractsWithManifest": sum(1 for k in c.get("contracts") or [] if k.get("manifest")),
        },
        "assetTypes": [
            {**t, "target": CATEGORY_TARGET.get(t.get("category") or "other", CATEGORY_TARGET["other"])}
            for t in sorted(c.get("assetTypeCounts", []), key=lambda t: (-(t.get("count") or 0), t.get("type") or ""))
        ],
        "warnings": c.get("warnings", []),
    }
    Path(args.out).write_text(json.dumps(a, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    o, g, p, q, m = a["organization"], a["glossary"], a["policies"], a["qualityRules"], a["marketplaceItems"]
    scope = (a["source"].get("scope") or {}).get("communities") if isinstance(a["source"].get("scope"), dict) else a["source"].get("scope")
    scope_text = "all communities" if scope in (None, "all") else f"{len(scope)} communities and their subcommunities"
    print(f"# Assessment of {a['source'].get('system', 'catalog')} ({scope_text})")
    print()
    print("| Kind | Count | Notes |")
    print("|---|---|---|")
    print(f"| Communities | {o['communities']} | {o['rootCommunities']} root |")
    print(f"| Domains | {o['domains']} | {', '.join(f'{k}: {v}' for k, v in sorted(o['domainTypes'].items()))} |")
    print(f"| People with a role | {o['people']} | {o['groupsHoldingRoles']} groups hold roles too |")
    print(f"| Business terms | {g['terms']} | {g['withoutDefinition']} without definition, {g['synonymRelations']} synonym relations, {g['withBroader']} with a broader term, {len(g['duplicateNames'])} duplicate names |")
    print(f"| Policies, standards, rules | {p['total']} | {', '.join(f'{k}: {v}' for k, v in sorted(p['byType'].items()))} |")
    print(f"| Classifications | {a['classifications']['total']} | {', '.join(f'{k}: {v}' for k, v in sorted(a['classifications']['schemes'].items()))} |")
    print(f"| Data quality rules | {q['total']} | {q['withQuery']} with a query, {q['notLinkedToAnyItem']} not linked to a marketplace item |")
    print(f"| Marketplace items | {m['total']} | {m['tables']} tables, {m['columns']} columns, {m['withoutTables']} items without tables, {m['withoutOwner']} without owner, {m['sourceContractsWithManifest']} source data contracts with a manifest |")
    if a["assetTypes"]:
        print()
        print("| Asset type | Count | Target |")
        print("|---|---|---|")
        for t in a["assetTypes"]:
            print(f"| {t.get('type')} | {t.get('count')} | {t['target']} |")
    if a["warnings"]:
        print()
        print(f"{len(a['warnings'])} warnings in {args.out}.")


if __name__ == "__main__":
    main()
