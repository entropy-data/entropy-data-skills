---
name: collibra-migration
description: "Governance leads and data platform owners. Migrates a data catalog to Entropy Data, starting with Collibra: takes stock of the source (business glossary, communities and owners, policies, classifications, data quality rules, marketplace items) and writes a migration plan; converts glossary, owners, policies, and classifications by script, one to one; drafts one data product and one data contract per marketplace item for the owners to review; and writes everything as YAML that is checked with a dry run and applied only after confirmation, with the glossary in a new namespace or on a branch of an existing one for review. Use when someone wants to move from Collibra to Entropy Data, assess a Collibra instance before a migration, or bring a Collibra glossary, policies, or data products into Entropy Data."
---

# Collibra Migration

**Persona:** governance lead, data platform owner, migration project lead
**Trigger:** a decision to move from Collibra (other catalogs later), or an assessment before that decision
**Output:** an assessment and migration plan; then a migration folder of YAML (teams, policies, classification schemes, the glossary as an ontology document, draft data products and data contracts), checked with a dry run and, after confirmation, written to Entropy Data with the glossary in a new namespace or on a branch of an existing one

Reading the source, the assessment, the conversion, and the checks are read-only. Writes happen in Step 5 only, each after its own confirmation, and never with `--prune`. The agent works on metadata only and reads no table data. What it reads goes to the model provider the agent runs on: if the customer has approved only certain providers, confirm that before Step 1. Data products and contracts land as drafts. The glossary goes into a new namespace directly, or onto a branch that the owner of an existing namespace merges.

## How the skill is built

A source adapter reads the catalog into `catalog.json`, a source-neutral catalog model (documented at the top of `scripts/convert.py`). Everything after that is shared, so another catalog (Alation, Informatica) needs only a new adapter under `sources/<catalog>/`.

| Path | What it does |
|---|---|
| `sources/collibra/collect.py` | Reads Collibra (Output Module, REST fallback) into a raw folder. Read-only |
| `sources/collibra/viewconfigs/`, `model.json` | The Output Module queries, and the metamodel keys they use |
| `sources/collibra/normalize.py` | Raw folder to `catalog.json`, offline |
| `sources/collibra/collibra.md` | Credentials, the queries, fitting a customized metamodel, the offline path. Read it when the source is Collibra |
| `scripts/assess.py` | Counts and coverage for the plan |
| `scripts/convert.py` | `catalog.json` to the migration folder, deterministic, rerunnable |
| `scripts/check.py` | Schema, reference, and collision checks of the folder |
| `scripts/merge_glossary.py` | Merges the converted glossary into a namespace branch |
| `examples/collibra/raw/` | A synthetic Collibra export to try the pipeline without an instance |

Set `SKILL` to this skill's directory. The scripts run with `python3 -I` and the standard library; `check.py` and `merge_glossary.py` need PyYAML (and `check.py` jsonschema): `uv run --with pyyaml --with jsonschema python -I …`.

## Step 0: Connections

1. Entropy Data: follow the `entropy-data-cli` skill, Step 2. A read-only key is enough up to Step 4. Step 5 needs a key that may create teams, policies, data products, namespaces, and namespace branches; classification schemes need an organization admin.
2. Collibra: the credentials come from environment variables (`COLLIBRA_URL` plus a token, an OAuth client, or user and password; see `collibra.md`). Never ask for them in the chat, never print them, never put them on a command line. Ask the user to set them in their own shell, then:

   ```bash
   python3 -I "$SKILL/sources/collibra/collect.py" check
   ```

   If the Output Module does not answer, use `collect --rest` in Step 1. If the agent cannot reach Collibra at all, someone with access runs `collect.py collect` and hands over the raw folder (see "Offline" in `collibra.md`). For a dry run of the pipeline, use `$SKILL/examples/collibra/raw` as the raw folder.

## Step 1: Collect (read-only)

Agree on the scope: all communities, or a few for a pilot (recommended for a first run). Work in a scratch directory outside the user's repository.

