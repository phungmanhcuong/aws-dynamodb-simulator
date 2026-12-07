"""pytest fixtures, registered through the `pytest11` entry point when aws-dynamodb-simulator is installed.

    def test_users(dynamodb_client, dynamodb_simulator):
        dynamodb_client.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
        assert dynamodb_simulator.items("users") == []

`dynamodb_simulator` is a started Simulator, stopped after the test. `dynamodb_client` is a boto3 DynamoDB client in us-east-1 with
dummy credentials, answered by that simulator. The AWS_* variables are set to dummy values for the test, so code that
makes its own client does not look for real credentials.
"""
import pytest


@pytest.fixture()
def dynamodb_simulator(monkeypatch):
    from .hook import Simulator
    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_DEFAULT_REGION", "us-east-1")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    with Simulator() as sim:
        yield sim


@pytest.fixture()
def dynamodb_client(dynamodb_simulator):
    import boto3
    return boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing")
