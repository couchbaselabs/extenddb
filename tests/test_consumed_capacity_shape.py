# Copyright 2026 ExtendDB contributors
# SPDX-License-Identifier: Apache-2.0

"""ConsumedCapacity response shape.

Real DynamoDB returns only ``CapacityUnits`` (top-level and in the nested
``Table`` breakdown) for these single-item and batch operations at both TOTAL
and INDEXES granularity — it does NOT emit granular ``ReadCapacityUnits`` /
``WriteCapacityUnits`` sub-fields. Verified against real DynamoDB (us-east-1).
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def table(create_and_cleanup_table):
    return create_and_cleanup_table()["TableDescription"]["TableName"]


def _assert_only_capacity_units(cc: dict):
    assert "CapacityUnits" in cc, cc
    assert "ReadCapacityUnits" not in cc, cc
    assert "WriteCapacityUnits" not in cc, cc
    if "Table" in cc:
        tbl = cc["Table"]
        assert "CapacityUnits" in tbl, tbl
        assert "ReadCapacityUnits" not in tbl, tbl
        assert "WriteCapacityUnits" not in tbl, tbl


@pytest.mark.parametrize("granularity", ["TOTAL", "INDEXES"])
def test_get_item_consumed_capacity_shape(dynamodb_client, table, granularity):
    dynamodb_client.put_item(TableName=table, Item={"pk": {"S": "k1"}})
    resp = dynamodb_client.get_item(
        TableName=table, Key={"pk": {"S": "k1"}}, ReturnConsumedCapacity=granularity
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"])


@pytest.mark.parametrize("granularity", ["TOTAL", "INDEXES"])
def test_put_item_consumed_capacity_shape(dynamodb_client, table, granularity):
    resp = dynamodb_client.put_item(
        TableName=table, Item={"pk": {"S": "k2"}}, ReturnConsumedCapacity=granularity
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"])


@pytest.mark.parametrize("granularity", ["TOTAL", "INDEXES"])
def test_delete_item_consumed_capacity_shape(dynamodb_client, table, granularity):
    resp = dynamodb_client.delete_item(
        TableName=table, Key={"pk": {"S": "kd"}}, ReturnConsumedCapacity=granularity
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"])


@pytest.mark.parametrize("granularity", ["TOTAL", "INDEXES"])
def test_update_item_consumed_capacity_shape(dynamodb_client, table, granularity):
    resp = dynamodb_client.update_item(
        TableName=table,
        Key={"pk": {"S": "ku"}},
        UpdateExpression="SET #d = :v",
        ExpressionAttributeNames={"#d": "data"},
        ExpressionAttributeValues={":v": {"S": "x"}},
        ReturnConsumedCapacity=granularity,
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"])


def test_batch_get_consumed_capacity_shape(dynamodb_client, table):
    dynamodb_client.put_item(TableName=table, Item={"pk": {"S": "b1"}})
    resp = dynamodb_client.batch_get_item(
        RequestItems={table: {"Keys": [{"pk": {"S": "b1"}}]}},
        ReturnConsumedCapacity="TOTAL",
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"][0])


def test_batch_write_consumed_capacity_shape(dynamodb_client, table):
    resp = dynamodb_client.batch_write_item(
        RequestItems={table: [{"PutRequest": {"Item": {"pk": {"S": "bw1"}}}}]},
        ReturnConsumedCapacity="TOTAL",
    )
    _assert_only_capacity_units(resp["ConsumedCapacity"][0])


@pytest.fixture()
def gsi_table(create_and_cleanup_table):
    return create_and_cleanup_table(
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "g", "AttributeType": "S"},
            {"AttributeName": "h", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "gix",
                "KeySchema": [{"AttributeName": "g", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "gix_keys",
                "KeySchema": [{"AttributeName": "h", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
        ],
    )["TableDescription"]["TableName"]


@pytest.mark.parametrize("granularity", ["TOTAL", "INDEXES"])
@pytest.mark.parametrize("request_kind", ["put", "delete"])
def test_batch_write_total_includes_index_writes(
    dynamodb_client, gsi_table, granularity, request_kind
):
    """A batch write charges each GSI it touches under TOTAL as under INDEXES, as PutItem does.

    One small item carrying both index keys: table 1 + gix 1 + gix_keys 1.
    """
    item = {"pk": {"S": "w1"}, "g": {"S": "x"}, "h": {"S": "y"}}
    if request_kind == "put":
        req = {"PutRequest": {"Item": item}}
    else:
        dynamodb_client.put_item(TableName=gsi_table, Item=item)
        req = {"DeleteRequest": {"Key": {"pk": {"S": "w1"}}}}
    resp = dynamodb_client.batch_write_item(
        RequestItems={gsi_table: [req]}, ReturnConsumedCapacity=granularity
    )
    (cc,) = resp["ConsumedCapacity"]
    _assert_only_capacity_units(cc)
    assert cc["CapacityUnits"] == 3.0, cc
    if granularity == "INDEXES":
        assert cc["Table"]["CapacityUnits"] == 1.0, cc
        assert {k: v["CapacityUnits"] for k, v in cc["GlobalSecondaryIndexes"].items()} == {
            "gix": 1.0,
            "gix_keys": 1.0,
        }, cc
    else:
        assert "Table" not in cc and "GlobalSecondaryIndexes" not in cc, cc


def test_batch_write_total_without_index_keys_is_the_table_alone(dynamodb_client, gsi_table):
    """An item with no index key touches no GSI: TOTAL is the table's units alone."""
    resp = dynamodb_client.batch_write_item(
        RequestItems={gsi_table: [{"PutRequest": {"Item": {"pk": {"S": "w2"}}}}]},
        ReturnConsumedCapacity="TOTAL",
    )
    assert resp["ConsumedCapacity"] == [{"TableName": gsi_table, "CapacityUnits": 1.0}]
