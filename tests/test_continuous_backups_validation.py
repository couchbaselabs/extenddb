"""UpdateContinuousBackups refuses a malformed PointInTimeRecoverySpecification.

A malformed request must change nothing: it used to be read as "disable" and
turned point-in-time recovery off.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError


def _pitr_status(client, table_name):
    desc = client.describe_continuous_backups(TableName=table_name)
    return desc["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"][
        "PointInTimeRecoveryStatus"
    ]


@pytest.fixture()
def pitr_table(dynamodb_client, create_and_cleanup_table, unique_table_name):
    """A table with point-in-time recovery enabled."""
    create_and_cleanup_table(unique_table_name)
    dynamodb_client.update_continuous_backups(
        TableName=unique_table_name,
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": True},
    )
    assert _pitr_status(dynamodb_client, unique_table_name) == "ENABLED"
    return unique_table_name


@pytest.mark.parametrize(
    ("extra", "code", "contains"),
    [
        ({}, "ValidationException", "at 'pointInTimeRecoverySpecification'"),
        (
            {"PointInTimeRecoverySpecification": {}},
            "ValidationException",
            "at 'pointInTimeRecoverySpecification.pointInTimeRecoveryEnabled'",
        ),
        (
            {"PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": "yes"}},
            "SerializationException",
            "",
        ),
        (
            {
                "PointInTimeRecoverySpecification": {
                    "PointInTimeRecoveryEnabled": True,
                    "RecoveryPeriodInDays": 0,
                }
            },
            "ValidationException",
            "greater than or equal to 1",
        ),
        (
            {
                "PointInTimeRecoverySpecification": {
                    "PointInTimeRecoveryEnabled": False,
                    "RecoveryPeriodInDays": 36,
                }
            },
            "ValidationException",
            "less than or equal to 35",
        ),
    ],
    ids=["no-spec", "empty-spec", "enabled-string", "days-0", "days-36"],
)
def test_malformed_update_is_refused_and_keeps_pitr_enabled(
    dynamodb_client, dynamodb_client_no_validation, pitr_table, extra, code, contains
):
    with pytest.raises(ClientError) as exc_info:
        dynamodb_client_no_validation.update_continuous_backups(TableName=pitr_table, **extra)
    err = exc_info.value.response["Error"]
    assert err["Code"] == code, err
    assert contains in err["Message"], err
    assert _pitr_status(dynamodb_client, pitr_table) == "ENABLED"


def test_valid_updates_still_apply(dynamodb_client, pitr_table):
    dynamodb_client.update_continuous_backups(
        TableName=pitr_table,
        PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": False},
    )
    assert _pitr_status(dynamodb_client, pitr_table) == "DISABLED"
    dynamodb_client.update_continuous_backups(
        TableName=pitr_table,
        PointInTimeRecoverySpecification={
            "PointInTimeRecoveryEnabled": True,
            "RecoveryPeriodInDays": 35,
        },
    )
    assert _pitr_status(dynamodb_client, pitr_table) == "ENABLED"
