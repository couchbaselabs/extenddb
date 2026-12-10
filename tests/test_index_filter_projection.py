# Copyright 2026 ExtendDB contributors
# SPDX-License-Identifier: Apache-2.0
"""A Query of a secondary index may filter only on attributes the index projects.

A Query reads the index, so a ``FilterExpression`` (or legacy ``QueryFilter``)
that names an attribute a ``KEYS_ONLY`` or ``INCLUDE`` index does not project
is refused, for a global and a local index alike. The message lists the
top-level attributes, sorted. A Scan of the index is not refused: its filter is
evaluated against the index rows.
"""

from __future__ import annotations

import time

import pytest
from botocore.exceptions import ClientError

from conftest import scoped_table

REFUSED = "One or more parameter values were invalid: Secondary index {} does not project one or more filter attributes: [{}]"
ITEM = {
    "pk": {"S": "p"},
    "sk": {"N": "1"},
    "b": {"S": "x"},
    "c": {"S": "c"},
    "a": {"S": "aa"},
    "d": {"S": "dd"},
    "m": {"M": {"x": {"S": "mx"}}},
}


def _hash(name: str) -> dict:
    return {"AttributeName": name, "KeyType": "HASH"}


@pytest.fixture(scope="module")
def indexed_table(dynamodb_client):
    """``pk`` S + ``sk`` N; GSI ``gsi_keys`` (``b``, KEYS_ONLY), GSI ``gsi_incl``
    (``b``, INCLUDE ``a``, ``m``), LSI ``lsi_incl`` (``pk``, ``c``, INCLUDE ``a``);
    one item."""
    with scoped_table(
        dynamodb_client,
        attribute_definitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "N"},
            {"AttributeName": "b", "AttributeType": "S"},
            {"AttributeName": "c", "AttributeType": "S"},
        ],
        key_schema=[_hash("pk"), {"AttributeName": "sk", "KeyType": "RANGE"}],
        LocalSecondaryIndexes=[
            {
                "IndexName": "lsi_incl",
                "KeySchema": [_hash("pk"), {"AttributeName": "c", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["a"]},
            }
        ],
        GlobalSecondaryIndexes=[
            {"IndexName": "gsi_keys", "KeySchema": [_hash("b")], "Projection": {"ProjectionType": "KEYS_ONLY"}},
            {
                "IndexName": "gsi_incl",
                "KeySchema": [_hash("b")],
                "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["a", "m"]},
            },
        ],
    ) as table:
        dynamodb_client.put_item(TableName=table, Item=ITEM)
        yield table


def _query(client, table, index, **kw):
    hash_name, hash_value = ("pk", "p") if index.startswith("lsi") else ("b", "x")
    values = {":h": {"S": hash_value}, **kw.pop("values", {})}
    return client.query(
        TableName=table,
        IndexName=index,
        KeyConditionExpression=f"{hash_name} = :h",
        ExpressionAttributeValues=values,
        **kw,
    )


def _refused(excinfo, index, attrs):
    err = excinfo.value.response["Error"]
    assert err["Code"] == "ValidationException"
    assert err["Message"] == REFUSED.format(index, attrs)


@pytest.mark.parametrize(
    ("index", "kw", "attrs"),
    [
        ("gsi_keys", {"FilterExpression": "attribute_exists(d) AND a = :a", "values": {":a": {"S": "aa"}}}, "a, d"),
        ("gsi_keys", {"FilterExpression": "attribute_exists(m.x)"}, "m"),
        ("gsi_keys", {"FilterExpression": "attribute_exists(#n)", "ExpressionAttributeNames": {"#n": "d"}}, "d"),
        ("gsi_keys", {"FilterExpression": "attribute_exists(c)"}, "c"),
        ("gsi_keys", {"FilterExpression": "attribute_exists(d)", "Select": "COUNT"}, "d"),
        ("gsi_incl", {"FilterExpression": "attribute_exists(d)"}, "d"),
        ("lsi_incl", {"FilterExpression": "attribute_exists(d)"}, "d"),
        ("lsi_incl", {"FilterExpression": "attribute_exists(d)", "ProjectionExpression": "d"}, "d"),
        ("lsi_incl", {"FilterExpression": "attribute_exists(b)"}, "b"),
    ],
    ids=["keys-two-sorted", "keys-nested", "keys-name-ref", "keys-other-index-key", "keys-count",
         "incl-gsi", "incl-lsi", "lsi-projection-names-it-too", "lsi-gsi-key"],
)
def test_query_filter_on_an_unprojected_attribute_is_refused(dynamodb_client, indexed_table, index, kw, attrs):
    with pytest.raises(ClientError) as excinfo:
        _query(dynamodb_client, indexed_table, index, **kw)
    _refused(excinfo, index, attrs)


def test_legacy_query_filter_is_refused_alike(dynamodb_client, indexed_table):
    with pytest.raises(ClientError) as excinfo:
        dynamodb_client.query(
            TableName=indexed_table,
            IndexName="gsi_keys",
            KeyConditions={"b": {"ComparisonOperator": "EQ", "AttributeValueList": [{"S": "x"}]}},
            QueryFilter={"d": {"ComparisonOperator": "NOT_NULL"}},
        )
    _refused(excinfo, "gsi_keys", "d")


def _items_eventually(fn, want: int):
    # A GSI is updated asynchronously: give the item a moment to arrive.
    for _ in range(40):
        items = fn()["Items"]
        if len(items) >= want:
            return items
        time.sleep(0.25)
    return items


def test_query_filter_on_projected_attributes_is_answered(dynamodb_client, indexed_table):
    items = _items_eventually(
        lambda: _query(
            dynamodb_client,
            indexed_table,
            "gsi_incl",
            FilterExpression="a = :a AND attribute_exists(m.x) AND attribute_exists(pk) AND sk > :z",
            values={":a": {"S": "aa"}, ":z": {"N": "0"}},
        ),
        1,
    )
    assert [{k: v for k, v in i.items() if k in ("pk", "a")} for i in items] == [{"pk": ITEM["pk"], "a": ITEM["a"]}]


def test_query_of_the_base_table_filters_on_anything(dynamodb_client, indexed_table):
    items = dynamodb_client.query(
        TableName=indexed_table,
        KeyConditionExpression="pk = :h",
        FilterExpression="attribute_exists(d)",
        ExpressionAttributeValues={":h": {"S": "p"}},
    )["Items"]
    assert len(items) == 1