```bash
SCRATCH=$(mktemp -d)
python3 -I "$SKILL/sources/collibra/collect.py" collect --out "$SCRATCH/raw" [--community <id> ...]
python3 -I "$SKILL/sources/collibra/normalize.py" --raw "$SCRATCH/raw" --out "$SCRATCH/catalog.json"
```

Read the warnings in `$SCRATCH/raw/collect-meta.json` and `catalog.json`. "Not on this instance" means the metamodel differs from the packaged one: fit a copy of `model.json` as `collibra.md` describes, pass `--model`, and collect again. Ask which asset types the customer's Data Marketplace shows; the default reads Data Products and Data Sets as marketplace items.

## Step 2: Assess and plan (read-only)

```bash
python3 -I "$SKILL/scripts/assess.py" --catalog "$SCRATCH/catalog.json" --out "$SCRATCH/assessment.json"
```

Write the migration plan as Markdown and show it. It has four parts:

1. **Inventory:** the tables `assess.py` prints.
2. **What moves where:** the mapping below, with the counts of this instance.
3. **What stays behind:** asset types with "no home" from the assessment, and everything under "What does not come over" in `collibra.md` (technical metadata and lineage, workflows, Protect and the data quality engine).
4. **Open decisions:** the namespace for the glossary (id, name, owning team; new or existing); communities that should map to existing teams (`--team-map`); roles to map beyond the defaults (`--role-map`); statuses to leave out (for example Rejected); which marketplace items to draft; people who are not yet members of the organization. Data products get no domain: the migration creates plain teams, so the organization assigns domains afterwards, or the agent sets `domain` in the drafts to an existing team of type Domain.

Stop here if the user only wanted the assessment.

| Collibra | Entropy Data | How |
|---|---|---|
| Community, subcommunity | Team, with the parent community's team as parent. Which teams are domains is the organization's decision, after the migration | Script |
| Domain | Its responsibilities add members to the community's team. Several glossary domains become concept groups | Script |
| Owner roles (Owner, Business, Data, Data Product Owner) / steward roles (Steward, Business, Technical, Data Steward) | Team member role Owner / Steward | Script; other roles and group responsibilities are reported |
| Business Term | SKOS concept in a semantic namespace: Definition to description, Description and Note to `skos:scopeNote`, Descriptive Example to `ed:examples`, status Obsolete to `ed:status: deprecated` | Script |
| Synonym, Acronym | `ed:synonyms`; a synonym term without definition or links folds into its term | Script |
| Business Asset groups Business Asset | `extends` (broader concept) | Script |
| Asset related to Asset | Relationship with `ed:relationship_type: related` | Script |
| Policy, Standard, Business Rule | Policy (Markdown content; new policies start as Draft) | Script |
| Data Category, Data Class | Classification schemes "Data Category" and "Data Class"; on concepts and contract fields | Script |
| Data Product, Data Set (marketplace items) | One data product (ODPS) and one data contract (ODCS), status draft | Script skeleton, agent completes |
| Output port, table, column | Output port `<id>_v1`, contract schema with types, keys, required, term links | Script |
| Data Quality Rule | ODCS quality check in the contract | Agent |
| Collibra Data Contract (ODCS manifest) | Starting point for the contract | Agent |
| Asset id and URL | Custom properties `collibraAssetId`, `collibraUrl`; concept annotations `collibra_asset_id`, `collibra_url`; team `links` and `custom` | Script |

## Step 3: Convert (deterministic)

Pick the migration folder with the user, ideally in a Git repository, so every change is a reviewable diff. Collect the organization's current state for the collision checks, into the scratch directory:

```bash
MIGRATION=<folder the user chose>
entropy-data export dir "$SCRATCH/org" --include teams,policies,classification-schemes,dataproducts,datacontracts,semantic-ontology
entropy-data organization members list -o json > "$SCRATCH/members.json"
entropy-data schemas get odcs --custom --file "$SCRATCH/odcs.schema.json"
entropy-data schemas get odps --custom --file "$SCRATCH/odps.schema.json"

python3 -I "$SKILL/scripts/convert.py" --catalog "$SCRATCH/catalog.json" --out "$MIGRATION" \
  --namespace <namespace> --namespace-name "<name>" --namespace-team <team id> \
  --members "$SCRATCH/members.json" --semantics-base "<ui host>/<organization>/semantics/<namespace>" \
  [--team-map team-map.json] [--role-map role-map.json] [--exclude-status Rejected]
```

