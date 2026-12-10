#!/usr/bin/env python3
"""Convert a catalog model (catalog.json) into an Entropy Data migration folder.

Deterministic and offline: the same catalog gives the same folder, and nothing is sent anywhere.
Standard library only. Run it isolated:

    python3 -I convert.py --catalog catalog.json --out DIR --namespace business-glossary \
        [--namespace-name "Business Glossary"] [--namespace-team TEAM] [--team-map team-map.json] \
        [--role-map role-map.json] [--members members.json] [--semantics-base URL] [--exclude-status Rejected] \
        [--groups auto|always|never] [--keep-synonym-terms]

The catalog model is source-neutral; a source adapter (for example sources/collibra/normalize.py)
writes it. Version 1:

    catalogModel: 1
    source: {system, baseUrl, collectedAt, scope}
    assetTypeCounts: [{type, count, category}]      category: glossary | governance | classification
                                                     | quality | item | technical | other
    groups: [{id, name, kind: community|domain, domainType, parentId, description, url, responsibilities}]
    terms: [{id, name, type, definition, description, examples[], status, groupId, synonymIds[],
             synonyms[], broaderIds[], relatedIds[], abbreviations[], classificationIds[], url,
             responsibilities}]
    policies: [{id, name, type, description, status, groupId, relatedIds[], related[{id, name, type}], url,
                responsibilities}]
    classifications: [{id, name, scheme, description, parentId, url}]
    qualityRules: [{id, name, type, description, dimension, query, threshold, status, groupId,
                    appliesToIds[], url}]
    items: [{id, name, type, description, status, groupId, url, responsibilities, termIds[], policyIds[],
             classificationIds[], qualityRuleIds[], tags[],
             tables: [{id, name, fullName, type, description, url, qualityRuleIds[],
                       columns: [{id, name, fullName, description, dataType, isPrimaryKey, isNullable,
                                  position, termIds[], classificationIds[], qualityRuleIds[]}]}],
             sourceContractIds[]}]
    contracts: [{id, itemIds[], manifest, url}]     data contracts the source already holds (manifest: YAML text)
    warnings: [str]
    responsibility: {role, email, name, group}

Texts may hold HTML (Collibra rich text); they are converted to Markdown.

The folder:

    owners/<team>.yaml                 new teams with members, for `entropy-data teams put`, never `apply dir`
    policies/<id>.yaml                 for `entropy-data apply dir`
    classification-schemes/<id>.yaml   for `entropy-data apply dir`
    dataproducts/<id>.yaml             working drafts the agent completes, then `apply dir`; created once,
    datacontracts/<id>.yaml            never overwritten by a rerun
    glossary/<namespace>.yaml          Apache Ossie ontology document for a namespace branch, never `apply dir`
    migration/ids.json                 source id -> Entropy Data id; the next run reuses it
    migration/report.json              what was converted, folded, left out, and why
    migration/items/<id>.json          everything the source holds about one marketplace item, for drafting
    migration/skeletons/<kind>/<id>.yaml  the generated drafts, rewritten on every run, to diff against
    migration/source-contracts/<id>.yaml  contract manifests the source already holds, per data product

`apply dir` reads only folders named after a resource kind, so owners/, glossary/ and migration/ are never
applied by accident.
"""

import argparse
import html
import json
import re
import sys
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

OSSIE_VERSION = "0.3.0.dev0"
ED_PREFIX_IRI = "http://entropy-data.com/ns/ed#"
ODCS_API_VERSION = "v3.1.0"
ODPS_API_VERSION = "v1.0.0"

# Source roles to team roles. Roles not listed are left out and reported, so that technical roles such as
# Admin on a root community do not end up as members of every team.
DEFAULT_ROLE_MAP = {
    "owner": "Owner",
    "business owner": "Owner",
    "data owner": "Owner",
    "data product owner": "Owner",
    "steward": "Steward",
    "business steward": "Steward",
    "technical steward": "Steward",
    "data steward": "Steward",
}

OBSOLETE_STATUSES = {"obsolete", "deprecated", "retired", "superseded"}


# --- text -------------------------------------------------------------------------------------------


