---
name: dataproduct-from-assets
description: "Data Product Builders. Turns assets that Entropy Data imported from the data platforms (schemas, tables, views, topics, Power BI reports and semantic models) into data products, as the wizard \"Import from Asset\" does: proposes which assets become which data product, checks every proposal with a dry run, and after confirmation creates the data products with their data contracts. Use when someone wants to create data products from existing tables or schemas, import a data platform into Entropy Data, onboard a schema, or act on ungoverned assets that the unmanaged-data-finder skill reported."
---

# Data Products from Assets

**Persona:** data product owner, data engineer, data platform owner
**Trigger:** after connecting a data platform, or when ungoverned tables should become data products
**Output:** a reviewed import plan and, after confirmation, draft data products with data contracts built from the assets' columns

Finding assets and the dry runs are read-only. The import is the only write: it needs the user's confirmation, naming every data product, and a key that may add data products and data contracts for the owning team. The import never changes an existing data product or data contract.

## Step 0: Connection

Follow the `entropy-data-cli` skill, Step 2. Then check that the CLI and the server know the import:

```bash
entropy-data dataproducts import-from-assets --help
```

The command came with CLI 0.3.35. If it is missing, upgrade the CLI (`uv tool upgrade entropy-data`). If a dry run in Step 4 answers 404 for the endpoint, the Entropy Data installation is older than the import API: say so and stop.

## Step 1: Find the assets

Start from what the user named: a platform, a schema, tables, or the ungoverned assets of an `unmanaged-data-finder` report. Browse the catalog with filters, in pages of 1000 until a page is empty:

```bash
entropy-data assets list --source snowflake --type snowflake_schema -o json            # the schemas of a platform
entropy-data assets list --source snowflake --query sales -o json                      # by name, type, description
entropy-data assets list --integration <asset import externalId> -o json               # everything one import brought in
entropy-data integrations list -o json                                                  # the asset imports, for --integration
```

An asset has `id`, `info` (`source`, `type`, `name`, `qualifiedName`, `status`, often `owner`, a team id), `columns`, and `relationships[]` (`relationshipType` such as `parent` or `uses`, with `assetId`). Build the hierarchy from `parent` relationships. Types are platform-specific (`snowflake_schema`, `snowflake_table`, `databricks_view`, `bigquery_dataset`, `kafka_topic`, `powerbi_semantic_model`, `powerbi_report`): inspect a few assets to learn the types of this organization.

If the organization has no assets of the platform, the platform is not connected yet. Connecting it is a separate, owner-level task (see "Connecting a platform first" at the end). Do not start it unasked.

## Step 2: Leave out what is already a data product

The import does not refuse an asset that another data product already covers, so check first. Follow "Collecting data at scale" in the `entropy-data-cli` skill with `--include dataproducts,datacontracts,teams`, and build the governed set as `unmanaged-data-finder` Step 2 does: asset ids in the `customProperties` entry with `property: assets` on data products and their output ports, and contract locations that match an asset. Drop governed assets from the candidates and say how many were dropped and which data product covers them.

## Step 3: Propose the data products

One import is one data product with one output port. What can be one import:

| Selection | Becomes |
|---|---|
| A schema, dataset, or database | A data product over all its tables, with one data contract that has a model per table. The default: prefer it over naming the tables. |
| Tables and views of one schema | A data product over these tables only. Use it to split a schema that mixes business entities or owners. |
| One Power BI report, or one Power BI semantic model | An active data product without a data contract. Related reports or the used model can be imported with it (Step 4). |
| One Snowflake semantic view, or one Databricks metric view | A data product with a data contract and a semantic model converted from the view's definition. |
| One Kafka or Redpanda topic | A data product over the topic. |

Not importable: tables of different schemas together, a Power BI artifact or a semantic view together with other assets, and containers above a schema (a catalog, a workspace, a folder). The dry run names the reason.

For each proposed data product decide:

- **Owner:** the id of an existing team. Take the asset's `info.owner` when it is set and the team exists; otherwise the team that owns neighboring data products of the same schema or entity; otherwise ask. Never invent a team. A team-scoped key can only import for its own team.
- **ID and name:** left out, the ID is derived from the asset's name (`ORDERS` becomes `orders`) and the name is the asset's name. Propose a business name where the technical one is cryptic, and an ID in the style of the organization's existing data products. The data contract gets the same ID.
- **Type:** left out, the organization's default data product type. Name another only when the user says so (`entropy-data settings dataproduct-types get` lists them).

Skip scratch-looking assets (`tmp`, `test`, `bak`, a date suffix) unless the user names them.

## Step 4: Check every proposal with a dry run

