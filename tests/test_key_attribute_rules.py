# Copyright 2026 ExtendDB contributors
# SPDX-License-Identifier: Apache-2.0
"""Expression rules that concern key attributes.

- A document path that dereferences a key attribute of the table or of any of
  its secondary indexes (``pk.y``, ``c[0]``) is refused in every expression of
  a request: key attributes are scalars.
- A Query ``FilterExpression`` may not name a key attribute of the table or
  index being queried.

Both are checked once the table is known, before anything is read or
evaluated, so a missing item does not turn them into a condition failure.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from conftest import scoped_table

SCALAR = (
    "Key attributes must be scalars; list random access '[]' and map lookup '.' "
    "are not allowed: "
)
FILTER_KEY = "Filter Expression can only contain non-primary key attributes: Primary key attribute: "
V = {":v": {"S": "zz"}}
KEY = {"pk": {"S": "p"}, "sk": {"N": "1"}}


def _s(name: str) -> dict:
    return {"AttributeName": name, "AttributeType": "S"}


@pytest.fixture(scope="module")
def keyed_table(dynamodb_client):
    """``pk`` S + ``sk`` N; LSI ``lsi_c`` (pk, c); GSI ``gsi_b`` (b, g); one item."""
    with scoped_table(
        dynamodb_client,
        attribute_definitions=[_s("pk"), {"AttributeName": "sk", "AttributeType": "N"}, _s("c"), _s("b"), _s("g")],
        key_schema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        LocalSecondaryIndexes=[
            {
                "IndexName": "lsi_c",
                "KeySchema": [
                    {"AttributeName": "pk", "KeyType": "HASH"},
                    {"AttributeName": "c", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "gsi_b",
                "KeySchema": [
                    {"AttributeName": "b", "KeyType": "HASH"},
                    {"AttributeName": "g", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    ) as table:
        dynamodb_client.put_item(
            TableName=table,
            Item={**KEY, "c": {"S": "cc"}, "b": {"S": "bb"}, "g": {"S": "gg"}, "x": {"S": "xx"}},
        )
        yield table


def refused(call, **kwargs) -> str:
    with pytest.raises(ClientError) as exc_info:
        call(**kwargs)
    err = exc_info.value.response["Error"]
    assert err["Code"] == "ValidationException", err
    return err["Message"]


class TestPathIntoKeyAttribute:
    """``Key attributes must be scalars …: Key: <table key>`` / ``IndexKey: <index key>``."""

    def test_filters_and_projections(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        query = {"KeyConditionExpression": "pk = :p", "ExpressionAttributeValues": {":p": {"S": "p"}}}
        for call, kwargs, named in [
            (c.scan, {"FilterExpression": "pk.y <> :v", "ExpressionAttributeValues": V}, "Key: pk"),
            (c.scan, {"FilterExpression": "c[0] <> :v", "ExpressionAttributeValues": V}, "IndexKey: c"),
            (c.scan, {"FilterExpression": "size(g.y) > :n", "ExpressionAttributeValues": {":n": {"N": "0"}}}, "IndexKey: g"),
            (
                c.scan,
                {"FilterExpression": "#k.y <> :v", "ExpressionAttributeNames": {"#k": "pk"}, "ExpressionAttributeValues": V},
                "Key: pk",
            ),
            (c.scan, {"ProjectionExpression": "sk.y"}, "Key: sk"),
            (c.query, {**query, "ProjectionExpression": "b.y"}, "IndexKey: b"),
            (c.get_item, {"Key": KEY, "ProjectionExpression": "pk.y, x"}, "Key: pk"),
            # all of a request's paths count together: a table key is named first
            (c.scan, {"ProjectionExpression": "c[0]", "FilterExpression": "pk.y <> :v", "ExpressionAttributeValues": V}, "Key: pk"),
        ]:
            m = refused(call, TableName=t, **kwargs)
            assert m == SCALAR + named, (kwargs, m)

    def test_batch_and_transaction_reads(self, dynamodb_client, keyed_table):
        m = refused(
            dynamodb_client.batch_get_item,
            RequestItems={keyed_table: {"Keys": [KEY], "ProjectionExpression": "c[0]"}},
        )
        assert m == SCALAR + "IndexKey: c", m
        m = refused(
            dynamodb_client.transact_get_items,
            TransactItems=[{"Get": {"TableName": keyed_table, "Key": KEY, "ProjectionExpression": "b.y"}}],
        )
        assert m == SCALAR + "IndexKey: b", m

    def test_conditions_are_refused_not_failed(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        missing = {"pk": {"S": "missing"}, "sk": {"N": "9"}}
        for call, kwargs, named in [
            (c.put_item, {"Item": missing, "ConditionExpression": "attribute_not_exists(pk.y)"}, "Key: pk"),
            (c.delete_item, {"Key": missing, "ConditionExpression": "attribute_exists(c.y)"}, "IndexKey: c"),
            (
                c.update_item,
                {"Key": KEY, "UpdateExpression": "SET x = :v", "ConditionExpression": "attribute_exists(sk[1])", "ExpressionAttributeValues": V},
                "Key: sk",
            ),
        ]:
            m = refused(call, TableName=t, **kwargs)
            assert m == SCALAR + named, (kwargs, m)
        assert "Item" not in c.get_item(TableName=t, Key=missing, ConsistentRead=True)

    def test_update_expressions(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        for update, values, named in [
            ("SET c.y = :v", V, "IndexKey: c"),
            ("REMOVE g[0]", None, "IndexKey: g"),
            ("SET x = if_not_exists(b.y, :v)", V, "IndexKey: b"),
        ]:
            kwargs = {"TableName": t, "Key": KEY, "UpdateExpression": update}
            if values:
                kwargs["ExpressionAttributeValues"] = values
            m = refused(c.update_item, **kwargs)
            assert m == SCALAR + named, (update, m)
        # A path into a table key as the target is a key update, refused as one,
        # yet a path into a key elsewhere in the request is refused before that.
        m = refused(c.update_item, TableName=t, Key=KEY, UpdateExpression="SET pk.y = :v", ExpressionAttributeValues=V)
        assert "Cannot update attribute pk. This attribute is part of the key" in m, m
        m = refused(
            c.update_item,
            TableName=t,
            Key=KEY,
            UpdateExpression="SET pk = :v",
            ConditionExpression="attribute_exists(b.y)",
            ExpressionAttributeValues=V,
        )
        assert m == SCALAR + "IndexKey: b", m

    def test_paths_that_do_not_dereference_a_key_are_accepted(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        for flt, names, values in [
            ("x.pk.y <> :v", None, V),
            ("#d <> :v", {"#d": "pk.y"}, V),  # one attribute named "pk.y"
            ("size(c) > :n AND x <> :v", None, {**V, ":n": {"N": "0"}}),
        ]:
            kwargs = {"TableName": t, "FilterExpression": flt, "ExpressionAttributeValues": values}
            if names:
                kwargs["ExpressionAttributeNames"] = names
            c.scan(**kwargs)


class TestQueryFilterOnQueriedKey:
    """A Query filter may not name a key attribute of the schema queried."""

    def test_refused_for_the_queried_schema(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        base = {"KeyConditionExpression": "pk = :p"}
        gsi = {"IndexName": "gsi_b", "KeyConditionExpression": "b = :p"}
        lsi = {"IndexName": "lsi_c", "KeyConditionExpression": "pk = :p"}
        for spec, flt, extra, named in [
            (base, "pk <> :v", {}, "pk"),
            (base, "x = :v OR NOT attribute_exists(sk)", {}, "sk"),
            (base, "sk > :n AND pk <> :v", {":n": {"N": "0"}}, "pk"),
            (lsi, "contains(c, :v)", {}, "c"),
            (gsi, "g <> :v AND b <> :v", {}, "b"),
        ]:
            m = refused(
                c.query,
                TableName=t,
                **spec,
                FilterExpression=flt,
                ExpressionAttributeValues={":p": {"S": "p"}, **V, **extra},
            )
            assert m == FILTER_KEY + named, (spec, flt, m)

    def test_other_keys_are_filterable(self, dynamodb_client, keyed_table):
        c, t = dynamodb_client, keyed_table
        for spec, flt in [
            ({"KeyConditionExpression": "pk = :p"}, "c <> :v"),
            ({"IndexName": "gsi_b", "KeyConditionExpression": "b = :p"}, "pk <> :v"),
            ({"IndexName": "lsi_c", "KeyConditionExpression": "pk = :p"}, "attribute_exists(sk) OR x = :v"),
        ]:
            c.query(TableName=t, **spec, FilterExpression=flt, ExpressionAttributeValues={":p": {"S": "p"}, **V})
        # Scan has no such rule.
        c.scan(TableName=t, FilterExpression="pk <> :v", ExpressionAttributeValues=V)