class _HtmlToMarkdown(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "blockquote", "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.lists = []
        self.href = None
        self.link_text = []

    def _emit(self, text):
        if self.href is not None:
            self.link_text.append(text)
        else:
            self.out.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self._emit("\n\n")
            if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
                self._emit("#" * int(tag[1]) + " ")
        elif tag == "br":
            self._emit("\n")
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self._emit("\n")
        elif tag == "li":
            depth = max(len(self.lists) - 1, 0)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                bullet = f"{self.lists[-1][1]}. "
            else:
                bullet = "- "
            self._emit("\n" + "  " * depth + bullet)
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag in ("td", "th"):
            self._emit(" | ")
        elif tag == "a":
            self.href = dict(attrs).get("href")
            self.link_text = []

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self._emit("\n\n")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._emit("\n")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "a":
            text = "".join(self.link_text).strip()
            href = self.href
            self.href = None
            if href and text and text != href:
                self.out.append(f"[{text}]({href})")
            else:
                self.out.append(text or href or "")

    def handle_data(self, data):
        self._emit(re.sub(r"\s+", " ", data))


def to_markdown(value):
    """Rich text (HTML) or plain text to Markdown, trimmed. None stays None."""
    if value is None:
        return None
    text = str(value)
    if "<" in text and re.search(r"</?[a-zA-Z][^>]*>", text):
        parser = _HtmlToMarkdown()
        parser.feed(text)
        parser.close()
        text = "".join(parser.out)
    else:
        text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text or None


def first_sentence(text, limit=300):
    if not text:
        return None
    flat = re.sub(r"\s+", " ", text).strip()
    match = re.match(r"(.+?[.!?])(\s|$)", flat)
    sentence = match.group(1) if match else flat
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rstrip() + "…"


# --- ids --------------------------------------------------------------------------------------------

_UMLAUTS = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}


def slug(name, fallback="item"):
    text = unicodedata.normalize("NFC", str(name or "")).lower()
    for umlaut, replacement in _UMLAUTS.items():
        text = text.replace(umlaut, replacement)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    text = re.sub(r"-+", "-", text)[:80].strip("-")
    return text or fallback


def camel(name):
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", slug(name)) if p]
    return parts[0] + "".join(p.capitalize() for p in parts[1:]) if parts else "value"


class Ids:
    """Stable ids: what an earlier run assigned to a source id wins, new ids are slugs of the name."""

    def __init__(self, previous):
        self.previous = previous or {}
        self.current = {}
        self.taken = {}

    def reserve(self, kind, source_ids):
        """Reserve the ids an earlier run gave, before any new id is made, so a new name cannot take them."""
        taken = self.taken.setdefault(kind, set())
        for source_id in source_ids:
            old = self.previous.get(kind, {}).get(source_id)
            if old:
                taken.add(old)

    def assign(self, kind, source_id, name, fixed=None):
        mapping = self.current.setdefault(kind, {})
        if source_id in mapping:
            return mapping[source_id]
        taken = self.taken.setdefault(kind, set())
        old = self.previous.get(kind, {}).get(source_id)
        if fixed:
            new = fixed
        elif old:
            new = old
        else:
            base = slug(name)
            new, n = base, 2
            while new in taken:
                new, n = f"{base}-{n}", n + 1
        taken.add(new)
        mapping[source_id] = new
        return new

    def alias(self, kind, source_id, target_id):
        self.current.setdefault(kind, {})[source_id] = target_id

    def get(self, kind, source_id):
        return self.current.get(kind, {}).get(source_id)


# --- YAML -------------------------------------------------------------------------------------------

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ./()+-]*$")
_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}


def _scalar(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if _PLAIN.fullmatch(text) and text.lower() not in _RESERVED and not text.endswith(" ") and " #" not in text:
        return text
    return _quote(text)


def _quote(text):
    # JSON strings are YAML double-quoted scalars, except that YAML reads these characters as line breaks
    # or does not allow them unescaped.
    return re.sub(r"[\u007f-\u009f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]", lambda m: "\\u%04x" % ord(m.group()), json.dumps(text, ensure_ascii=False))


def _key(key):
    text = str(key)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.@:-]*", text) and text.lower() not in _RESERVED:
        return text
    return _quote(text)


def _is_block(text):
    return (
        isinstance(text, str)
        and "\n" in text
        and not text.startswith((" ", "\n"))
        and not text.endswith("\n")
        and all(ch == "\n" or ch.isprintable() for ch in text)
        and all(line == line.rstrip() for line in text.split("\n"))
    )


def _write_node(node, indent, out):
    pad = " " * indent
    if isinstance(node, dict):
        for key, value in node.items():
            _write_entry(pad + _key(key) + ":", value, indent, out)
    else:
        for item in node:
            if isinstance(item, (dict, list)) and item:
                sub = []
                _write_node(item, indent + 2, sub)
                sub[0] = pad + "- " + sub[0][indent + 2:]
                out.extend(sub)
            else:
                _write_entry(pad + "-", item, indent, out)


def _write_entry(head, value, indent, out):
    if isinstance(value, dict):
        if not value:
            out.append(head + " {}")
        else:
            out.append(head)
            _write_node(value, indent + 2, out)
    elif isinstance(value, list):
        if not value:
            out.append(head + " []")
        else:
            out.append(head)
            _write_node(value, indent + 2, out)
    elif _is_block(value):
        out.append(head + " |-")
        for line in value.split("\n"):
            out.append(" " * (indent + 2) + line if line else "")
    else:
        out.append(head + " " + _scalar(value))


def dump_yaml(data):
    out = []
    _write_node(data, 0, out)
    return "\n".join(out) + "\n"


