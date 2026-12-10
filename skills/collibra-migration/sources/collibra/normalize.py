#!/usr/bin/env python3
"""Turn what collect.py read from Collibra into the catalog model (catalog.json).

    python3 -I normalize.py --raw RAW_DIR --out catalog.json

Offline, standard library only. RAW_DIR holds one Output Module result per ViewConfig in viewconfigs/, named
like the ViewConfig (communities.json, business-terms.json, ...), plus what collect.py adds from other APIs:
asset-type-counts.json, data-classes.json, classification-matches.json, contract-manifests/<id>.yaml and
collect-meta.json. A missing file means "none of this kind", so a hand-over of only some results works.

The aliases follow the convention of build_viewconfigs.py. The Output Module returns every related entity
as an array, leaves out or empties an optional child without a match, and may change the case of an
alias, so every lookup here ignores case and punctuation and skips empty objects.
"""

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def norm(key):
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def get(node, alias):
    if not isinstance(node, dict):
        return None
    wanted = norm(alias)
    for key, value in node.items():
        if norm(key) == wanted:
            return value
    return None


def kids(node, alias):
    """Related entities by alias, without the empty objects of an optional child that matched nothing."""
    value = get(node, alias)
    if value is None:
        return []
    if isinstance(value, dict):
        value = [value]
    return [v for v in value if isinstance(v, dict) and any(x not in (None, "", [], {}) for x in v.values())]


def first(node, *path):
    """Follow single-valued relations, for example first(asset, "termStatus", "termStatusName")."""
    current = node
    for alias in path[:-1]:
        found = kids(current, alias)
        if not found:
            return None
        current = found[0]
    return get(current, path[-1])


def clean(value):
    if isinstance(value, str):
        return value.strip() or None
    return value


def load_roots(raw_dir, name):
    path = raw_dir / f"{name}.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    view = data.get("view", data) if isinstance(data, dict) else {}
    for value in view.values():
        if isinstance(value, list):
            return [v for v in value if isinstance(v, dict) and v]
    return []


def attribute_values(node, alias):
    found = []
    for attribute in kids(node, alias):
        value = clean(get(attribute, alias + "Value"))
        if value is not None:
            found.append(value)
    return found


def text(node, alias):
    found = [str(v) for v in attribute_values(node, alias)]
    return "\n\n".join(found) if found else None


def boolean(node, alias):
    found = attribute_values(node, alias)
    if not found:
        return None
    return str(found[0]).strip().lower() in ("true", "1", "yes")


def number(node, alias):
    found = attribute_values(node, alias)
    try:
        return int(float(found[0])) if found else None
    except (TypeError, ValueError):
        return None


def related(node, prefix, suffix, directions=("Out", "In")):
    """[{id, name, type, node, alias}] of the assets at the other end of the relations prefix+suffix+Out/In."""
    result = {}
    for direction in directions:
        rel_alias = f"{prefix}{suffix}{direction}"
        asset_alias = rel_alias + "Asset"
        for rel in kids(node, rel_alias):
            for asset in kids(rel, asset_alias):
                asset_id = get(asset, asset_alias + "Id")
                if asset_id:
                    result[asset_id] = {
                        "id": asset_id,
                        "name": clean(get(asset, asset_alias + "Name")) or clean(get(asset, asset_alias + "FullName")),
                        "fullName": clean(get(asset, asset_alias + "FullName")),
                        "type": first(asset, asset_alias + "Type", asset_alias + "TypeName"),
                        "node": asset,
                        "alias": asset_alias,
                    }
    return sorted(result.values(), key=lambda r: r["id"])


def ids_of(node, prefix, suffix, directions=("Out", "In")):
    return [r["id"] for r in related(node, prefix, suffix, directions)]


def responsibilities(node, p):
    result = []
    for r in kids(node, f"{p}Resp"):
        user = (kids(r, f"{p}RespUser") or [{}])[0]
        group = (kids(r, f"{p}RespGroup") or [{}])[0]
        name = " ".join(x for x in (clean(get(user, f"{p}RespUserFirstName")), clean(get(user, f"{p}RespUserLastName"))) if x) or None
        result.append(
            {
                "role": clean(first(r, f"{p}RespRole", f"{p}RespRoleName")),
                "email": clean(get(user, f"{p}RespUserEmail")),
                "name": name,
                "group": clean(get(group, f"{p}RespGroupName")),
            }
        )
    return result