`--team-map` is a JSON object from community id or name to an existing team id; such communities get no team file. `--members` leaves out team members who are not in the organization (`teams put` would fail) and lists them in `migration/report.json` for an invitation.

The folder: `owners/` (new teams), `policies/`, `classification-schemes/`, `glossary/<namespace>.yaml` (Apache Ossie ontology document), `dataproducts/` and `datacontracts/` (working drafts), and `migration/` (`ids.json`, `report.json`, `items/<id>.json` context per item, `skeletons/`, `source-contracts/`). `apply dir` reads only folders named after a resource kind, so it never sees `owners/`, `glossary/`, or `migration/`.

Ids derive from the names and are pinned to the Collibra ids in `migration/ids.json`: a rerun updates instead of duplicating, and a renamed term keeps its concept id. A rerun rewrites everything except `dataproducts/` and `datacontracts/`, which hold the agent's edits; compare them with `migration/skeletons/` to pick up changes from the source.

Report from `migration/report.json`: synonym terms folded, unmapped roles, group responsibilities, people outside the organization, elements left out by status.

## Step 4: Draft data products and contracts (agent)

For each `migration/items/<id>.json`, complete `datacontracts/<id>.yaml` and `dataproducts/<id>.yaml`:

- If `sourceContracts` names a manifest, it is the owner's earlier ODCS contract: take its description, servers, SLA, and quality checks, and keep the id, team, and schema from the draft.
- Descriptions: business language, one to three sentences, from the Collibra description and the definitions of the linked terms. Fill `usage` and `limitations` only from evidence in the context. Fill missing column descriptions from linked term definitions.
- Quality rules: translate each rule in the context (item, table, and column level) into an ODCS quality entry on the matching table or column:

  | Collibra rule | ODCS quality |
  |---|---|
  | Predicate is a query that counts failing rows | `type: sql`, `query`, `mustBe: 0` |
  | Predicate is a condition rows must meet | `type: sql`, `query: SELECT COUNT(*) FROM <table> WHERE NOT (<condition>)`, `mustBe: 0` |
  | No predicate, but a plain not-null, unique, or allowed-values rule on one column | `type: library`, `metric: nullValues`, `duplicateValues`, or `invalidValues` (with `arguments.validValues`), `mustBe: 0` |
  | Threshold of a linked metric (share of passing rows in percent) | A query for the failing share in percent, `unit: percent`, `mustBeLessOrEqualTo: <100 - threshold>` |
  | Only a text rule | `type: text` with the rule as `description`, or a drafted SQL check |
  | Dimension | `dimension`: Completeness, Accuracy, Consistency, Timeliness, Uniqueness, and Coverage map by name; Validity, Conformity, and Integrity become `conformity` |

  Keep the Collibra rule name in `name` (as a stable snake_case id) and say in `description` which rule it came from. A query from Collibra keeps its text; a query the agent writes is marked as drafted.
- Servers: from the source manifest, or from the asset a platform integration imported (`entropy-data assets list --query <table>`). Otherwise leave them empty and say that contract tests need them.
- Mark every field the agent wrote or changed: a custom property `aiDrafted` on the contract and on the product, with the field paths as a comma-separated `value` and the `description` "Drafted by an AI agent during the migration from Collibra. Review these fields, then remove this property." Keep `status: draft`.

Then check the whole folder:

```bash
uv run --with pyyaml --with jsonschema python -I "$SKILL/scripts/check.py" --folder "$MIGRATION" \
  --odcs-schema "$SCRATCH/odcs.schema.json" --odps-schema "$SCRATCH/odps.schema.json" \
  --existing "$SCRATCH/org" --members "$SCRATCH/members.json"
```

It validates every contract and product against the organization's schemas and checks references (teams, domains, contracts, concept links, classification values) and collisions with what exists (a team file for an existing team, a policy, scheme, product, or concept of the same id that did not come from this migration). Fix every ERROR. Explain each WARN to the user.

