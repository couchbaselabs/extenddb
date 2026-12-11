"""TransactGetItems and TransactWriteItems ignore members DynamoDB does not define.

Every operation ignores an unknown member, as DynamoDB does, so a field sent by an SDK
newer than the server cannot fail a request. The transaction operations used to refuse
one with SerializationException. boto3 drops members its model does not know, so these
requests are SigV4-signed and sent directly.
"""

from __future__ import annotations

import json
import os

import pytest
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from conftest import scoped_table


@pytest.fixture(scope="module")
def table(dynamodb_client):
    with scoped_table(dynamodb_client) as name:
        yield name


def _post(endpoint_url: str | None, operation: str, body: dict) -> requests.Response:
    access_key = os.environ.get("AWS_ACCESS_KEY_ID", "")
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "")
    if not (access_key and secret_key):
        pytest.skip("AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are required to sign")
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    url = endpoint_url or f"https://dynamodb.{region}.amazonaws.com/"
    data = json.dumps(body).encode("utf-8")
    req = AWSRequest(
        method="POST",
        url=url,
        data=data,
        headers={
            "X-Amz-Target": f"DynamoDB_20120810.{operation}",
            "Content-Type": "application/x-amz-json-1.0",
        },
    )
    token = os.environ.get("AWS_SESSION_TOKEN") or None
    SigV4Auth(Credentials(access_key, secret_key, token), "dynamodb", region).add_auth(req)
    # extenddb serves a self-signed certificate; the service does not.
    return requests.post(url, data=data, headers=dict(req.headers), verify=endpoint_url is None)


def test_transact_write_items_ignores_unknown_members(endpoint_url, dynamodb_client, table):
    pk = {"S": "tx-unknown-write"}
    body = {
        "TransactItems": [
            {
                "Put": {"TableName": table, "Item": {"pk": pk, "v": {"S": "1"}}, "Bogus": 1},
                "Bogus": 1,
            }
        ],
        "Bogus": {"nested": True},
    }
    resp = _post(endpoint_url, "TransactWriteItems", body)
    assert resp.status_code == 200, resp.text
    got = dynamodb_client.get_item(TableName=table, Key={"pk": pk}, ConsistentRead=True)
    assert got["Item"]["v"]["S"] == "1"

    for action in (
        {"Update": {"TableName": table, "Key": {"pk": pk}, "UpdateExpression": "SET v = :v",
                    "ExpressionAttributeValues": {":v": {"S": "2"}}, "Bogus": 1}},
        {"ConditionCheck": {"TableName": table, "Key": {"pk": pk},
                            "ConditionExpression": "attribute_exists(pk)", "Bogus": 1}},
        {"Delete": {"TableName": table, "Key": {"pk": pk}, "Bogus": 1}},
    ):
        resp = _post(endpoint_url, "TransactWriteItems", {"TransactItems": [action]})
        assert resp.status_code == 200, f"{list(action)[0]}: {resp.text}"


def test_transact_get_items_ignores_unknown_members(endpoint_url, dynamodb_client, table):
    pk = {"S": "tx-unknown-get"}
    dynamodb_client.put_item(TableName=table, Item={"pk": pk, "v": {"S": "x"}})
    body = {
        "TransactItems": [{"Get": {"TableName": table, "Key": {"pk": pk}, "Bogus": 1}, "Bogus": 1}],
        "Bogus": 1,
    }
    resp = _post(endpoint_url, "TransactGetItems", body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["Responses"][0]["Item"]["v"]["S"] == "x"


def test_transact_write_entry_with_only_unknown_members_is_refused(endpoint_url, table):
    """An entry with no action is still a ValidationException."""
    body = {"TransactItems": [{"Bogus": {"TableName": table}}]}
    resp = _post(endpoint_url, "TransactWriteItems", body)
    assert resp.status_code == 400, resp.text
    assert resp.json()["__type"].endswith("ValidationException"), resp.text
