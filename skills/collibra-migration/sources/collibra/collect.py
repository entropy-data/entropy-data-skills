#!/usr/bin/env python3
"""Read a Collibra instance into a raw folder for normalize.py. Read-only: it sends GET requests, and POST
requests only to the Output Module export endpoint, which runs a query and changes nothing.

    python3 -I collect.py check
    python3 -I collect.py collect --out RAW_DIR [--community ID ...] [--rest] [--skip-counts]
    python3 -I collect.py render --out DIR [--community ID ...]

check    signs in and runs a one-row Output Module query.
collect  resolves the ViewConfigs in viewconfigs/ against the metamodel, runs them, and adds asset type
         counts, data classes with their accepted column matches, and the manifests of Collibra data
         contracts. --rest reads the same shape through the REST Core API v2 instead of the Output Module
         (slower, for instances where the Output Module is not available to the account).
render   writes the ViewConfigs with the packaged ids of model.json filled in, for someone with Collibra
         access to run with their own tools; their JSON results go into a raw folder under the same names.

Credentials come from the environment only, and are never printed:
  COLLIBRA_URL                                    for example https://acme.collibra.com
  COLLIBRA_TOKEN                                  a bearer token (JWT from the identity provider), or
  COLLIBRA_CLIENT_ID and COLLIBRA_CLIENT_SECRET   an OAuth client of the instance, or
  COLLIBRA_USERNAME and COLLIBRA_PASSWORD         basic authentication

Standard library only.
"""

import argparse
import base64
import copy
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
VIEWCONFIGS = HERE / "viewconfigs"
SCOPED = ("communities", "domains", "business-terms", "governance-assets", "data-categories", "data-quality-rules", "marketplace-items")


def log(message):
    print(message, file=sys.stderr, flush=True)


# HTTP ------------------------------------------------------------------------------------------------