class Normalizer:
    def __init__(self, raw_dir, base_url, model):
        self.raw = raw_dir
        self.base = (base_url or "").rstrip("/")
        self.model = model
        self.urls = {k: v for k, v in (model.get("urls") or {}).items() if not k.startswith("_")}
        self.acronym_types = {a["name"].lower() for a in model.get("assetTypes", {}).get("acronym", [])}
        self.warnings = []

    def url(self, kind, element_id):
        if not self.base or not element_id:
            return None
        return self.urls.get(kind, "{base}/" + kind + "/{id}").format(base=self.base, id=element_id)

    def asset(self, node, p):
        asset_id = get(node, f"{p}Id")
        return {
            "id": asset_id,
            "name": clean(get(node, f"{p}Name")) or clean(get(node, f"{p}FullName")),
            "fullName": clean(get(node, f"{p}FullName")),
            "type": first(node, f"{p}Type", f"{p}TypeName"),
            "status": first(node, f"{p}Status", f"{p}StatusName"),
            "groupId": first(node, f"{p}Domain", f"{p}DomainId"),
            "url": self.url("asset", asset_id),
            "responsibilities": responsibilities(node, p),
            "tags": sorted({t for t in (clean(get(x, f"{p}TagName")) for x in kids(node, f"{p}Tag")) if t}),
        }

    # organization ------------------------------------------------------------------------------------

    def groups(self):
        result = []
        for c in load_roots(self.raw, "communities") or []:
            result.append(
                {
                    "id": get(c, "communityId"),
                    "name": clean(get(c, "communityName")),
                    "kind": "community",
                    "domainType": None,
                    "parentId": first(c, "communityParent", "communityParentId"),
                    "description": clean(get(c, "communityDescription")),
                    "url": self.url("community", get(c, "communityId")),
                    "responsibilities": responsibilities(c, "community"),
                }
            )
        for d in load_roots(self.raw, "domains") or []:
            result.append(
                {
                    "id": get(d, "domainId"),
                    "name": clean(get(d, "domainName")),
                    "kind": "domain",
                    "domainType": first(d, "domainDomainType", "domainDomainTypeName"),
                    "parentId": first(d, "domainCommunity", "domainCommunityId"),
                    "description": clean(get(d, "domainDescription")),
                    "url": self.url("domain", get(d, "domainId")),
                    "responsibilities": responsibilities(d, "domain"),
                }
            )
        return sorted(result, key=lambda g: (g["kind"], g["name"] or "", g["id"] or ""))

    # glossary ----------------------------------------------------------------------------------------

    def terms(self):
        raw = load_roots(self.raw, "business-terms") or []
        result = []
        acronym_of = {}
        for t in raw:
            for a in related(t, "term", "Acronym", ("Out",)):
                acronym_of.setdefault(a["id"], []).append(get(t, "termId"))
        folded = 0
        for t in raw:
            term = self.asset(t, "term")
            # An Acronym asset (a subtype of Business Term) linked to its term becomes a synonym of that term.
            if (term["type"] or "").lower() in self.acronym_types and term["id"] in acronym_of:
                folded += 1
                continue
            description = [x for x in (text(t, "termDescription"), text(t, "termNote")) if x]
            term.update(
                {
                    "definition": text(t, "termDefinition"),
                    "description": "\n\n".join(description) if description else None,
                    "examples": [str(x) for x in attribute_values(t, "termExample")],
                    "synonymIds": ids_of(t, "term", "Synonym"),
                    "synonyms": [],
                    # Business Asset groups Business Asset: the asset that groups this term is its broader term.
                    "broaderIds": ids_of(t, "term", "Groups", ("In",)),
                    "narrowerIds": ids_of(t, "term", "Groups", ("Out",)),
                    "relatedIds": ids_of(t, "term", "Related"),
                    "abbreviations": sorted({a["name"] for a in related(t, "term", "Acronym", ("Out",)) if a["name"]}),
                    "classificationIds": ids_of(t, "term", "Category"),
                }
            )
            result.append(term)
        if folded:
            self.warnings.append(f"{folded} acronym assets became synonyms of their business term")
        by_id = {t["id"]: t for t in result}
        for t in result:
            # A narrower link seen only from the other side still makes this term the broader one.
            for n in t.pop("narrowerIds"):
                if n in by_id and t["id"] not in by_id[n]["broaderIds"]:
                    by_id[n]["broaderIds"] = sorted(set(by_id[n]["broaderIds"]) | {t["id"]})
        dropped = 0
        for t in result:
            # "groups" also links terms to other business assets; only term-to-term links are a hierarchy.
            kept = [b for b in t["broaderIds"] if b in by_id]
            dropped += len(t["broaderIds"]) - len(kept)
            t["broaderIds"] = kept
        if dropped:
            self.warnings.append(f"{dropped} 'grouped by' links of business terms point to assets that are no business terms in scope; left out")
        return sorted(result, key=lambda t: (t["name"] or "", t["id"] or ""))

    # governance --------------------------------------------------------------------------------------

    def policies(self):
        result = []
        for p in load_roots(self.raw, "governance-assets") or []:
            policy = self.asset(p, "policy")
            links = related(p, "policy", "Governance") + related(p, "policy", "Governs")
            description = [x for x in (text(p, "policyDescription"), text(p, "policyRule")) if x]
            policy.update(
                {
                    "description": "\n\n".join(description) if description else None,
                    "relatedIds": sorted({r["id"] for r in links}),
                    "related": [{"id": r["id"], "name": r["name"], "type": r["type"]} for r in links],
                }
            )
            result.append(policy)
        return sorted(result, key=lambda p: (p["name"] or "", p["id"] or ""))

    def classifications(self):
        result = []
        for c in load_roots(self.raw, "data-categories") or []:
            base = self.asset(c, "category")
            result.append(
                {
                    "id": base["id"],
                    "name": base["name"],
                    "scheme": "Data Category",
                    "description": text(c, "categoryDefinition") or text(c, "categoryDescription"),
                    "parentId": (ids_of(c, "category", "Groups", ("In",)) or [None])[0],
                    "url": base["url"],
                    "status": base["status"],
                }
            )
        # Data classes live in the catalog classification API, not in the asset model.
        path = self.raw / "data-classes.json"
        if path.is_file():
            for dc in json.loads(path.read_text(encoding="utf-8")):
                result.append(
                    {"id": dc.get("id"), "name": dc.get("name"), "scheme": "Data Class", "description": dc.get("description"), "parentId": None, "url": None}
                )
        return sorted(result, key=lambda c: (c["scheme"] or "", c["name"] or "", c["id"] or ""))

    def quality_rules(self):
        result = []
        for r in load_roots(self.raw, "data-quality-rules") or []:
            rule = self.asset(r, "rule")
            thresholds = []
            for metric in related(r, "rule", "Metric"):
                found = attribute_values(metric["node"], metric["alias"] + "Threshold")
                if found:
                    thresholds.append(f"{metric['name']}: {found[0]}")
            description = [x for x in (text(r, "ruleDescription"), text(r, "ruleRule")) if x]
            rule.update(
                {
                    "description": "\n\n".join(description) if description else None,
                    "query": text(r, "rulePredicate"),
                    "threshold": "; ".join(thresholds) or None,
                    "dimension": next((d["name"] for d in related(r, "rule", "Dimension") if d["name"]), None),
                    "appliesToIds": ids_of(r, "rule", "Target"),
                }
            )
            result.append(rule)
        return sorted(result, key=lambda r: (r["name"] or "", r["id"] or ""))

    # marketplace items -------------------------------------------------------------------------------

    def column(self, node, a, rules_by_target, matches):
        cid = get(node, f"{a}Id")
        return {
            "id": cid,
            "name": clean(get(node, f"{a}Name")) or clean(get(node, f"{a}FullName")),
            "fullName": clean(get(node, f"{a}FullName")),
            "description": text(node, f"{a}Description"),
            "dataType": text(node, f"{a}DataType"),
            "isPrimaryKey": boolean(node, f"{a}PrimaryKey"),
            "isNullable": boolean(node, f"{a}Nullable"),
            "isPii": boolean(node, f"{a}Pii"),
            "position": number(node, f"{a}Position"),
            "termIds": ids_of(node, a, "Term"),
            "classificationIds": sorted(set(ids_of(node, a, "Category")) | set(matches.get(cid, []))),
            "qualityRuleIds": sorted(set(ids_of(node, a, "Rule")) | set(rules_by_target.get(cid, []))),
        }

    def items(self, rules):
        rules_by_target = {}
        for rule in rules:
            for target in rule["appliesToIds"]:
                rules_by_target.setdefault(target, []).append(rule["id"])
        matches = {}
        path = self.raw / "classification-matches.json"
        if path.is_file():
            for m in json.loads(path.read_text(encoding="utf-8")):
                if (m.get("status") or "ACCEPTED").upper() == "ACCEPTED":
                    asset_id = (m.get("asset") or {}).get("id")
                    class_id = (m.get("classification") or {}).get("id")
                    if asset_id and class_id:
                        matches.setdefault(asset_id, []).append(class_id)

        ports = {get(p, "portId"): p for p in load_roots(self.raw, "item-ports") or []}
        tables = {get(t, "tableId"): t for t in load_roots(self.raw, "item-tables") or []}
        columns = {get(c, "columnId"): c for c in load_roots(self.raw, "item-columns") or []}
        manifests = {}
        manifest_dir = self.raw / "contract-manifests"
        if manifest_dir.is_dir():
            for f in sorted(manifest_dir.glob("*.yaml")):
                manifests[f.stem] = f.read_text(encoding="utf-8")

        def table_entry(table_id, fallback_name, fallback_full_name=None):
            node = tables.get(table_id)
            if node is None:
                return {
                    "id": table_id, "name": fallback_name, "fullName": fallback_full_name, "type": None, "description": None,
                    "url": self.url("asset", table_id), "qualityRuleIds": sorted(rules_by_target.get(table_id, [])), "columns": [],
                }
            return {
                "id": table_id,
                "name": clean(get(node, "tableName")) or clean(get(node, "tableFullName")),
                "fullName": clean(get(node, "tableFullName")),
                "type": first(node, "tableType", "tableTypeName"),
                "description": text(node, "tableDescription"),
                "url": self.url("asset", table_id),
                "qualityRuleIds": sorted(set(ids_of(node, "table", "Rule")) | set(rules_by_target.get(table_id, []))),
                "columns": [self.column(c["node"], c["alias"], rules_by_target, matches) for c in related(node, "table", "Column")],
            }

        result = []
        contracts = {}
        for i in load_roots(self.raw, "marketplace-items") or []:
            item = self.asset(i, "item")
            item_tables = {}
            contract_ids = set(ids_of(i, "item", "Contract"))
            for t in related(i, "item", "Table"):
                item_tables[t["id"]] = table_entry(t["id"], t["name"], t["fullName"])
            for port in related(i, "item", "Port", ("Out",)):
                node = ports.get(port["id"])
                if node is None:
                    continue
                contract_ids |= set(ids_of(node, "port", "Contract"))
                for t in related(node, "port", "Table"):
                    item_tables.setdefault(t["id"], table_entry(t["id"], t["name"], t["fullName"]))
            # Columns linked to the item directly, as a Data Set links its data elements, go under their table.
            loose = []
            for c in related(i, "item", "Column"):
                node = columns.get(c["id"])
                if node is None:
                    continue
                column = self.column(node, "column", rules_by_target, matches)
                parents = related(node, "column", "Table")
                if parents:
                    parent = parents[0]
                    table = item_tables.setdefault(parent["id"], table_entry(parent["id"], parent["name"], parent["fullName"]))
                    if not any(x["id"] == column["id"] for x in table["columns"]):
                        table["columns"].append(column)
                else:
                    loose.append(column)
            if loose:
                item_tables[item["id"] + ":columns"] = {
                    "id": item["id"] + ":columns", "name": item["name"], "fullName": None, "type": None,
                    "description": None, "url": None, "qualityRuleIds": [], "columns": loose,
                }
            for table in item_tables.values():
                table["columns"].sort(key=lambda c: (c["position"] if c["position"] is not None else 10**6, c["name"] or ""))
            item.update(
                {
                    "description": text(i, "itemDescription") or text(i, "itemDefinition"),
                    "termIds": ids_of(i, "item", "Term"),
                    "policyIds": ids_of(i, "item", "Policy"),
                    "classificationIds": ids_of(i, "item", "Category"),
                    "qualityRuleIds": sorted(set(ids_of(i, "item", "Rule")) | set(rules_by_target.get(item["id"], []))),
                    "sourceContractIds": sorted(contract_ids),
                    "tables": sorted(item_tables.values(), key=lambda t: (t["name"] or "", t["id"])),
                }
            )
            for cid in contract_ids:
                contracts.setdefault(cid, {"id": cid, "itemIds": [], "manifest": manifests.get(cid), "url": self.url("asset", cid)})
                contracts[cid]["itemIds"].append(item["id"])
            result.append(item)
        missing = [c for c in contracts.values() if not c["manifest"]]
        if missing:
            self.warnings.append(f"{len(missing)} Collibra data contracts linked to items have no downloaded manifest")
        return sorted(result, key=lambda i: (i["name"] or "", i["id"] or "")), sorted(contracts.values(), key=lambda c: c["id"])

    def asset_type_counts(self):
        path = self.raw / "asset-type-counts.json"
        if not path.is_file():
            return []
        return [
            {"type": row.get("name"), "id": row.get("id"), "count": row.get("count"), "category": row.get("category") or "other"}
            for row in json.loads(path.read_text(encoding="utf-8"))
        ]

    def run(self):
        meta_path = self.raw / "collect-meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        if not self.base:
            self.base = (meta.get("baseUrl") or "").rstrip("/")
        groups = self.groups()
        rules = self.quality_rules()
        items, contracts = self.items(rules)
        catalog = {
            "catalogModel": 1,
            "source": {
                "system": "collibra",
                "baseUrl": self.base or None,
                "collectedAt": meta.get("collectedAt"),
                "scope": meta.get("scope"),
                "method": meta.get("method") or "output-module",
            },
            "assetTypeCounts": self.asset_type_counts(),
            "groups": groups,
            "terms": self.terms(),
            "policies": self.policies(),
            "classifications": self.classifications(),
            "qualityRules": rules,
            "items": items,
            "contracts": contracts,
            "warnings": list(meta.get("warnings") or []) + self.warnings,
        }
        for kind in ("groups", "terms", "policies", "classifications", "qualityRules", "items"):
            missing = [e for e in catalog[kind] if not e.get("id")]
            if missing:
                catalog["warnings"].append(f"{len(missing)} {kind} without an id were left out")
                catalog[kind] = [e for e in catalog[kind] if e.get("id")]
        known_groups = {g["id"] for g in groups}
        for kind in ("terms", "policies", "items"):
            unknown = sorted({e["groupId"] for e in catalog[kind] if e.get("groupId") and e["groupId"] not in known_groups})
            if unknown:
                catalog["warnings"].append(f"{kind} in {len(unknown)} domains outside the collected communities: they get no owner team")
        return catalog


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--raw", required=True, help="folder with what collect.py read")
    parser.add_argument("--out", required=True, help="catalog.json to write")
    parser.add_argument("--base-url", help="Collibra URL for links back, if collect-meta.json does not have it")
    parser.add_argument("--model", default=str(HERE / "model.json"), help="model.json with the URL templates")
    args = parser.parse_args(argv)
    raw = Path(args.raw)
    if not raw.is_dir():
        sys.exit(f"{raw} is not a folder")
    model = json.loads(Path(args.model).read_text(encoding="utf-8"))
    catalog = Normalizer(raw, args.base_url, model).run()
    Path(args.out).write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: len(v) for k, v in catalog.items() if isinstance(v, list)}, indent=2))


if __name__ == "__main__":
    main()
