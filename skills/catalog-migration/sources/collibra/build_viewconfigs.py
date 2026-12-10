#!/usr/bin/env python3
"""Write the Output Module ViewConfigs in viewconfigs/. A maintainer tool: the JSON files are checked in.

    python3 -I build_viewconfigs.py

Every alias in a ViewConfig has to be unique, so aliases follow the path through the query: an entity node
is named after its path (`term`, `termSynonymOut`, `termSynonymOutAsset`) and each property after its node
(`termId`, `termSynonymOutAssetName`). normalize.py reads the results with the same convention.

Placeholders name entries of model.json. collect.py resolves them against the metamodel of the instance
before a query runs:
  "${assetTypes:businessTerm}"   ids of the asset types of model.json assetTypes.businessTerm (for "values")
  "${attributeType:definition}"  id of model.json attributeTypes.definition (for "labelId")
  "${relationType:synonym}"      id of model.json relationTypes.synonym (for "typeId")
  "${ids}"                       asset ids found by an earlier query, in batches
A node whose placeholder does not resolve is left out of the query, and collect.py says so.
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "viewconfigs"


def asset_core(p):
    return {
        "Id": {"name": f"{p}Id"},
        "Signifier": {"name": f"{p}FullName"},
        "DisplayName": {"name": f"{p}Name"},
        "AssetType": {"name": f"{p}Type", "Id": {"name": f"{p}TypeId"}, "Signifier": {"name": f"{p}TypeName"}},
    }


def asset_full(p):
    node = asset_core(p)
    node["Status"] = {"name": f"{p}Status", "Signifier": {"name": f"{p}StatusName"}}
    node["Domain"] = {
        "name": f"{p}Domain",
        "Id": {"name": f"{p}DomainId"},
        "Name": {"name": f"{p}DomainName"},
        "Community": {"name": f"{p}Community", "Id": {"name": f"{p}CommunityId"}},
    }
    node["Tag"] = {"name": f"{p}Tag", "Name": {"name": f"{p}TagName"}}
    node["Responsibility"] = responsibility(p)
    return node


def responsibility(p):
    # One node with both User and Group: the form the Output Module guide recommends for performance.
    return {
        "name": f"{p}Resp",
        "User": {
            "name": f"{p}RespUser",
            "Id": {"name": f"{p}RespUserId"},
            "FirstName": {"name": f"{p}RespUserFirstName"},
            "LastName": {"name": f"{p}RespUserLastName"},
            "EmailAddress": {"name": f"{p}RespUserEmail"},
        },
        "Group": {"name": f"{p}RespGroup", "Id": {"name": f"{p}RespGroupId"}, "GroupName": {"name": f"{p}RespGroupName"}},
        "Role": {"name": f"{p}RespRole", "Signifier": {"name": f"{p}RespRoleName"}},
    }


def string_attributes(p, *pairs):
    """pairs of (alias suffix, model.json attributeTypes key)."""
    return [
        {"name": f"{p}{suffix}", "labelId": f"${{attributeType:{key}}}", "Value": {"name": f"{p}{suffix}Value"}}
        for suffix, key in pairs
    ]


def typed_relations(p, suffix, key, directions=("Out", "In"), extra=None):
    """Relations of one relation type. Out follows it from head to tail (the asset is the source), In the other way."""
    result = []
    for direction, side, child in (("Out", "SOURCE", "TargetAsset"), ("In", "TARGET", "SourceAsset")):
        if direction not in directions:
            continue
        r = f"{p}{suffix}{direction}"
        target = asset_core(f"{r}Asset")
        if extra:
            target.update(extra(f"{r}Asset"))
        result.append({"name": r, "type": side, "typeId": f"${{relationType:{key}}}", child: {"name": f"{r}Asset", **target}})
    return result


def relations_to_types(p, suffix, key, extra=None):
    """Relations of any relation type, both directions, to assets of model.json assetTypes[key] and their subtypes."""
    result = []
    for direction, side, child in (("Out", "SOURCE", "TargetAsset"), ("In", "TARGET", "SourceAsset")):
        r = f"{p}{suffix}{direction}"
        target = asset_core(f"{r}Asset")
        if extra:
            target.update(extra(f"{r}Asset"))
        result.append(
            {
                "name": r,
                "type": side,
                child: {"name": f"{r}Asset", **target},
                "Filter": {"Field": {"name": f"{r}AssetTypeId", "operator": "IN", "values": f"${{assetTypes:{key}}}", "descendants": True}},
            }
        )
    return result


def root(p, key, node, page=500, by_ids=False):
    conditions = [{"Field": {"name": f"{p}TypeId", "operator": "IN", "values": f"${{assetTypes:{key}}}", "descendants": True}}]
    if by_ids:
        conditions.append({"Field": {"name": f"{p}Id", "operator": "IN", "values": "${ids}"}})
    return {
        "ViewConfig": {
            "displayStart": 0,
            "displayLength": page,
            "Resources": {
                "Asset": {
                    "name": p,
                    **node,
                    "Filter": {"AND": conditions},
                    "Order": [{"Field": {"name": f"{p}Id", "order": "ASC"}}],
                }
            },
        }
    }


def communities():
    p = "community"
    return {
        "ViewConfig": {
            "displayStart": 0,
            "displayLength": 1000,
            "Resources": {
                "Community": {
                    "name": p,
                    "Id": {"name": f"{p}Id"},
                    "Name": {"name": f"{p}Name"},
                    "Description": {"name": f"{p}Description"},
                    "ParentCommunity": {"name": f"{p}Parent", "Id": {"name": f"{p}ParentId"}},
                    "Responsibility": responsibility(p),
                    "Order": [{"Field": {"name": f"{p}Id", "order": "ASC"}}],
                }
            },
        }
    }


def domains():
    p = "domain"
    return {
        "ViewConfig": {
            "displayStart": 0,
            "displayLength": 1000,
            "Resources": {
                "Domain": {
                    "name": p,
                    "Id": {"name": f"{p}Id"},
                    "Name": {"name": f"{p}Name"},
                    "Description": {"name": f"{p}Description"},
                    "DomainType": {"name": f"{p}DomainType", "Signifier": {"name": f"{p}DomainTypeName"}},
                    "Community": {"name": f"{p}Community", "Id": {"name": f"{p}CommunityId"}},
                    "Responsibility": responsibility(p),
                    "Order": [{"Field": {"name": f"{p}Id", "order": "ASC"}}],
                }
            },
        }
    }


def business_terms():
    p = "term"
    node = asset_full(p)
    node["StringAttribute"] = string_attributes(p, ("Definition", "definition"), ("Description", "description"), ("Example", "example"), ("Note", "note"))
    node["Relation"] = (
        typed_relations(p, "Synonym", "synonym")
        # Business Asset groups Business Asset: the head is the broader term, the tail the narrower one.
        + typed_relations(p, "Groups", "broader")
        + typed_relations(p, "Related", "related")
        + typed_relations(p, "Acronym", "acronym", directions=("Out",))
        + relations_to_types(p, "Category", "dataCategory")
    )
    return root(p, "businessTerm", node)


def governance_assets():
    p = "policy"
    node = asset_full(p)
    node["StringAttribute"] = string_attributes(p, ("Description", "description"), ("Rule", "rule"))
    node["Relation"] = relations_to_types(p, "Governance", "governance") + relations_to_types(p, "Governs", "governed")
    return root(p, "policy", node)


def data_categories():
    p = "category"
    node = asset_full(p)
    node["StringAttribute"] = string_attributes(p, ("Definition", "definition"), ("Description", "description"))
    node["Relation"] = typed_relations(p, "Groups", "broader")
    return root(p, "dataCategory", node)


def data_quality_rules():
    p = "rule"
    node = asset_full(p)
    node["StringAttribute"] = string_attributes(p, ("Description", "description"), ("Predicate", "predicate"), ("Rule", "rule"))
    node["Relation"] = (
        relations_to_types(p, "Dimension", "dataQualityDimension")
        + relations_to_types(p, "Target", "ruleTarget")
        + relations_to_types(
            p,
            "Metric",
            "dataQualityMetric",
            extra=lambda a: {"NumericAttribute": [{"name": f"{a}Threshold", "labelId": "${attributeType:threshold}", "NumericValue": {"name": f"{a}ThresholdValue"}}]},
        )
    )
    return root(p, "dataQualityRule", node)


def column_node(a):
    return {
        "StringAttribute": string_attributes(a, ("Description", "description"), ("DataType", "technicalDataType")),
        "BooleanAttribute": [
            {"name": f"{a}PrimaryKey", "labelId": "${attributeType:isPrimaryKey}", "BooleanValue": {"name": f"{a}PrimaryKeyValue"}},
            {"name": f"{a}Nullable", "labelId": "${attributeType:isNullable}", "BooleanValue": {"name": f"{a}NullableValue"}},
            {"name": f"{a}Pii", "labelId": "${attributeType:pii}", "BooleanValue": {"name": f"{a}PiiValue"}},
        ],
        "NumericAttribute": [{"name": f"{a}Position", "labelId": "${attributeType:columnPosition}", "NumericValue": {"name": f"{a}PositionValue"}}],
        "Relation": relations_to_types(a, "Term", "businessTerm")
        + relations_to_types(a, "Category", "dataCategory")
        + relations_to_types(a, "Rule", "dataQualityRule"),
    }


def marketplace_items():
    p = "item"
    node = asset_full(p)
    node["StringAttribute"] = string_attributes(p, ("Description", "description"), ("Definition", "definition"))
    # Shallow on purpose: output ports, tables and columns are read by id in item-ports, item-tables and
    # item-columns, which keeps every query small.
    node["Relation"] = (
        typed_relations(p, "Port", "outputPort", directions=("Out",))
        + relations_to_types(p, "Table", "table")
        + relations_to_types(p, "Column", "column")
        + relations_to_types(p, "Term", "businessTerm")
        + relations_to_types(p, "Policy", "policy")
        + relations_to_types(p, "Category", "dataCategory")
        + relations_to_types(p, "Rule", "dataQualityRule")
        + relations_to_types(p, "Contract", "dataContract")
    )
    return root(p, "marketplaceItem", node, page=200)


def item_ports():
    p = "port"
    node = asset_core(p)
    node["Relation"] = relations_to_types(p, "Table", "table") + relations_to_types(p, "Contract", "dataContract")
    return root(p, "dataProductPort", node, page=200, by_ids=True)


def item_tables():
    p = "table"
    node = asset_core(p)
    node["StringAttribute"] = string_attributes(p, ("Description", "description"))
    node["Relation"] = relations_to_types(p, "Column", "column", extra=column_node) + relations_to_types(p, "Rule", "dataQualityRule")
    return root(p, "table", node, page=50, by_ids=True)


def item_columns():
    p = "column"
    node = asset_core(p)
    node.update(column_node(p))
    node["Relation"] = node["Relation"] + relations_to_types(p, "Table", "table")
    return root(p, "column", node, page=500, by_ids=True)


FILES = {
    "communities": communities,
    "domains": domains,
    "business-terms": business_terms,
    "governance-assets": governance_assets,
    "data-categories": data_categories,
    "data-quality-rules": data_quality_rules,
    "marketplace-items": marketplace_items,
    "item-ports": item_ports,
    "item-tables": item_tables,
    "item-columns": item_columns,
}


def main():
    OUT.mkdir(exist_ok=True)
    for name, build in FILES.items():
        (OUT / f"{name}.json").write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
        print(f"viewconfigs/{name}.json")


if __name__ == "__main__":
    main()