class Api:
    def __init__(self):
        base = os.environ.get("COLLIBRA_URL", "").strip().rstrip("/")
        if not base:
            sys.exit("COLLIBRA_URL is not set.")
        self.base = base
        self.token = None
        self.token_expires = 0
        if os.environ.get("COLLIBRA_TOKEN"):
            self.mode = "token"
        elif os.environ.get("COLLIBRA_CLIENT_ID") and os.environ.get("COLLIBRA_CLIENT_SECRET"):
            self.mode = "client"
        elif os.environ.get("COLLIBRA_USERNAME") and os.environ.get("COLLIBRA_PASSWORD"):
            self.mode = "basic"
        else:
            sys.exit("No Collibra credentials: set COLLIBRA_TOKEN, COLLIBRA_CLIENT_ID and COLLIBRA_CLIENT_SECRET, or COLLIBRA_USERNAME and COLLIBRA_PASSWORD.")

    def auth_header(self):
        if self.mode == "token":
            return "Bearer " + os.environ["COLLIBRA_TOKEN"].strip()
        if self.mode == "basic":
            raw = f"{os.environ['COLLIBRA_USERNAME']}:{os.environ['COLLIBRA_PASSWORD']}".encode()
            return "Basic " + base64.b64encode(raw).decode()
        # Client credentials tokens live five minutes; renew a minute early.
        if not self.token or time.time() > self.token_expires - 60:
            body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
            secret = f"{os.environ['COLLIBRA_CLIENT_ID']}:{os.environ['COLLIBRA_CLIENT_SECRET']}".encode()
            request = urllib.request.Request(
                self.base + "/rest/oauth/v2/token",
                data=body,
                method="POST",
                headers={"Authorization": "Basic " + base64.b64encode(secret).decode(), "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.loads(response.read())
            self.token = data["access_token"]
            self.token_expires = time.time() + int(data.get("expires_in", 300))
        return "Bearer " + self.token

    def request(self, method, path, params=None, body=None, accept="application/json", raw=False, timeout=600):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(6):
            headers = {"Authorization": self.auth_header(), "Accept": accept}
            if data is not None:
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    payload = response.read()
                    return payload.decode("utf-8") if raw else (json.loads(payload) if payload else None)
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 5:
                    time.sleep(2 ** attempt)
                    continue
                detail = e.read().decode("utf-8", "replace")[:500]
                raise RuntimeError(f"{method} {path} returned {e.code}: {detail}") from None
            except urllib.error.URLError as e:
                if attempt < 5:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f"{method} {path} failed: {e.reason}") from None
        raise RuntimeError(f"{method} {path} failed after retries")

    def get(self, path, **params):
        return self.request("GET", path, params=params)

    def paged(self, path, cursor=True, **params):
        """All results of a paged REST endpoint, by cursor where the endpoint supports it, else by offset."""
        results = []
        if cursor:
            params = dict(params, limit=1000, cursor="")
            while True:
                page = self.get(path, **params)
                results += page.get("results") or []
                if not page.get("nextCursor"):
                    return results
                params["cursor"] = page["nextCursor"]
        offset = 0
        while True:
            page = self.get(path, **dict(params, limit=1000, offset=offset))
            batch = page.get("results") if isinstance(page, dict) else page
            batch = batch or []
            results += batch
            if len(batch) < 1000:
                return results
            offset += 1000

    def output_module(self, view_config):
        return self.request("POST", "/rest/2.0/outputModule/export/json", params={"validationEnabled": "true"}, body=view_config)


# metamodel -------------------------------------------------------------------------------------------


class Metamodel:
    """Resolves the keys of model.json to the ids of this instance."""

    def __init__(self, model, asset_types, attribute_types, relation_types):
        self.model = model
        self.asset_types = asset_types
        self.attribute_types = attribute_types
        self.relation_types = relation_types
        self.unresolved = []
        self.children = {}
        for t in asset_types or []:
            parent = (t.get("parent") or {}).get("id")
            if parent:
                self.children.setdefault(parent, []).append(t["id"])

    @classmethod
    def from_api(cls, api, model):
        return cls(
            model,
            api.paged("/rest/2.0/assetTypes", cursor=False),
            api.paged("/rest/2.0/attributeTypes", cursor=False),
            api.paged("/rest/2.0/relationTypes", cursor=False),
        )

    @classmethod
    def packaged(cls, model):
        """No instance: only the ids model.json carries."""
        return cls(model, None, None, None)

    @staticmethod
    def match(entry, candidates):
        if candidates is None:
            return entry.get("id")
        by = lambda field, value: next((c for c in candidates if value and str(c.get(field) or "").lower() == str(value).lower()), None)
        found = by("id", entry.get("id")) or by("publicId", entry.get("publicId")) or by("name", entry.get("name"))
        return found["id"] if found else None

    def asset_types_for(self, key):
        ids = []
        for entry in self.model["assetTypes"].get(key, []):
            found = self.match(entry, self.asset_types)
            if found:
                ids.append(found)
            else:
                self.unresolved.append(f"asset type {entry.get('name')} ({key})")
        return sorted(set(ids))

    def with_descendants(self, ids):
        result, todo = set(), list(ids)
        while todo:
            current = todo.pop()
            if current not in result:
                result.add(current)
                todo += self.children.get(current, [])
        return result

    def attribute_type(self, key):
        entry = self.model["attributeTypes"].get(key)
        found = self.match(entry, self.attribute_types) if entry else None
        if not found:
            self.unresolved.append(f"attribute type {(entry or {}).get('name', key)}")
        return found

    def relation_type(self, key):
        entry = self.model["relationTypes"].get(key)
        if not entry:
            self.unresolved.append(f"relation type {key}")
            return None
        if self.relation_types is None:
            return entry.get("id")
        found = self.match({"id": entry.get("id"), "publicId": entry.get("publicId")}, self.relation_types)
        if not found:
            low = lambda v: str(v or "").strip().lower()
            for rt in self.relation_types:
                if (
                    low(rt.get("role")) == low(entry.get("role"))
                    and low((rt.get("sourceType") or {}).get("name")) == low(entry.get("head"))
                    and low((rt.get("targetType") or {}).get("name")) == low(entry.get("tail"))
                ):
                    found = rt["id"]
                    break
        if not found:
            self.unresolved.append(f"relation type {entry.get('head')} {entry.get('role')} {entry.get('tail')}")
        return found

    def category_of(self, type_id):
        """Category of an asset type for the assessment: that of its nearest ancestor listed in model.json."""
        by_id = {t["id"]: t for t in self.asset_types or []}
        names = {}
        for category, type_names in self.model.get("categories", {}).items():
            if not category.startswith("_"):
                for name in type_names:
                    names[name.lower()] = category
        seen = set()
        while type_id and type_id not in seen:
            seen.add(type_id)
            t = by_id.get(type_id) or {}
            if (t.get("name") or "").lower() in names:
                return names[t["name"].lower()]
            type_id = (t.get("parent") or {}).get("id")
        return "other"


def resolve(config, meta, scope=None):
    """A ViewConfig with placeholders replaced; nodes whose placeholder does not resolve are dropped.
    Returns None when the root itself cannot resolve."""

    def placeholder(value):
        if not isinstance(value, str) or not value.startswith("${"):
            return value, True
        kind, _, key = value[2:-1].partition(":")
        if kind == "assetTypes":
            ids = meta.asset_types_for(key)
            return ids, bool(ids)
        if kind == "attributeType":
            found = meta.attribute_type(key)
            return found, bool(found)
        if kind == "relationType":
            found = meta.relation_type(key)
            return found, bool(found)
        return value, True  # ${ids} is filled per batch

    def walk(node, strict=False):
        """None means: drop this node. Inside AND/OR every condition must resolve, else the node holding the
        filter is dropped (or, at the root, the whole query)."""
        if isinstance(node, list):
            kept = [walk(x, strict) for x in node]
            if strict and any(x is None for x in kept):
                return None
            return [x for x in kept if x is not None]
        if not isinstance(node, dict):
            return node
        result = {}
        for key, value in node.items():
            if key in ("typeId", "labelId", "values"):
                value, ok = placeholder(value)
                if not ok:
                    return None
                result[key] = value
                continue
            walked = walk(value, strict or key in ("Filter", "AND", "OR", "Field"))
            if key in ("Filter", "AND", "OR", "Field") and walked is None:
                return None
            if walked is None or (isinstance(value, list) and value and not walked):
                continue  # an optional child entity that does not exist on this instance
            result[key] = walked
        return result

    resources = config["ViewConfig"]["Resources"]
    (root_kind, root), = resources.items()
    resolved_root = walk(copy.deepcopy(root))
    if resolved_root is None:
        return None
    if scope:
        alias = {"Community": "communityId", "Domain": "domainCommunityId"}.get(root_kind, root.get("name", "") + "CommunityId")
        condition = {"Field": {"name": alias, "operator": "IN", "values": list(scope), "descendants": True}}
        existing = resolved_root.get("Filter")
        resolved_root["Filter"] = {"AND": ([existing] if existing else []) + [condition]}
    return {"ViewConfig": dict(config["ViewConfig"], Resources={root_kind: resolved_root})}


def fill_ids(config, ids):
    text = json.dumps(config)
    return json.loads(text.replace('"${ids}"', json.dumps(list(ids))))


# Output Module ---------------------------------------------------------------------------------------


def run_output_module(api, config):
    """All root rows of a ViewConfig, paged by displayStart."""
    view = config["ViewConfig"]
    page_size = view.get("displayLength") or 500
    start = 0
    rows = []
    alias = None
    while True:
        page = copy.deepcopy(config)
        page["ViewConfig"]["displayStart"] = start
        page["ViewConfig"]["displayLength"] = page_size
        result = api.output_module(page) or {}
        found = result.get("view") or {}
        batch = []
        for key, value in found.items():
            if isinstance(value, list):
                alias, batch = key, value
                break
        rows += batch
        if len(batch) < page_size:
            return {"view": {alias or "rows": rows}}
        start += page_size


# REST fallback ---------------------------------------------------------------------------------------


class RestReader:
    """Reads the ViewConfigs of this skill through the REST Core API v2 and answers in the shape of the
    Output Module. It understands only what build_viewconfigs.py generates."""

    PROPS = {
        "asset": {"Id": "id", "Signifier": "name", "DisplayName": "displayName"},
        "named": {"Id": "id", "Signifier": "name", "Name": "name", "Description": "description", "GroupName": "name"},
        "user": {"Id": "id", "FirstName": "firstName", "LastName": "lastName", "EmailAddress": "emailAddress"},
        "attribute": {"Value": "value", "BooleanValue": "value", "NumericValue": "value", "LongExpression": "value"},
    }

    def __init__(self, api, meta):
        self.api = api
        self.meta = meta
        self.cache = {}

    def cached(self, key, load):
        if key not in self.cache:
            try:
                self.cache[key] = load()
            except RuntimeError as e:
                log(f"  skipped: {e}")
                self.cache[key] = None
        return self.cache[key]

    def asset(self, asset_id):
        return self.cached(("asset", asset_id), lambda: self.api.get(f"/rest/2.0/assets/{asset_id}"))

    def domain(self, domain_id):
        return self.cached(("domain", domain_id), lambda: self.api.get(f"/rest/2.0/domains/{domain_id}"))

    def attributes(self, asset_id):
        return self.cached(("attributes", asset_id), lambda: self.api.paged("/rest/2.0/attributes", assetId=asset_id)) or []

    def relations(self, asset_id, side):
        param = "sourceId" if side == "SOURCE" else "targetId"
        return self.cached(("relations", side, asset_id), lambda: self.api.paged("/rest/2.0/relations", **{param: asset_id})) or []

    def responsibilities(self, resource_id):
        def load():
            page = self.api.get("/rest/2.0/responsibilities", resourceIds=resource_id, includeInherited="false", limit=1000)
            return page.get("results") or []

        return self.cached(("resp", resource_id), load) or []

    def owner(self, owner):
        if not owner:
            return None, None
        if (owner.get("resourceType") or "").lower() == "user":
            return self.cached(("user", owner["id"]), lambda: self.api.get(f"/rest/2.0/users/{owner['id']}")), None
        return None, self.cached(("group", owner["id"]), lambda: self.api.get(f"/rest/2.0/userGroups/{owner['id']}"))

    def render(self, cfg, kind, entity):
        out = {}
        props = self.PROPS.get(kind, self.PROPS["named"])
        for key, sub in cfg.items():
            if key in ("name", "type", "typeId", "labelId", "Filter", "Order", "stripHtml", "hidden"):
                continue
            if key in props and isinstance(sub, dict) and "name" in sub and len([k for k in sub if k[0].isupper()]) == 0:
                out[sub["name"]] = (entity or {}).get(props[key])
                continue
            for child_cfg in sub if isinstance(sub, list) else [sub]:
                alias = child_cfg.get("name", key)
                out[alias] = [self.render(child_cfg, child_kind, child) for child_kind, child in self.children(key, child_cfg, kind, entity)]
        return out

    def children(self, key, cfg, kind, entity):
        entity = entity or {}
        if key in ("AssetType", "Status", "DomainType"):
            ref = entity.get("type") or {} if key != "Status" else entity.get("status") or {}
            return [("named", ref)] if ref else []
        if key == "Domain":
            ref = entity.get("domain") or {}
            return [("domain", self.domain(ref["id"]) or ref)] if ref.get("id") else []
        if key in ("Community", "ParentCommunity"):
            ref = entity.get("community") or entity.get("parent") or {}
            return [("named", ref)] if ref.get("id") else []
        if key == "Tag":
            tags = self.cached(("tags", entity.get("id")), lambda: self.api.get(f"/rest/2.0/assets/{entity['id']}/tags")) or []
            return [("named", t) for t in tags]
        if key == "Responsibility":
            result = []
            for r in self.responsibilities(entity.get("id")):
                user, group = self.owner(r.get("owner"))
                result.append(("responsibility", {"user": user, "group": group, "role": r.get("role")}))
            return result
        if key in ("User", "Group", "Role"):
            ref = entity.get(key.lower())
            return [("user" if key == "User" else "named", ref)] if ref else []
        if key in ("StringAttribute", "BooleanAttribute", "NumericAttribute"):
            label = cfg.get("labelId")
            return [("attribute", a) for a in self.attributes(entity.get("id")) if (a.get("type") or {}).get("id") == label]
        if key == "Relation":
            side = cfg.get("type", "SOURCE")
            other_key = "target" if side == "SOURCE" else "source"
            allowed = None
            field = (cfg.get("Filter") or {}).get("Field") or {}
            if field.get("operator") == "IN" and isinstance(field.get("values"), list):
                allowed = self.meta.with_descendants(field["values"]) if field.get("descendants") else set(field["values"])
            result = []
            for rel in self.relations(entity.get("id"), side):
                if cfg.get("typeId") and (rel.get("type") or {}).get("id") != cfg["typeId"]:
                    continue
                other = self.asset((rel.get(other_key) or {}).get("id"))
                if not other or (allowed is not None and (other.get("type") or {}).get("id") not in allowed):
                    continue
                result.append(("relation", {"other": other}))
            return result
        if key in ("TargetAsset", "SourceAsset"):
            return [("asset", entity["other"])] if entity.get("other") else []
        return []

    def run(self, config, scope, ids=None):
        (root_kind, root), = config["ViewConfig"]["Resources"].items()
        alias = root.get("name", root_kind)
        if root_kind == "Community":
            entities = self.api.paged("/rest/2.0/communities")
            if scope:
                keep = self.community_tree(entities, scope)
                entities = [c for c in entities if c["id"] in keep]
            return {"view": {alias: [self.render(root, "named", c) for c in sorted(entities, key=lambda c: c["id"])]}}
        if root_kind == "Domain":
            entities = self.api.paged("/rest/2.0/domains")
            if scope:
                keep = self.community_tree(self.api.paged("/rest/2.0/communities"), scope)
                entities = [d for d in entities if (d.get("community") or {}).get("id") in keep]
            return {"view": {alias: [self.render(root, "domain", d) for d in sorted(entities, key=lambda d: d["id"])]}}
        type_ids = find_field(root.get("Filter"), alias + "TypeId") or []
        if ids is not None:
            entities = [a for a in (self.asset(i) for i in ids) if a]
        elif scope:
            entities = []
            for community in scope:
                entities += self.api.paged("/rest/2.0/assets", typeIds=type_ids, communityId=community, sortField="ID")
        else:
            entities = self.api.paged("/rest/2.0/assets", typeIds=type_ids, sortField="ID")
        rows = []
        for n, a in enumerate(sorted({a["id"]: a for a in entities}.values(), key=lambda a: a["id"])):
            if n and n % 100 == 0:
                log(f"  {n} of {len(entities)}")
            rows.append(self.render(root, "asset", a))
        return {"view": {alias: rows}}

    @staticmethod
    def community_tree(communities, roots):
        children = {}
        for c in communities:
            parent = (c.get("parent") or {}).get("id")
            if parent:
                children.setdefault(parent, []).append(c["id"])
        keep, todo = set(), list(roots)
        while todo:
            current = todo.pop()
            if current not in keep:
                keep.add(current)
                todo += children.get(current, [])
        return keep


# collect ---------------------------------------------------------------------------------------------


def find_field(node, name):
    """The values of the filter Field with this alias, anywhere in a Filter tree."""
    if isinstance(node, list):
        for x in node:
            found = find_field(x, name)
            if found is not None:
                return found
        return None
    if not isinstance(node, dict):
        return None
    field = node.get("Field")
    if isinstance(field, dict) and field.get("name") == name:
        return field.get("values")
    for value in node.values():
        found = find_field(value, name)
        if found is not None:
            return found
    return None


def lookup(node, alias):
    """A key of an Output Module result, ignoring case: the module may change the case of an alias."""
    wanted = alias.lower()
    for key, value in node.items():
        if key.lower() == wanted:
            return value
    return None


def nested_ids(result, path):
    """Asset ids at the end of a chain of relation aliases, for example ("itemPortOut", "itemPortOutAsset")."""
    found = set()

    def walk(node, depth):
        if depth == len(path):
            value = lookup(node, path[-1] + "Id")
            if value:
                found.add(value)
            return
        for child in lookup(node, path[depth]) or []:
            if isinstance(child, dict):
                walk(child, depth + 1)

    for rows in result["view"].values():
        for row in rows:
            walk(row, 0)
    return found


def collect(api, args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    model = json.loads(Path(args.model).read_text(encoding="utf-8"))
    log("Reading the metamodel")
    meta = Metamodel.from_api(api, model)
    reader = RestReader(api, meta) if args.rest else None
    warnings = []

    def query(name, ids=None):
        config = json.loads((VIEWCONFIGS / f"{name}.json").read_text(encoding="utf-8"))
        scope = args.community if name in SCOPED else None
        resolved = resolve(config, meta, scope)
        if resolved is None:
            warnings.append(f"{name}: skipped, its asset types do not exist on this instance")
            return {"view": {}}
        if ids is None:
            result = reader.run(resolved, scope) if reader else run_output_module(api, resolved)
        else:
            rows, alias = [], None
            ids = sorted(ids)
            for start in range(0, len(ids), 200):
                batch = ids[start:start + 200]
                part = reader.run(resolved, None, batch) if reader else run_output_module(api, fill_ids(resolved, batch))
                for key, value in part["view"].items():
                    alias = key
                    rows += value
            result = {"view": {alias or name: rows}} if rows else {"view": {}}
        (out / f"{name}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        count = sum(len(v) for v in result["view"].values())
        log(f"{name}: {count}")
        return result

    for name in ("communities", "domains", "business-terms", "governance-assets", "data-categories", "data-quality-rules"):
        query(name)
    items = query("marketplace-items")
    ports = query("item-ports", nested_ids(items, ("itemPortOut", "itemPortOutAsset")))
    table_ids = set()
    for direction in ("Out", "In"):
        table_ids |= nested_ids(items, (f"itemTable{direction}", f"itemTable{direction}Asset"))
        table_ids |= nested_ids(ports, (f"portTable{direction}", f"portTable{direction}Asset"))
    tables = query("item-tables", table_ids)
    column_ids = set()
    for direction in ("Out", "In"):
        column_ids |= nested_ids(items, (f"itemColumn{direction}", f"itemColumn{direction}Asset"))
    columns = query("item-columns", column_ids)

    all_columns = set(column_ids)
    for direction in ("Out", "In"):
        all_columns |= nested_ids(tables, (f"tableColumn{direction}", f"tableColumn{direction}Asset"))
    try:
        classes = api.paged("/rest/catalog/1.0/dataClassification/classifications/bulk", cursor=False)
        (out / "data-classes.json").write_text(json.dumps([{"id": c.get("id"), "name": c.get("name"), "description": c.get("description")} for c in classes], indent=1) + "\n", encoding="utf-8")
        matches = []
        ordered = sorted(all_columns)
        for start in range(0, len(ordered), 100):
            matches += api.paged(
                "/rest/catalog/1.0/dataClassification/classificationMatches/bulk", cursor=False, assetIds=ordered[start:start + 100], statuses=["ACCEPTED"]
            )
        (out / "classification-matches.json").write_text(
            json.dumps([{"asset": {"id": (m.get("asset") or {}).get("id")}, "classification": {"id": (m.get("classification") or {}).get("id")}, "status": m.get("status")} for m in matches], indent=1) + "\n",
            encoding="utf-8",
        )
        log(f"data classes: {len(classes)}, accepted column matches: {len(matches)}")
    except RuntimeError as e:
        warnings.append(f"data classes not read: {e}")

    contract_ids = set()
    for direction in ("Out", "In"):
        contract_ids |= nested_ids(items, (f"itemContract{direction}", f"itemContract{direction}Asset"))
        contract_ids |= nested_ids(ports, (f"portContract{direction}", f"portContract{direction}Asset"))
    if contract_ids:
        (out / "contract-manifests").mkdir(exist_ok=True)
    for contract_id in sorted(contract_ids):
        try:
            manifest = api.request("GET", f"/rest/dataProduct/v1/dataContracts/{contract_id}/activeVersion/manifest", accept="*/*", raw=True)
            (out / "contract-manifests" / f"{contract_id}.yaml").write_text(manifest, encoding="utf-8")
        except RuntimeError as e:
            warnings.append(f"manifest of data contract {contract_id} not read: {str(e)[:200]}")
    if contract_ids:
        log(f"data contract manifests: {len(list((out / 'contract-manifests').glob('*.yaml')))} of {len(contract_ids)}")

    if not args.skip_counts:
        log("Counting assets per asset type")
        counts = []
        for t in meta.asset_types:
            total = 0
            for community in args.community or [None]:
                params = {"typeIds": t["id"], "typeInheritance": "false", "limit": 1, "countLimit": -1}
                if community:
                    params["communityId"] = community
                try:
                    total += (api.get("/rest/2.0/assets", **params) or {}).get("total") or 0
                except RuntimeError as e:
                    warnings.append(f"count of {t.get('name')} failed: {str(e)[:120]}")
            if total:
                counts.append({"id": t["id"], "name": t.get("name"), "count": total, "category": meta.category_of(t["id"])})
        (out / "asset-type-counts.json").write_text(json.dumps(sorted(counts, key=lambda c: -c["count"]), indent=1) + "\n", encoding="utf-8")

    unresolved = sorted(set(meta.unresolved))
    if unresolved:
        warnings.append("not on this instance, left out of the queries: " + "; ".join(unresolved))
    meta_file = {
        "baseUrl": api.base,
        "collectedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "scope": {"communities": args.community or "all"},
        "method": "rest" if args.rest else "output-module",
        "warnings": warnings,
    }
    (out / "collect-meta.json").write_text(json.dumps(meta_file, indent=1) + "\n", encoding="utf-8")
    for w in warnings:
        log("warning: " + w)


def check(api):
    try:
        api.get("/rest/2.0/communities", limit=1)
    except RuntimeError as e:
        sys.exit(f"REST Core API: {e}")
    print(f"REST Core API on {api.base}: signed in ({api.mode}).")
    probe = {"ViewConfig": {"displayStart": 0, "displayLength": 1, "Resources": {"Community": {"name": "community", "Id": {"name": "communityId"}}}}}
    try:
        api.output_module(probe)
        print("Output Module: answers.")
    except RuntimeError as e:
        print(f"Output Module: not available ({str(e)[:200]}). Use collect --rest.")


def render(args):
    model = json.loads(Path(args.model).read_text(encoding="utf-8"))
    meta = Metamodel.packaged(model)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted(VIEWCONFIGS.glob("*.json")):
        config = json.loads(f.read_text(encoding="utf-8"))
        resolved = resolve(config, meta, args.community if f.stem in SCOPED else None)
        if resolved is None:
            print(f"{f.stem}: needs asset type ids that model.json does not carry; run collect instead")
            continue
        (out / f.name).write_text(json.dumps(resolved, indent=2) + "\n", encoding="utf-8")
        print(f"{out / f.name}")
    if meta.unresolved:
        print("Left out, no packaged id known: " + "; ".join(sorted(set(meta.unresolved))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    c = sub.add_parser("collect")
    c.add_argument("--out", required=True)
    c.add_argument("--community", action="append", help="limit to this community and its subcommunities (repeatable)")
    c.add_argument("--rest", action="store_true", help="read through the REST Core API instead of the Output Module")
    c.add_argument("--skip-counts", action="store_true", help="do not count assets per asset type")
    c.add_argument("--model", default=str(HERE / "model.json"))
    r = sub.add_parser("render")
    r.add_argument("--out", required=True)
    r.add_argument("--community", action="append")
    r.add_argument("--model", default=str(HERE / "model.json"))
    args = parser.parse_args(argv)
    if args.command == "render":
        render(args)
        return
    api = Api()
    if args.command == "check":
        check(api)
    else:
        collect(api, args)


if __name__ == "__main__":
    main()
