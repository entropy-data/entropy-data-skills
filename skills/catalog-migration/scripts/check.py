#!/usr/bin/env python3
"""Check a migration folder before anything is written to Entropy Data.

    uv run --with pyyaml --with jsonschema python -I check.py --folder OUT \
        --odcs-schema odcs.schema.json --odps-schema odps.schema.json \
        [--existing EXPORT_DIR] [--members members.json] [--ossie-schema URL_OR_FILE]

Read-only. The only network call downloads the Apache Ossie ontology schema from the Ossie repository, so the
glossary is checked against the current schema; pass a file with --ossie-schema to work offline. The schemas
come from `entropy-data schemas get odcs|odps --custom --file …`,
the existing state from `entropy-data export dir`, the members from `entropy-data organization members list
-o json`. Checks:

- every data contract and data product validates against the organization's ODCS and ODPS schema
- the glossary validates against the Apache Ossie ontology schema
- references resolve: teams, domains, contracts, data products, concepts, classification values
- nothing overwrites what this migration did not create (collisions with the existing state)
- every team member is a member of the organization (masked in the output, listed in migration/)
- drafts are marked as drafts

Prints findings as ERROR, WARN, or INFO lines and a summary. Exits with 1 when there is an ERROR.
"""

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

import yaml
from jsonschema import Draft201909Validator, Draft202012Validator

OSSIE_SCHEMA_URL = "https://raw.githubusercontent.com/apache/ossie/main/ontology/ontology.json"

findings = []


def finding(level, where, message):
    findings.append((level, where, message))


def load_dir(path):
    result = {}
    if path and path.is_dir():
        for f in sorted(path.glob("*.yaml")):
            try:
                result[f.stem] = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as e:
                finding("ERROR", str(f), f"does not parse: {e}")
    return result


def mask(email):
    local, _, domain = (email or "").partition("@")
    host, _, tld = domain.rpartition(".")
    return f"{local[:1]}***@{host[:1]}***.{tld}" if domain else "***"


def custom(props, name):
    for p in props or []:
        if isinstance(p, dict) and p.get("property") == name:
            return p.get("value")
    return None


def walk_properties(properties, path):
    for p in properties or []:
        yield p, f"{path}.{p.get('name')}"
        yield from walk_properties(p.get("properties"), f"{path}.{p.get('name')}")
        items = p.get("items")
        if isinstance(items, dict):
            yield from walk_properties(items.get("properties"), f"{path}.{p.get('name')}[]")


def report_schema_errors(validator, doc, where, label):
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    for e in errors[:5]:
        path = "/".join(str(x) for x in e.absolute_path) or "(root)"
        finding("ERROR", where, f"{label}: {path}: {e.message[:300]}")
    if len(errors) > 5:
        finding("ERROR", where, f"{label}: {len(errors) - 5} more errors")