```bash
entropy-data dataproducts import-from-assets --asset <asset id> --owner <team id> --dry-run -o json
entropy-data dataproducts import-from-assets --asset <table id> --asset <table id> --owner <team id> --id <id> --name "<name>" --dry-run -o json
```

A dry run writes nothing and runs every check of the import, including the permissions of the API key. It returns `dataProduct` (`id`, `name`, `owner`, `type`, `status`), `dataContractId` (missing for Power BI), `semanticModelSourceAsset` (when a semantic model would be created too), `outputPortAssets` (the tables of a schema), and `relatedAssets`.

It fails with exit 1 and a reason on stderr. Fix the proposal and run it again:

| Status | Meaning | What to do |
|---|---|---|
| 400 | The selection cannot be one data product, an asset type cannot be imported, an asset has no columns, or the team is unknown | Split or change the selection as the message says; leave out tables without columns and say so |
| 403 | The key may not add a data product, data contract, or semantic model for that team | Report it; the user needs another key or another owner |
| 404 | An asset id does not exist | Re-read the asset list; ids are case-sensitive |
| 409 | A data product or data contract with that ID exists | Propose another `--id`, or drop the proposal if that data product already covers the assets |
| 422 | The ID is not valid, or does not match the ID pattern of the data product type | Use an ID that fits the message |

**Power BI.** `relatedAssets` lists the related artifacts that are still without a data product: the semantic model a report uses, or the reports that use a semantic model, each with the `dataProductId` it would get. They are imported only when named with `--related-asset <asset id>` (repeatable), as data products of their own with the same owner, linked to the selection by an access agreement. Propose them to the user; do not add them silently. An entry with `skipped: true` would be left out because a data product with its ID exists.

## Step 5: Present the plan

One row per data product: the assets (and for a schema, how many tables), the data product ID, name, owner, type, and status, the data contract ID, whether a semantic model comes with it, and the related Power BI artifacts with a recommendation each. List separately what was left out and why (already governed, no columns, scratch data, refused by the dry run).

Say what an import does: data products are created as **drafts with private visibility** (active for Microsoft Fabric), each with a data contract generated from the assets' columns, types, and descriptions. Nothing is tested and nobody is notified.

Ask which to import: all, some, or none. Stop here if the user only wanted the plan.

## Step 6: Import (only with confirmation)

Run the confirmed proposals one by one, each with the ID and name of its dry run, so that the result is what the user approved (an organization that generates IDs would otherwise create a new one):

```bash
entropy-data dataproducts import-from-assets --asset <asset id> --owner <team id> --id <id> --name "<name>" -o json
```

Check the exit code of each. A 409 now means someone created the ID in the meantime: report it and continue with the others. Do not retry a failed import with another ID without asking. Each import is all or nothing, also with its related assets, but imports that succeeded before a failure stay: report exactly which data products exist.

## Step 7: Hand over

List the created data products with their UI paths (`/<vanityUrl>/dataproducts/<id>`, see "Links" in the `entropy-data-cli` skill), their data contracts, and what was skipped. Then name the next steps for the owners, and do none of them unasked:

- Describe the purpose and add terms of use, tags, and classifications: `entropy-data dataproducts get <id> -o yaml`, edit, `dataproducts put`; the same with `datacontracts`.
- Add quality rules and run the first contract test (`datacontracts test`), which needs the platform credentials of the team.
- Set the status to active and make the data product visible once it is ready for consumers.

## Connecting a platform first

Only when the user asks to connect a data platform, and only as an organization owner or with a key that may edit asset imports. Credentials never go through the conversation: the user writes the credential file themselves, and you never read it.

1. Write the configuration file with the user: `configuration` with `source` (for example `snowflake`, `databricks`, `bigquery`, `postgres`), `name`, `scheduleExpression` (a cron expression such as `0 0 2 * * ?`), optional `filters`, and `assetOwnerTeamExternalId`. Take the filter names from the Entropy Data documentation of that platform's asset import, or ask the user; do not guess them. Without `filters`, the import reads everything the credential can see.
2. The user creates the credential file (`type` and `details` of the provider) outside the repository and tells you its path.
3. Show the commands, then run them after confirmation:

   ```bash
   entropy-data integrations test <externalId> --file <configuration file> --credential-file <credential file>
   entropy-data integrations put <externalId> --file <configuration file> --credential-file <credential file>
   entropy-data integrations run <externalId> --wait
   ```

   `integrations test` stores nothing and exits with 1 when the platform refuses the credential: report its message and stop before `put`. Never run `integrations get`.
4. Continue with Step 1 once the run has finished with `SUCCESS`.