def prune(value):
    """Drop None, empty strings, empty lists and empty maps, recursively, so files carry no noise."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            item = prune(item)
            if item is None or item == "" or item == [] or item == {}:
                continue
            result[key] = item
        return result
    if isinstance(value, list):
        return [item for item in (prune(v) for v in value) if item is not None and item != "" and item != [] and item != {}]
    return value


def write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_yaml(prune(data)), encoding="utf-8")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n", encoding="utf-8")


# --- conversion -------------------------------------------------------------------------------------


def logical_type(data_type):
    if not data_type:
        return None
    t = str(data_type).lower()
    if re.match(r"^(number|numeric|decimal)\s*\(\s*\d+\s*(,\s*0\s*)?\)$", t):
        return "integer"
    rules = [
        (r"^(var)?char|^n(var)?char|^text|^string|^clob|^uuid|^varchar2", "string"),
        (r"^(big|small|tiny|medium)?int(eger)?\b|^int\d*$|^long$|^short$|^serial", "integer"),
        (r"^(decimal|numeric|number|float|double|real|money)", "number"),
        (r"^timestamp|^datetime", "timestamp"),
        (r"^date$", "date"),
        (r"^time\b", "time"),
        (r"^bool|^bit$", "boolean"),
        (r"^array", "array"),
        (r"^(struct|object|variant|json|map|record|super)", "object"),
    ]
    for pattern, result in rules:
        if re.search(pattern, t):
            return result
    return None


class Converter:
    def __init__(self, catalog, args, previous_ids):
        self.c = catalog
        self.args = args
        self.ids = Ids(previous_ids)
        self.report = {
            "source": catalog.get("source", {}),
            "namespace": args.namespace,
            "counts": {},
            "foldedSynonymTerms": [],
            "excludedByStatus": [],
            "unmappedRoles": {},
            "groupResponsibilities": [],
            "responsibilitiesWithoutEmail": 0,
            "brokenHierarchyLinks": [],
            "danglingReferences": [],
            "itemsWithoutTables": [],
            "draftsKept": [],
            "warnings": list(catalog.get("warnings", [])),
        }
        self.groups = {g["id"]: g for g in catalog.get("groups", [])}
        self.terms = {t["id"]: t for t in catalog.get("terms", [])}
        self.policies = {p["id"]: p for p in catalog.get("policies", [])}
        self.classifications = {c["id"]: c for c in catalog.get("classifications", [])}
        self.rules = {r["id"]: r for r in catalog.get("qualityRules", [])}
        self.items = {i["id"]: i for i in catalog.get("items", [])}
        self.contracts = {k["id"]: k for k in catalog.get("contracts", [])}
        self.role_map = dict(DEFAULT_ROLE_MAP)
        if args.role_map:
            self.role_map.update({k.lower(): v for k, v in json.loads(Path(args.role_map).read_text()).items()})
        self.team_map = json.loads(Path(args.team_map).read_text()) if args.team_map else {}
        self.org_members = None
        if getattr(args, "members", None):
            rows = json.loads(Path(args.members).read_text(encoding="utf-8"))
            rows = rows if isinstance(rows, list) else rows.get("members") or rows.get("results") or []
            self.org_members = {str(m.get("emailAddress") or "").strip().lower() for m in rows if isinstance(m, dict)}
            self.report["membersNotInOrganization"] = {}
        self.team_of_community = {}
        self.team_parent = {}

    # owners ------------------------------------------------------------------------------------------

    def community_of(self, group_id):
        seen = set()
        while group_id and group_id not in seen:
            seen.add(group_id)
            group = self.groups.get(group_id)
            if not group:
                return None
            if group.get("kind") == "community":
                return group_id
            group_id = group.get("parentId")
        return None

    def team_for_group(self, group_id):
        community = self.community_of(group_id)
        return self.team_of_community.get(community) if community else None

    def members_of(self, responsibilities, where):
        members = {}
        for r in responsibilities or []:
            role = (r.get("role") or "").strip()
            mapped = self.role_map.get(role.lower())
            if r.get("group") and not r.get("email"):
                self.report["groupResponsibilities"].append({"where": where, "group": r["group"], "role": role})
                continue
            if not mapped:
                self.report["unmappedRoles"][role] = self.report["unmappedRoles"].get(role, 0) + 1
                continue
            if not r.get("email"):
                self.report["responsibilitiesWithoutEmail"] += 1
                continue
            email = r["email"].strip().lower()
            # Owner wins over Steward wins over Member when someone holds several roles.
            rank = {"Owner": 3, "Steward": 2}.get(mapped, 1)
            if email not in members or rank > members[email][1]:
                members[email] = (mapped, rank)
        return members

    def convert_owners(self, out):
        communities = sorted(
            (g for g in self.groups.values() if g.get("kind") == "community"), key=lambda g: (g.get("name") or "", g["id"])
        )
        self.ids.reserve("teams", [g["id"] for g in communities])
        created = []
        for community in communities:
            mapped = self.team_map.get(community["id"]) or self.team_map.get(community.get("name"))
            team_id = self.ids.assign("teams", community["id"], community.get("name"), fixed=mapped)
            self.team_of_community[community["id"]] = team_id
            if mapped:
                continue
            created.append(community)
        # Parents need every team id first. Every community becomes a plain team: which teams are domains is
        # the organization's decision, made in Entropy Data after the migration.
        for community in communities:
            team_id = self.team_of_community[community["id"]]
            parent = self.groups.get(community.get("parentId")) if community.get("parentId") else None
            self.team_parent[team_id] = self.team_of_community.get(parent["id"]) if parent else None
        for community in created:
            team_id = self.team_of_community[community["id"]]
            responsibilities = list(community.get("responsibilities") or [])
            for domain in self.groups.values():
                if domain.get("kind") == "domain" and domain.get("parentId") == community["id"]:
                    responsibilities += domain.get("responsibilities") or []
            members = self.members_of(responsibilities, f"community {community.get('name')}")
            if self.org_members is not None:
                # A team member must be a member of the organization, or `teams put` fails: invite them first.
                for email in sorted(set(members) - self.org_members):
                    self.report["membersNotInOrganization"].setdefault(email, []).append(team_id)
                    del members[email]
            team = {
                "id": team_id,
                "name": community.get("name"),
                "type": "Team",
                "parent": self.team_parent.get(team_id),
                "description": to_markdown(community.get("description")),
                "members": [{"emailAddress": email, "role": role} for email, (role, _) in sorted(members.items())],
                "links": {"Collibra" if self.source_system() == "collibra" else self.source_system(): community.get("url")},
                "custom": {
                    "migratedFrom": self.source_system(),
                    "sourceId": community["id"],
                    "sourceUrl": community.get("url"),
                },
            }
            write_yaml(out / "owners" / f"{team_id}.yaml", team)
        self.report["counts"]["teamsCreated"] = len(created)
        self.report["counts"]["teamsMappedToExisting"] = len(communities) - len(created)

    def source_system(self):
        return (self.c.get("source") or {}).get("system") or "catalog"

    def trace(self, element, vendor=True):
        """Custom properties that say where an element came from."""
        system = self.source_system()
        props = [
            {"property": f"{system}AssetId", "value": element.get("id")},
            {"property": f"{system}Url", "value": element.get("url")},
        ]
        if vendor:
            for p in props:
                p["vendor"] = system
        return [p for p in props if p.get("value")]

    # policies ----------------------------------------------------------------------------------------

    def included(self, element, kind):
        status = (element.get("status") or "").strip()
        if status and status.lower() in {s.lower() for s in self.args.exclude_status}:
            self.report["excludedByStatus"].append({"kind": kind, "id": element.get("id"), "name": element.get("name"), "status": status})
            return False
        return True

    def convert_policies(self, out):
        policies = sorted((p for p in self.policies.values() if self.included(p, "policy")), key=lambda p: (p.get("name") or "", p["id"]))
        self.ids.reserve("policies", [p["id"] for p in policies])
        for policy in policies:
            self.ids.assign("policies", policy["id"], policy.get("name"))
        for policy in policies:
            policy_id = self.ids.get("policies", policy["id"])
            body = to_markdown(policy.get("description")) or "(No description in the source.)"
            related = []
            named = {r.get("id"): r for r in policy.get("related") or []}
            for rid in policy.get("relatedIds") or []:
                other = named.get(rid) or self.policies.get(rid) or self.terms.get(rid) or self.rules.get(rid) or self.items.get(rid)
                if other and other.get("name"):
                    related.append(f"- {other.get('type') or 'Asset'}: {other.get('name')}")
            lines = [body]
            if related:
                lines += ["", "Related in " + self.source_label() + ":", ""] + sorted(set(related))
            group = self.groups.get(policy.get("groupId")) or {}
            source_line = f"Migrated from {self.source_label()}: {policy.get('type') or 'Policy'}"
            if group.get("name"):
                source_line += f" in {group['name']}"
            if policy.get("status"):
                source_line += f", status {policy['status']}"
            if policy.get("url"):
                source_line += f" ({policy['url']})"
            lines += ["", source_line + "."]
            # No status: a new policy starts as Draft, and a rerun keeps the status someone set in Entropy Data.
            write_yaml(out / "policies" / f"{policy_id}.yaml", {"id": policy_id, "name": policy.get("name"), "content": "\n".join(lines)})
        self.report["counts"]["policies"] = len(policies)

    def source_label(self):
        return {"collibra": "Collibra"}.get(self.source_system(), self.source_system())

    # classifications ---------------------------------------------------------------------------------

    def convert_classifications(self, out):
        by_scheme = {}
        for c in self.classifications.values():
            by_scheme.setdefault(c.get("scheme") or "Classification", []).append(c)
        self.scheme_of = {}
        for scheme_name in sorted(by_scheme):
            scheme_id = self.ids.assign("classification-schemes", "scheme:" + scheme_name, scheme_name)
            values = sorted(by_scheme[scheme_name], key=lambda c: (c.get("name") or "", c["id"]))
            taken = set()
            classifications = []
            for value in values:
                value_id = self.ids.assign(f"classifications:{scheme_id}", value["id"], value.get("name"))
                if value_id in taken:
                    continue
                taken.add(value_id)
                self.scheme_of[value["id"]] = (scheme_id, value.get("name"))
                parent = self.classifications.get(value.get("parentId")) if value.get("parentId") else None
                criteria = [to_markdown(value.get("description")) or ""]
                if parent:
                    criteria.append(f"Part of {parent.get('name')}.")
                if value.get("url"):
                    criteria.append(f"Migrated from {self.source_label()}: {value['url']}")
                classifications.append(
                    {
                        "externalId": value_id,
                        "name": value.get("name"),
                        "description": first_sentence(to_markdown(value.get("description"))),
                        "criteria": "\n\n".join(c for c in criteria if c),
                    }
                )
            scheme = {
                "externalId": scheme_id,
                "name": scheme_name,
                "description": f"{scheme_name} values migrated from {self.source_label()}.",
                # Left out, the scheme serializes as classification.<externalId> on contracts and concepts.
                "multiValue": True,
                "classifications": classifications,
            }
            write_yaml(out / "classification-schemes" / f"{scheme_id}.yaml", scheme)
        self.report["counts"]["classificationSchemes"] = len(by_scheme)
        self.report["counts"]["classifications"] = len(self.classifications)

    def classification_props(self, classification_ids):
        """{customProperty: "A, B"} for the classifications of an element."""
        by_property = {}
        for cid in classification_ids or []:
            if cid in self.scheme_of:
                scheme_id, name = self.scheme_of[cid]
                by_property.setdefault(f"classification.{scheme_id}", []).append(name)
            else:
                self.report["danglingReferences"].append({"classification": cid})
        return {k: ", ".join(sorted(set(v))) for k, v in sorted(by_property.items())}

    # glossary ----------------------------------------------------------------------------------------

    def fold_synonyms(self, terms):
        """Synonym clusters where exactly one term has a definition: the others become its synonyms."""
        parent = {t: t for t in terms}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for tid, term in terms.items():
            for other in term.get("synonymIds") or []:
                if other in terms:
                    parent[find(tid)] = find(other)
        clusters = {}
        for tid in terms:
            clusters.setdefault(find(tid), []).append(tid)
        folded = {}
        for members in clusters.values():
            if len(members) < 2:
                continue
            defined = [m for m in members if to_markdown(terms[m].get("definition"))]
            if len(defined) != 1 or self.args.keep_synonym_terms:
                continue
            keeper = defined[0]
            for m in members:
                if m == keeper:
                    continue
                t = terms[m]
                other_links = [x for x in (t.get("broaderIds") or []) + (t.get("relatedIds") or []) if x in terms]
                narrower = [x for x, tt in terms.items() if m in (tt.get("broaderIds") or [])]
                if other_links or narrower or to_markdown(t.get("description")):
                    continue
                folded[m] = keeper
        return folded

    def convert_glossary(self, out):
        terms = {tid: t for tid, t in self.terms.items() if self.included(t, "term")}
        folded = self.fold_synonyms(terms)
        kept = sorted((t for tid, t in terms.items() if tid not in folded), key=lambda t: (t.get("name") or "", t["id"]))
        domains = sorted({t.get("groupId") for t in kept if t.get("groupId")})
        use_groups = self.args.groups == "always" or (self.args.groups == "auto" and len(domains) > 1)

        self.ids.reserve("concepts", [t["id"] for t in kept] + (["group:" + d for d in domains] if use_groups else []))
        group_ids = {}
        if use_groups:
            for d in domains:
                group_ids[d] = self.ids.assign("concepts", "group:" + d, (self.groups.get(d) or {}).get("name") or d)
        for t in kept:
            self.ids.assign("concepts", t["id"], t.get("name"))
        for tid, keeper in folded.items():
            self.ids.alias("concepts", tid, self.ids.get("concepts", keeper))
            self.report["foldedSynonymTerms"].append(
                {"term": terms[tid].get("name"), "sourceId": tid, "into": terms[keeper].get("name"), "concept": self.ids.get("concepts", keeper)}
            )

        # Hierarchy without cycles: follow each broader link only if it does not lead back.
        def reaches(start, target, graph):
            stack, seen = [start], set()
            while stack:
                node = stack.pop()
                if node == target:
                    return True
                if node in seen:
                    continue
                seen.add(node)
                stack.extend(graph.get(node, []))
            return False

        broader = {}
        for t in kept:
            for b in t.get("broaderIds") or []:
                b = folded.get(b, b)
                if b not in terms or b == t["id"]:
                    if b not in terms:
                        self.report["danglingReferences"].append({"term": t.get("name"), "broader": b})
                    continue
                if reaches(b, t["id"], broader):
                    self.report["brokenHierarchyLinks"].append({"term": t.get("name"), "broader": terms[b].get("name")})
                    continue
                broader.setdefault(t["id"], []).append(b)

        # Synonym names: the term's own, the folded terms', and those of synonym terms that stay concepts.
        synonyms = {t["id"]: list(t.get("synonyms") or []) + list(t.get("abbreviations") or []) for t in kept}
        for tid, keeper in folded.items():
            synonyms[keeper].append(terms[tid].get("name"))
        for t in kept:
            for other in t.get("synonymIds") or []:
                if other in terms and other not in folded and other != t["id"]:
                    synonyms[t["id"]].append(terms[other].get("name"))

        concepts = []
        for d in domains if use_groups else []:
            group = self.groups.get(d) or {}
            concepts.append(
                {
                    "concept": group_ids[d],
                    "type": "EntityType",
                    "description": to_markdown(group.get("description")),
                    "annotations": {
                        "ed:label": group.get("name") or d,
                        "ed:entity_type": "GroupType",
                        "ed:owner": self.team_for_group(d),
                        f"{self.source_system()}_domain_id": d,
                        f"{self.source_system()}_url": group.get("url"),
                    },
                }
            )
        related_done = set()
        for t in kept:
            cid = self.ids.get("concepts", t["id"])
            definition = to_markdown(t.get("definition"))
            description = to_markdown(t.get("description"))
            annotations = {
                "ed:label": t.get("name"),
                "ed:entity_type": "Concept",
                "ed:synonyms": sorted({s.strip() for s in synonyms[t["id"]] if s and s.strip() and s.strip() != t.get("name")}),
                "ed:examples": [e for e in (to_markdown(x) for x in t.get("examples") or []) if e],
                "ed:owner": self.team_for_group(t.get("groupId")),
            }
            if (t.get("status") or "").lower() in OBSOLETE_STATUSES:
                annotations["ed:status"] = "deprecated"
            annotations.update({f"ed:{k}": v for k, v in self.classification_props(t.get("classificationIds")).items()})
            if definition and description and description != definition:
                annotations["skos:scopeNote"] = description
            system = self.source_system()
            annotations.update(
                {
                    f"{system}_asset_id": t["id"],
                    f"{system}_url": t.get("url"),
                    f"{system}_type": t.get("type"),
                    f"{system}_status": t.get("status"),
                }
            )
            relationships = []
            if use_groups and t.get("groupId") in group_ids:
                group = group_ids[t["groupId"]]
                relationships.append(
                    {
                        "name": "member_of",
                        "roles": [{"concept": group}],
                        "multiplicity": "ManyToOne",
                        "verbalizes": ["{%s} is a member of {%s}" % (cid, group)],
                        "annotations": {"ed:relationship_type": "memberOf"},
                    }
                )
            for r in sorted(t.get("relatedIds") or []):
                r = folded.get(r, r)
                if r not in terms or r == t["id"]:
                    if r not in terms:
                        self.report["danglingReferences"].append({"term": t.get("name"), "related": r})
                    continue
                pair = tuple(sorted((t["id"], r)))
                if pair in related_done:
                    continue
                related_done.add(pair)
                other = self.ids.get("concepts", r)
                relationships.append(
                    {
                        "name": f"related_{other}",
                        "roles": [{"concept": other}],
                        "verbalizes": ["{%s} is related to {%s}" % (cid, other)],
                        "annotations": {"ed:relationship_type": "related"},
                    }
                )
            concepts.append(
                {
                    "concept": cid,
                    "type": "EntityType",
                    "description": definition or description,
                    "extends": sorted(self.ids.get("concepts", b) for b in broader.get(t["id"], [])),
                    "annotations": annotations,
                    "relationships": relationships,
                }
            )
        namespace_team = self.args.namespace_team
        document = {
            "version": OSSIE_VERSION,
            "name": self.args.namespace,
            "description": f"Business glossary migrated from {self.source_label()}.",
            "annotations": {
                "ed:display_name": self.args.namespace_name or self.args.namespace,
                "ed:owner": namespace_team,
                "ed:rdf_standards": ["skos"],
            },
            "prefixes": {"ed": ED_PREFIX_IRI, "skos": "http://www.w3.org/2004/02/skos/core#"},
            "ontology": concepts,
        }
        write_yaml(out / "glossary" / f"{self.args.namespace}.yaml", document)
        self.report["counts"]["concepts"] = len(kept)
        self.report["counts"]["groups"] = len(group_ids)
        self.report["counts"]["synonymTermsFolded"] = len(folded)

    def concept_link(self, term_id):
        cid = self.ids.get("concepts", term_id)
        if not cid:
            return None
        if self.args.semantics_base:
            return {"type": "semantics", "url": self.args.semantics_base.rstrip("/") + "/" + cid}
        return None

    # marketplace items -------------------------------------------------------------------------------

    def convert_items(self, out):
        items = sorted((i for i in self.items.values() if self.included(i, "item")), key=lambda i: (i.get("name") or "", i["id"]))
        self.ids.reserve("dataproducts", [i["id"] for i in items])
        for item in items:
            self.ids.assign("dataproducts", item["id"], item.get("name"))
        system = self.source_system()
        for item in items:
            product_id = self.ids.get("dataproducts", item["id"])
            contract_id = product_id
            team = self.team_for_group(item.get("groupId"))
            tables = sorted(item.get("tables") or [], key=lambda t: (t.get("name") or "", t["id"]))
            if not tables:
                self.report["itemsWithoutTables"].append({"item": item.get("name"), "sourceId": item["id"]})
            members = self.members_of(item.get("responsibilities"), f"item {item.get('name')}")
            schema = []
            for table in tables:
                properties = []
                columns = sorted(table.get("columns") or [], key=lambda c: (c.get("position") if c.get("position") is not None else 10**6, c.get("name") or ""))
                for column in columns:
                    links = [self.concept_link(t) for t in column.get("termIds") or []]
                    properties.append(
                        {
                            "name": column.get("name"),
                            "physicalName": column.get("name"),
                            "logicalType": logical_type(column.get("dataType")),
                            "physicalType": column.get("dataType"),
                            "description": to_markdown(column.get("description")),
                            "primaryKey": True if column.get("isPrimaryKey") else None,
                            "required": True if column.get("isNullable") is False else None,
                            "customProperties": [
                                {"property": k, "value": v} for k, v in self.classification_props(column.get("classificationIds")).items()
                            ],
                            "authoritativeDefinitions": [link for link in links if link],
                        }
                    )
                schema.append(
                    {
                        "name": table.get("name"),
                        "physicalName": table.get("name"),
                        "physicalType": "view" if "view" in (table.get("type") or "").lower() else "table",
                        "description": to_markdown(table.get("description")),
                        "customProperties": self.trace(table),
                        "properties": properties,
                    }
                )
            description = to_markdown(item.get("description"))
            contract = {
                "apiVersion": ODCS_API_VERSION,
                "kind": "DataContract",
                "id": contract_id,
                "name": item.get("name"),
                "version": "0.1.0",
                "status": "draft",
                "dataProduct": product_id,
                "description": {"purpose": description},
                "team": {
                    "name": team,
                    "members": [{"username": email, "role": role.lower()} for email, (role, _) in sorted(members.items())],
                },
                "schema": schema,
                "customProperties": self.trace(item),
            }
            product = {
                "apiVersion": ODPS_API_VERSION,
                "kind": "DataProduct",
                "id": product_id,
                "name": item.get("name"),
                "status": "draft",
                "team": {"name": team},
                "description": {"purpose": description},
                "tags": sorted(set(item.get("tags") or [])),
                "outputPorts": [{"name": f"{product_id}_v1", "version": "1", "contractId": contract_id, "description": first_sentence(description)}],
                "authoritativeDefinitions": [link for link in (self.concept_link(t) for t in item.get("termIds") or []) if link],
                "customProperties": self.trace(item, vendor=False),
            }
            # Skeletons are rewritten on every run. The working copies the agent drafts in are created once and
            # never overwritten; compare them with the skeletons to pick up changes in the source.
            for kind, resource_id, body in (("datacontracts", contract_id, contract), ("dataproducts", product_id, product)):
                write_yaml(out / "migration" / "skeletons" / kind / f"{resource_id}.yaml", body)
                draft = out / kind / f"{resource_id}.yaml"
                if draft.exists():
                    self.report["draftsKept"].append(f"{kind}/{resource_id}.yaml")
                else:
                    write_yaml(draft, body)
            context = self.item_context(item, product_id, team)
            # A contract the source already holds as a manifest is the better starting point than the skeleton.
            context["sourceContracts"] = []
            for n, source_id in enumerate(item.get("sourceContractIds") or [], start=1):
                source = self.contracts.get(source_id) or {}
                entry = {"sourceId": source_id, "url": source.get("url")}
                if source.get("manifest"):
                    name = f"{product_id}.yaml" if n == 1 else f"{product_id}-{n}.yaml"
                    (out / "migration" / "source-contracts").mkdir(parents=True, exist_ok=True)
                    (out / "migration" / "source-contracts" / name).write_text(source["manifest"], encoding="utf-8")
                    entry["manifest"] = f"migration/source-contracts/{name}"
                context["sourceContracts"].append(entry)
            write_json(out / "migration" / "items" / f"{product_id}.json", context)
        self.report["counts"]["dataProducts"] = len(items)
        self.report["counts"]["dataContracts"] = len(items)

    def item_context(self, item, product_id, team):
        """Everything the source holds about one item, resolved to Entropy Data ids, for the agent that drafts."""

        def term_ref(tid):
            t = self.terms.get(tid) or {}
            return {"sourceId": tid, "name": t.get("name"), "concept": self.ids.get("concepts", tid), "definition": to_markdown(t.get("definition"))}

        def rule_ref(rid):
            r = self.rules.get(rid)
            if not r:
                self.report["danglingReferences"].append({"qualityRule": rid})
                return {"sourceId": rid}
            return {
                "sourceId": rid,
                "name": r.get("name"),
                "type": r.get("type"),
                "description": to_markdown(r.get("description")),
                "dimension": r.get("dimension"),
                "query": r.get("query"),
                "threshold": r.get("threshold"),
                "status": r.get("status"),
                "url": r.get("url"),
            }

        return {
            "dataProduct": product_id,
            "dataContract": product_id,
            "team": team,
            "source": {k: item.get(k) for k in ("id", "name", "type", "status", "url")},
            "description": to_markdown(item.get("description")),
            "terms": [term_ref(t) for t in item.get("termIds") or []],
            "policies": [
                {"sourceId": p, "policy": self.ids.get("policies", p), "name": (self.policies.get(p) or {}).get("name")}
                for p in item.get("policyIds") or []
            ],
            "classifications": self.classification_props(item.get("classificationIds")),
            "qualityRules": [rule_ref(r) for r in item.get("qualityRuleIds") or []],
            "tables": [
                {
                    "name": table.get("name"),
                    "fullName": table.get("fullName"),
                    "sourceId": table["id"],
                    "qualityRules": [rule_ref(r) for r in table.get("qualityRuleIds") or []],
                    "columns": [
                        {
                            "name": c.get("name"),
                            "dataType": c.get("dataType"),
                            "terms": [term_ref(t) for t in c.get("termIds") or []],
                            "classifications": self.classification_props(c.get("classificationIds")),
                            "qualityRules": [rule_ref(r) for r in c.get("qualityRuleIds") or []],
                        }
                        for c in table.get("columns") or []
                    ],
                }
                for table in item.get("tables") or []
            ],
        }

    def run(self, out):
        self.convert_owners(out)
        self.convert_classifications(out)
        self.convert_policies(out)
        self.convert_glossary(out)
        self.convert_items(out)
        ids = {kind: dict(sorted(mapping.items())) for kind, mapping in sorted(self.ids.current.items())}
        write_json(out / "migration" / "ids.json", ids)
        write_json(out / "migration" / "report.json", self.report)
        return self.report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--catalog", required=True, help="catalog.json written by a source adapter")
    parser.add_argument("--out", required=True, help="migration folder; reruns reuse its migration/ids.json")
    parser.add_argument("--namespace", required=True, help="id of the semantic namespace the glossary goes to")
    parser.add_argument("--namespace-name", help="display name of the namespace")
    parser.add_argument("--namespace-team", help="team that owns the namespace")
    parser.add_argument("--team-map", help='JSON {"<source community id or name>": "<existing team id>"}')
    parser.add_argument("--role-map", help='JSON {"<source role>": "Owner|Steward|Member|..."}, added to the defaults')
    parser.add_argument("--members", help="`entropy-data organization members list -o json`: team members outside it are left out and reported")
    parser.add_argument("--semantics-base", help="UI URL of the namespace, <ui host>/<org>/semantics/<namespace>, for concept links")
    parser.add_argument("--exclude-status", action="append", default=[], help="leave out elements with this source status (repeatable)")
    parser.add_argument("--groups", choices=["auto", "always", "never"], default="auto", help="glossary domains as concept groups")
    parser.add_argument("--keep-synonym-terms", action="store_true", help="keep synonym terms without definition as concepts")
    args = parser.parse_args(argv)

    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    if catalog.get("catalogModel") != 1:
        sys.exit("catalog.json is not catalog model version 1")
    out = Path(args.out)
    for kind in ("owners", "policies", "classification-schemes", "glossary", "migration/items", "migration/source-contracts",
                 "migration/skeletons/dataproducts", "migration/skeletons/datacontracts"):
        # Generated content is rewritten on every run; datacontracts/ and dataproducts/ are kept for the agent's edits.
        target = out / kind
        if target.is_dir():
            for f in target.glob("*"):
                if f.is_file():
                    f.unlink()
    previous = {}
    ids_file = out / "migration" / "ids.json"
    if ids_file.is_file():
        previous = json.loads(ids_file.read_text(encoding="utf-8"))
    report = Converter(catalog, args, previous).run(out)
    print(json.dumps({"out": str(out), "counts": report["counts"]}, indent=2))


if __name__ == "__main__":
    main()