def check_ossie(glossary, source, where):
    try:
        if source.startswith(("https://", "http://")):
            with urllib.request.urlopen(source, timeout=30) as response:
                schema = json.loads(response.read().decode("utf-8"))
        else:
            schema = json.loads(Path(source).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        finding("WARN", where, f"the Apache Ossie schema did not load from {source} ({e}): the glossary is not checked against it")
        return
    # The schema on main moves with Ossie. A document of an older version is not checked against a newer schema.
    expected = ((schema.get("properties") or {}).get("version") or {}).get("const")
    if expected and glossary.get("version") != expected:
        finding("WARN", where, f"the Apache Ossie schema is for version {expected}, the glossary declares "
                f"{glossary.get('version')!r}: it is not checked against it. Pass the schema of its version with --ossie-schema")
        return
    report_schema_errors(Draft202012Validator(schema), glossary, where, "Ossie schema")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--folder", required=True)
    parser.add_argument("--odcs-schema", required=True)
    parser.add_argument("--odps-schema", required=True)
    parser.add_argument("--existing", help="export dir of the organization (teams, policies, classification-schemes, datacontracts, dataproducts, semantic-ontology)")
    parser.add_argument("--members", help="organization members list -o json")
    parser.add_argument("--ossie-schema", default=OSSIE_SCHEMA_URL, help="URL or file of the Apache Ossie ontology schema")
    args = parser.parse_args(argv)

    out = Path(args.folder)
    report = json.loads((out / "migration" / "report.json").read_text(encoding="utf-8"))
    system = (report.get("source") or {}).get("system") or "catalog"
    namespace = report.get("namespace")
    asset_key = f"{system}AssetId"

    owners = load_dir(out / "owners")
    policies = load_dir(out / "policies")
    schemes = load_dir(out / "classification-schemes")
    contracts = load_dir(out / "datacontracts")
    products = load_dir(out / "dataproducts")
    glossary_file = out / "glossary" / f"{namespace}.yaml"
    glossary = yaml.safe_load(glossary_file.read_text(encoding="utf-8")) if glossary_file.is_file() else {"ontology": []}

    existing = Path(args.existing) if args.existing else None
    ex_teams = load_dir(existing / "teams") if existing else {}
    ex_policies = load_dir(existing / "policies") if existing else {}
    ex_schemes = load_dir(existing / "classification-schemes") if existing else {}
    ex_contracts = load_dir(existing / "datacontracts") if existing else {}
    ex_products = load_dir(existing / "dataproducts") if existing else {}
    ex_glossary = {}
    if existing and (existing / "semantic-ontology" / f"{namespace}.yaml").is_file():
        ex_glossary = yaml.safe_load((existing / "semantic-ontology" / f"{namespace}.yaml").read_text(encoding="utf-8")) or {}
    if not existing:
        finding("WARN", "existing", "no export of the organization given: collisions and existing references are not checked")

    # 1. Schemas -------------------------------------------------------------------------------------
    for kind, docs, schema_file in (("datacontracts", contracts, args.odcs_schema), ("dataproducts", products, args.odps_schema)):
        validator = Draft201909Validator(json.loads(Path(schema_file).read_text(encoding="utf-8")))
        for rid, doc in docs.items():
            report_schema_errors(validator, doc, f"{kind}/{rid}.yaml", "schema")
            if doc.get("id") != rid:
                finding("ERROR", f"{kind}/{rid}.yaml", f"id {doc.get('id')!r} differs from the file name")

    if glossary_file.is_file():
        check_ossie(glossary, args.ossie_schema, f"glossary/{namespace}.yaml")

    # 2. References ----------------------------------------------------------------------------------
    team_ids = set(owners) | set(ex_teams)
    domain_ids = {t for t, d in owners.items() if d.get("type") == "Domain"} | {t for t, d in ex_teams.items() if d.get("type") == "Domain"}
    concept_ids = {c.get("concept") for c in glossary.get("ontology") or [] if isinstance(c, dict)}
    concept_ids |= {c.get("concept") for c in ex_glossary.get("ontology") or [] if isinstance(c, dict)}
    scheme_values = {}
    for sid, s in list(ex_schemes.items()) + list(schemes.items()):
        prop = s.get("customProperty") or f"classification.{sid}"
        scheme_values[prop] = {c.get("name") for c in s.get("classifications") or []} | {c.get("externalId") for c in s.get("classifications") or []}

    for tid, team in owners.items():
        if team.get("parent") and team["parent"] not in team_ids:
            finding("ERROR", f"owners/{tid}.yaml", f"parent team {team['parent']!r} does not exist")
    for kind, docs in (("dataproducts", products), ("datacontracts", contracts)):
        for rid, doc in docs.items():
            where = f"{kind}/{rid}.yaml"
            team = (doc.get("team") or {}).get("name")
            if not team:
                finding("ERROR", where, "no owning team (team.name)")
            elif team not in team_ids:
                finding("ERROR", where, f"team {team!r} does not exist")
            if doc.get("domain") and doc["domain"] not in domain_ids:
                finding("WARN", where, f"domain {doc['domain']!r} is not a team of type Domain")
            if doc.get("status") != "draft":
                finding("WARN", where, f"status is {doc.get('status')!r}: migrated drafts stay draft until the owner reviews them")
            for link in doc.get("authoritativeDefinitions") or []:
                if link.get("type") == "semantics" and link.get("url", "").rstrip("/").split("/")[-1] not in concept_ids:
                    finding("ERROR", where, f"semantic link to an unknown concept: {link.get('url')}")
    for rid, product in products.items():
        for port in product.get("outputPorts") or []:
            if port.get("contractId") and port["contractId"] not in contracts and port["contractId"] not in ex_contracts:
                finding("ERROR", f"dataproducts/{rid}.yaml", f"output port {port.get('name')!r} names unknown contract {port['contractId']!r}")
    for rid, contract in contracts.items():
        where = f"datacontracts/{rid}.yaml"
        if contract.get("dataProduct") and contract["dataProduct"] not in products and contract["dataProduct"] not in ex_products:
            finding("ERROR", where, f"dataProduct {contract['dataProduct']!r} does not exist")
        if not contract.get("servers"):
            finding("INFO", where, "no servers yet: add them from the platform integration before running contract tests")
        quality = 0
        for obj in contract.get("schema") or []:
            quality += len(obj.get("quality") or [])
            for prop, path in walk_properties(obj.get("properties"), obj.get("name")):
                quality += len(prop.get("quality") or [])
                for link in prop.get("authoritativeDefinitions") or []:
                    if link.get("type") == "semantics" and link.get("url", "").rstrip("/").split("/")[-1] not in concept_ids:
                        finding("ERROR", where, f"{path}: semantic link to an unknown concept: {link.get('url')}")
                for cp in prop.get("customProperties") or []:
                    name = cp.get("property") or ""
                    if name.startswith("classification") and name in scheme_values:
                        for value in [v.strip() for v in str(cp.get("value") or "").split(",") if v.strip()]:
                            if value not in scheme_values[name]:
                                finding("ERROR", where, f"{path}: {value!r} is no value of {name}")
                    elif name.startswith("classification.") and name not in scheme_values:
                        finding("ERROR", where, f"{path}: no classification scheme serializes as {name!r}")
        drafted = custom(contract.get("customProperties"), "aiDrafted")
        finding("INFO", where, f"{quality} quality rules; AI-drafted fields: {drafted or 'none marked'}")

    # Glossary structure.
    seen = set()
    own = {c.get("concept") for c in glossary.get("ontology") or [] if isinstance(c, dict)}
    for c in glossary.get("ontology") or []:
        cid = c.get("concept")
        if cid in seen:
            finding("ERROR", f"glossary/{namespace}.yaml", f"concept {cid!r} appears twice")
        seen.add(cid)
        for parent in c.get("extends") or []:
            if parent not in own:
                finding("ERROR", f"glossary/{namespace}.yaml", f"{cid}: extends unknown concept {parent!r}")
        for r in c.get("relationships") or []:
            for role in r.get("roles") or []:
                if role.get("concept") not in own:
                    finding("ERROR", f"glossary/{namespace}.yaml", f"{cid}: relationship {r.get('name')!r} names unknown concept {role.get('concept')!r}")
        owner = (c.get("annotations") or {}).get("ed:owner")
        if owner and owner not in team_ids:
            finding("ERROR", f"glossary/{namespace}.yaml", f"{cid}: owner team {owner!r} does not exist")

    # 3. Collisions ----------------------------------------------------------------------------------
    for tid in owners:
        if tid in ex_teams:
            finding("ERROR", f"owners/{tid}.yaml", "team exists already: `teams put` would replace its members. Map the community to it with --team-map instead")
    for kind, docs, ex in (("dataproducts", products, ex_products), ("datacontracts", contracts, ex_contracts)):
        for rid, doc in docs.items():
            if rid in ex:
                if custom(ex[rid].get("customProperties"), asset_key) == custom(doc.get("customProperties"), asset_key):
                    finding("INFO", f"{kind}/{rid}.yaml", "exists from an earlier run: apply updates it")
                else:
                    finding("ERROR", f"{kind}/{rid}.yaml", "an existing resource has this id and was not created by this migration")
    for pid, policy in policies.items():
        if pid in ex_policies:
            if f"Migrated from" in (ex_policies[pid].get("content") or "") and ex_policies[pid].get("name") == policy.get("name"):
                finding("INFO", f"policies/{pid}.yaml", "exists from an earlier run: apply updates its content, keeps its status")
            else:
                finding("ERROR", f"policies/{pid}.yaml", "an existing policy has this id and was not created by this migration")
    for sid, scheme in schemes.items():
        if sid in ex_schemes:
            if "migrated from" in (ex_schemes[sid].get("description") or "").lower():
                finding("INFO", f"classification-schemes/{sid}.yaml", "exists from an earlier run: apply replaces its values")
            else:
                finding("ERROR", f"classification-schemes/{sid}.yaml", "an existing classification scheme has this id")
        prop = scheme.get("customProperty") or f"classification.{sid}"
        for esid, es in ex_schemes.items():
            if esid != sid and (es.get("customProperty") or f"classification.{esid}") == prop:
                finding("ERROR", f"classification-schemes/{sid}.yaml", f"scheme {esid!r} already serializes as {prop!r}")
    if ex_glossary:
        key = f"{system}_asset_id"
        ex_by_id = {c.get("concept"): c for c in ex_glossary.get("ontology") or [] if isinstance(c, dict)}
        for c in glossary.get("ontology") or []:
            other = ex_by_id.get(c.get("concept"))
            if other and (other.get("annotations") or {}).get(key) != (c.get("annotations") or {}).get(key):
                if (other.get("annotations") or {}).get(f"{system}_domain_id") != (c.get("annotations") or {}).get(f"{system}_domain_id"):
                    finding("WARN", f"glossary/{namespace}.yaml", f"concept {c.get('concept')!r} exists in the namespace and did not come from this source: the merge keeps the existing one")

    # 4. Members -------------------------------------------------------------------------------------
    if args.members:
        data = json.loads(Path(args.members).read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else data.get("members") or data.get("results") or []
        known = {str(m.get("emailAddress") or m.get("email") or "").lower() for m in rows if isinstance(m, dict)}
        unknown = {}
        for tid, team in owners.items():
            for m in team.get("members") or []:
                if m.get("emailAddress", "").lower() not in known:
                    unknown.setdefault(m["emailAddress"].lower(), []).append(tid)
        if unknown:
            (out / "migration" / "members-not-in-organization.json").write_text(json.dumps(unknown, indent=2, sort_keys=True) + "\n")
            finding("WARN", "owners", f"{len(unknown)} people are not members of the organization yet (for example {mask(sorted(unknown)[0])}): "
                    "`teams put` fails for them. Invite them first, or leave them out; the list is in migration/members-not-in-organization.json")

    # Summary ----------------------------------------------------------------------------------------
    order = {"ERROR": 0, "WARN": 1, "INFO": 2}
    for level, where, message in sorted(findings, key=lambda f: (order[f[0]], f[1])):
        print(f"{level:5} {where}: {message}")
    counts = {level: sum(1 for f in findings if f[0] == level) for level in order}
    print(json.dumps({
        "owners": len(owners), "policies": len(policies), "classificationSchemes": len(schemes),
        "dataProducts": len(products), "dataContracts": len(contracts),
        "concepts": len(glossary.get("ontology") or []), **counts,
    }))
    sys.exit(1 if counts["ERROR"] else 0)


if __name__ == "__main__":
    main()
