# Copyright 2026 ExtendDB contributors
# SPDX-License-Identifier: Apache-2.0
"""Names of key attributes, attribute definitions and projected attributes are 1–255 bytes.

The API model's ``KeySchemaAttributeName`` and ``NonKeyAttributeName`` are length 1–255; the
length is counted in UTF-8 bytes. CreateTable and UpdateTable (adding a GSI) refuse a name
outside it. Key and definition names are checked before index names, projected names after.
"""

from __future__ import annotations

import uuid

import pytest
from botocore.exceptions import ClientError

from conftest import scoped_table, wait_for_active

REFUSED = "Names of key attributes and attributes projected into an index must be between 1 and 255 characters, inclusive"


def _name() -> str:
    return f"extenddb-test-{uuid.uuid4().hex[:12]}"


def _defs(*names: str) -> list[dict]:
    return [{"AttributeName": n, "AttributeType": "S"} for n in names]


def _hash(name: str) -> list[dict]:
    return [{"AttributeName": name, "KeyType": "HASH"}]


def _create(client, **kw):
    name = _name()
    client.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", **kw)
    wait_for_active(client, name)
    client.delete_table(TableName=name)


def _refused(client, **kw):
    with pytest.raises(ClientError) as excinfo:
        _create(client, **kw)
    err = excinfo.value.response["Error"]
    assert err["Code"] == "ValidationException"
    return err["Message"]


@pytest.mark.parametrize(
    "key",
    ["k" * 256, "", "é" * 128, "é" * 255],
    ids=["256-ascii", "empty", "256-bytes-of-2-byte-chars", "255-chars-of-2-bytes"],
)
def test_table_key_name_outside_1_to_255_bytes_is_refused(dynamodb_client_no_validation, key):
    # The validating client refuses an empty name itself.
    assert _refused(dynamodb_client_no_validation, KeySchema=_hash(key), AttributeDefinitions=_defs(key)) == REFUSED


def test_range_key_and_unused_definition_names_are_checked(dynamodb_client):
    r = "r" * 256
    assert (
        _refused(
            dynamodb_client,
            KeySchema=_hash("pk") + [{"AttributeName": r, "KeyType": "RANGE"}],
            AttributeDefinitions=_defs("pk", r),
        )
        == REFUSED
    )
    # Named before the definitions are matched to the keys.
    assert _refused(dynamodb_client, KeySchema=_hash("pk"), AttributeDefinitions=_defs("pk", r)) == REFUSED


def test_index_key_names_are_checked_before_the_index_name(dynamodb_client, dynamodb_client_no_validation):
    g = "g" * 256
    # "gi" is too short an index name (refused on its own): the key name is named first.
    assert (
        _refused(
            dynamodb_client_no_validation,
            KeySchema=_hash("pk"),
            AttributeDefinitions=_defs("pk", g),
            GlobalSecondaryIndexes=[{"IndexName": "gi", "KeySchema": _hash(g), "Projection": {"ProjectionType": "ALL"}}],
        )
        == REFUSED
    )
    c = "c" * 256
    assert (
        _refused(
            dynamodb_client,
            KeySchema=_hash("pk") + [{"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=_defs("pk", "sk", c),
            LocalSecondaryIndexes=[
                {
                    "IndexName": "lix",
                    "KeySchema": _hash("pk") + [{"AttributeName": c, "KeyType": "RANGE"}],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
        )
        == REFUSED
    )


@pytest.mark.parametrize("attr", ["n" * 256, ""], ids=["256", "empty"])
def test_projected_attribute_names_are_checked(dynamodb_client_no_validation, attr):
    proj = {"ProjectionType": "INCLUDE", "NonKeyAttributes": [attr]}
    assert (
        _refused(
            dynamodb_client_no_validation,
            KeySchema=_hash("pk"),
            AttributeDefinitions=_defs("pk", "g"),
            GlobalSecondaryIndexes=[{"IndexName": "gix", "KeySchema": _hash("g"), "Projection": proj}],
        )
        == REFUSED
    )


def test_names_of_255_bytes_are_accepted(dynamodb_client):
    k, g, n = "k" * 255, "g" * 255, "n" * 255
    _create(
        dynamodb_client,
        KeySchema=_hash(k),
        AttributeDefinitions=_defs(k, g),
        GlobalSecondaryIndexes=[
            {"IndexName": "gix", "KeySchema": _hash(g), "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": [n]}}
        ],
    )


def test_update_table_new_gsi_key_name_is_checked(dynamodb_client):
    u = "u" * 256
    with scoped_table(dynamodb_client) as table:
        with pytest.raises(ClientError) as excinfo:
            dynamodb_client.update_table(
                TableName=table,
                AttributeDefinitions=_defs(u),
                GlobalSecondaryIndexUpdates=[
                    {"Create": {"IndexName": "gux", "KeySchema": _hash(u), "Projection": {"ProjectionType": "ALL"}}}
                ],
            )
        err = excinfo.value.response["Error"]
        assert (err["Code"], err["Message"]) == ("ValidationException", REFUSED)
