"""The simulator as code uses it: clients, the resource layer with Python values, paginators, exceptions."""
from decimal import Decimal

import boto3
import botocore.exceptions
import pytest

from dynamodb_simulator import NotSimulated, Simulator

KW = dict(region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
TABLE = dict(TableName="orders", BillingMode="PAY_PER_REQUEST",
             AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "N"}],
             KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])


def test_resource_layer_round_trips_python_values(ddb):
    ddb.create_table(**TABLE)
    table = boto3.resource("dynamodb", **KW).Table("orders")
    table.put_item(Item={"pk": "c1", "sk": 1, "amount": Decimal("19.90"), "tags": {"a", "b"}, "lines": [{"sku": "k", "qty": 2}]})
    item = table.get_item(Key={"pk": "c1", "sk": 1})["Item"]
    assert item["amount"] == Decimal("19.9") and item["tags"] == {"a", "b"} and item["lines"][0]["qty"] == 2
    table.update_item(Key={"pk": "c1", "sk": 1}, UpdateExpression="SET amount = amount + :d", ExpressionAttributeValues={":d": 1})
    assert table.get_item(Key={"pk": "c1", "sk": 1})["Item"]["amount"] == Decimal("20.9")


def test_paginator_and_waiter(ddb):
    ddb.create_table(**TABLE)
    ddb.get_waiter("table_exists").wait(TableName="orders", WaiterConfig={"Delay": 0, "MaxAttempts": 2})
    for i in range(7):
        ddb.put_item(TableName="orders", Item={"pk": {"S": "c"}, "sk": {"N": str(i)}})
    pages = list(ddb.get_paginator("query").paginate(
        TableName="orders", KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": {"S": "c"}},
        PaginationConfig={"PageSize": 3}))
    assert [p["Count"] for p in pages] == [3, 3, 1]


def test_modeled_exceptions(ddb):
    with pytest.raises(ddb.exceptions.ResourceNotFoundException):
        ddb.describe_table(TableName="missing")
    ddb.create_table(**TABLE)
    with pytest.raises(ddb.exceptions.ResourceInUseException):
        ddb.create_table(**TABLE)
    ddb.put_item(TableName="orders", Item={"pk": {"S": "c"}, "sk": {"N": "1"}})
    with pytest.raises(ddb.exceptions.ConditionalCheckFailedException):
        ddb.put_item(TableName="orders", Item={"pk": {"S": "c"}, "sk": {"N": "1"}},
                     ConditionExpression="attribute_not_exists(pk)")
    with pytest.raises(botocore.exceptions.ClientError) as e:
        ddb.put_item(TableName="orders", Item={"pk": {"S": "c"}})
    assert e.value.response["Error"]["Code"] == "ValidationException"


def test_two_simulators_do_not_share_state():
    client = boto3.client("dynamodb", **KW)
    with Simulator():
        client.create_table(**TABLE)
    with Simulator():
        assert client.list_tables()["TableNames"] == []


def test_outside_the_scope_says_so(ddb):
    with pytest.raises(NotSimulated, match="ExecuteStatement"):
        ddb.execute_statement(Statement="SELECT * FROM orders")
    with pytest.raises(NotSimulated, match="provisioned"):
        ddb.create_table(**{**TABLE, "BillingMode": "PROVISIONED",
                            "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1}})
