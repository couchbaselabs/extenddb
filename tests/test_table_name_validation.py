"""A malformed TableName is a ValidationException on every data-plane operation.

DynamoDB checks a table name's length (3-255) and characters ([a-zA-Z0-9_.-]+) before
it looks the table up, so a malformed name is refused with ValidationException, never
answered with ResourceNotFoundException. PutItem, DeleteItem, UpdateItem, DescribeTable
and DeleteTable already did this; GetItem, Query, Scan, UpdateTable, BatchGetItem,
BatchWriteItem and TransactWriteItems looked the table up first.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError
from conftest import scoped_table

MALFORMED = ["bad!name", "ab", "x" * 256]
KEY = {"pk": {"S": "x"}}


def _calls(client, name):
    return {
        "GetItem": lambda: client.get_item(TableName=name, Key=KEY),
        "Query": lambda: client.query(
            TableName=name,
            KeyConditionExpression="pk = :p",
            ExpressionAttributeValues={":p": {"S": "x"}},
        ),
        "Scan": lambda: client.scan(TableName=name),
        "UpdateTable": lambda: client.update_table(TableName=name, BillingMode="PAY_PER_REQUEST"),
        "BatchGetItem": lambda: client.batch_get_item(RequestItems={name: {"Keys": [KEY]}}),
        "BatchWriteItem": lambda: client.batch_write_item(
            RequestItems={name: [{"PutRequest": {"Item": KEY}}]}
        ),
        "TransactWriteItems": lambda: client.transact_write_items(
            TransactItems=[{"Put": {"TableName": name, "Item": KEY}}]
        ),
        # Already validated before the lookup; kept here as the reference behaviour.
        "PutItem": lambda: client.put_item(TableName=name, Item=KEY),
        "DescribeTable": lambda: client.describe_table(TableName=name),
    }


OPERATIONS = list(_calls(None, "t"))


@pytest.mark.parametrize("name", MALFORMED, ids=["bad-chars", "too-short", "too-long"])
@pytest.mark.parametrize("operation", OPERATIONS)
def test_malformed_table_name_is_validation_exception(
    dynamodb_client_no_validation, operation, name
):
    with pytest.raises(ClientError) as exc_info:
        _calls(dynamodb_client_no_validation, name)[operation]()
    err = exc_info.value.response["Error"]
    assert err["Code"] == "ValidationException", f"{operation} {name[:10]!r}: {err}"
    assert "failed to satisfy constraint" in err["Message"]


def test_batch_write_malformed_name_writes_nothing(dynamodb_client, dynamodb_client_no_validation):
    """A batch that names one malformed table is refused before any table is written."""
    item = {"pk": {"S": "tn-batch-valid"}}
    with scoped_table(dynamodb_client) as table:
        with pytest.raises(ClientError) as exc_info:
            dynamodb_client_no_validation.batch_write_item(
                RequestItems={
                    table: [{"PutRequest": {"Item": item}}],
                    "bad!name": [{"PutRequest": {"Item": KEY}}],
                }
            )
        assert exc_info.value.response["Error"]["Code"] == "ValidationException"
        got = dynamodb_client.get_item(TableName=table, Key=item, ConsistentRead=True)
        assert "Item" not in got


def test_well_formed_missing_table_is_still_resource_not_found(dynamodb_client_no_validation):
    """A well-formed name of a table that does not exist stays ResourceNotFoundException."""
    with pytest.raises(ClientError) as exc_info:
        dynamodb_client_no_validation.get_item(TableName="no_such_table_tn", Key=KEY)
    assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"
