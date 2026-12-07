"""The simulator as code uses it: clients, the resource layer with Python values, paginators, exceptions."""
from decimal import Decimal

import boto3
import botocore.exceptions
import pytest

from dynamodb_simulator import NotSimulated, Simulator

KW = dict(region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x")   # the ddb fixture's region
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
    with pytest.raises(NotSimulated, match="DescribeLimits"):
        ddb.describe_limits()
    with pytest.raises(NotSimulated, match="ListBackups"):
        ddb.list_backups()


def test_stream_records_expiry_and_fault_hooks():
    """What only the simulator can do for a test: read the stream at once, expire items on request, force failures."""
    import datetime

    import boto3
    import botocore.exceptions

    from dynamodb_simulator import Simulator
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    with Simulator(clock=lambda: now) as sim:
        ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
        streams = boto3.client("dynamodbstreams", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
        made = ddb.create_table(TableName="sessions", BillingMode="PAY_PER_REQUEST",
                                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_AND_OLD_IMAGES"})
        ddb.update_time_to_live(TableName="sessions", TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"})
        ddb.put_item(TableName="sessions", Item={"pk": {"S": "old"}, "expires": {"N": str(int(now.timestamp()) - 60)}})
        ddb.put_item(TableName="sessions", Item={"pk": {"S": "new"}, "expires": {"N": str(int(now.timestamp()) + 60)}})
        assert sim.expire_items() == 1
        assert ddb.scan(TableName="sessions", Select="COUNT")["Count"] == 1
        arn = made["TableDescription"]["LatestStreamArn"]
        shard = streams.describe_stream(StreamArn=arn)["StreamDescription"]["Shards"][0]["ShardId"]
        it = streams.get_shard_iterator(StreamArn=arn, ShardId=shard, ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
        records = streams.get_records(ShardIterator=it)["Records"]
        assert [r["eventName"] for r in records] == ["INSERT", "INSERT", "REMOVE"]
        assert records[2]["userIdentity"] == {"type": "Service", "principalId": "dynamodb.amazonaws.com"}
        assert "userIdentity" not in records[0]

        sim.fail_next("GetItem", times=1)
        with pytest.raises(botocore.exceptions.ClientError) as e:
            boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x",
                         config=botocore.config.Config(retries={"max_attempts": 1})).get_item(
                TableName="sessions", Key={"pk": {"S": "new"}})
        assert e.value.response["Error"]["Code"] == "ProvisionedThroughputExceededException"
        assert "Item" in ddb.get_item(TableName="sessions", Key={"pk": {"S": "new"}})

        sim.unprocessed_next(1)
        left = ddb.batch_write_item(RequestItems={"sessions": [{"PutRequest": {"Item": {"pk": {"S": "a"}}}},
                                                               {"PutRequest": {"Item": {"pk": {"S": "b"}}}}]})["UnprocessedItems"]
        assert left == {"sessions": [{"PutRequest": {"Item": {"pk": {"S": "b"}}}}]}
        assert ddb.batch_write_item(RequestItems=left)["UnprocessedItems"] == {}


def test_page_end_key_can_be_forced():
    import boto3

    from dynamodb_simulator import Simulator
    for mode, expected in (("always", True), ("never", False)):
        with Simulator(page_end_key=mode):
            ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
            ddb.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                             AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                             KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}])
            ddb.put_item(TableName="t", Item={"pk": {"S": "a"}})
            page = ddb.query(TableName="t", KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": {"S": "a"}}, Limit=1)
            assert ("LastEvaluatedKey" in page) is expected