## Step 5: Review and write (one confirmation per write)

Show the folder as a tree with counts, the open items from `report.json` and `check.py`, and suggest committing the folder before writing. Mask email addresses in everything shown in the chat. Then write in this order, each step after its own confirmation that names what it creates or changes:

1. **New teams**, one `teams put` per file in `owners/`, only for teams that do not exist (`check.py` reports an existing one as ERROR; `teams put` would replace its members). Never apply a `teams/` folder with `apply dir`: it would remove the members of existing teams.

   ```bash
   entropy-data teams put <team id> --file "$MIGRATION/owners/<team id>.yaml"
   ```

2. **Policies, classification schemes, data products, data contracts.** Dry run first, show its output, and ask for confirmation naming the counts and the ids to create and to update. A classification scheme write replaces the values of that scheme.

   ```bash
   entropy-data apply dir "$MIGRATION" --include policies,classification-schemes,datacontracts,dataproducts --dry-run
   entropy-data apply dir "$MIGRATION" --include policies,classification-schemes,datacontracts,dataproducts
   ```

   Never pass `--prune`, and never include `teams`, `semantic-ontology`, or `semantic-namespaces`.

3. **The glossary.** Check whether the namespace exists (`entropy-data semantics namespaces list -o json`).

   A **new namespace** has nothing to protect, so the glossary goes in directly. Confirm creating the namespace, naming it and the number of concepts:

   ```bash
   entropy-data --timeout 120 semantics namespaces put-yaml <namespace> --file "$MIGRATION/glossary/<namespace>.yaml"
   ```

   The document's root annotations set the namespace's name (`ed:display_name`) and owning team (`ed:owner`). Give the user the namespace's UI link.

   An **existing namespace** gets the glossary on a branch. Never write into it: not with `apply dir`, and not with `put-yaml`, which deletes every concept the document leaves out. Confirm the branch (named for example `collibra-migration-2026-12`) and its content:

   ```bash
   entropy-data semantics branches create <namespace> <branch>
   entropy-data semantics branches yaml <namespace> <branch> --file "$SCRATCH/branch.yaml"
   uv run --with pyyaml python -I "$SKILL/scripts/merge_glossary.py" --base "$SCRATCH/branch.yaml" \
     --add "$MIGRATION/glossary/<namespace>.yaml" --out "$SCRATCH/merged.yaml"
   entropy-data --timeout 120 semantics branches put <namespace> <branch> --file "$SCRATCH/merged.yaml"
   entropy-data semantics branches changes <namespace> <branch> -o json
   ```

   The merge keeps every concept of the branch. It replaces a concept only when it came from the same Collibra asset (a rerun), and reports any clash with a concept of the same id from elsewhere. The changes should list the converted concepts and nothing else. Give the user the UI links from `semantic-namespace-review` Step 6. Never merge: that is the namespace owner's decision. The concept links in the contracts resolve once the branch is merged.

4. **Technical metadata** comes from the platform integrations, not from Collibra. List them with `entropy-data integrations list -o json`. Offer `entropy-data integrations run <id>` for a connected platform only after confirmation. If the platform is not connected yet, that is an owner-level task (see `dataproduct-from-assets`, "Connecting a platform first").

## Step 6: Verify

Contract tests run queries against the real data and publish results that can notify consumers. Offer them per contract that has servers, and run each only after confirmation naming the contract:

```bash
entropy-data datacontracts test <contract id> [--server <server>]
```

For failures, follow `test-failure-root-cause`. Close with a summary: what was written, the namespace or branch to review, the drafts waiting for their owners (every contract and product with `aiDrafted`), the people to invite, and what stayed behind. Delete the scratch directory unless the user wants to keep it.

## Rerunning

Collect and convert again, then check. `apply dir --dry-run` now shows updates for existing ids. The namespace exists now, so the glossary goes on a new branch, merged again: concepts from the same Collibra assets are replaced, and the merge lists concepts that no longer come from the source, for the namespace owner to remove or keep.
