"""0.3.0 helpers: Clock, TTL window on the clock, BatchGetItem unprocessed keys, reset, items, regions, fixtures."""
import decimal

import boto3
import pytest

from dynamodb_simulator import Simulator


def client(region="us-east-1"):
    return boto3.client("dynamodb", region_name=region, aws_access_key_id="t", aws_secret_access_key="t")


def table(ddb, name="users"):
    ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])


def test_items_reads_plain_values_without_a_call():
    with Simulator() as sim:
        ddb = client()
        table(ddb)
        ddb.put_item(TableName="users", Item={"id": {"S": "b"}, "n": {"N": "2"}, "tags": {"SS": ["x"]}})
        ddb.put_item(TableName="users", Item={"id": {"S": "a"}})
        calls = len(sim.calls)
        assert sim.items("users") == [{"id": "a"}, {"id": "b", "n": decimal.Decimal(2), "tags": {"x"}}]
        assert len(sim.calls) == calls
        with pytest.raises(KeyError):
            sim.items("nope")


def test_batch_get_unprocessed_keys():
    with Simulator() as sim:
        ddb = client()
        table(ddb)
        for k in "abc":
            ddb.put_item(TableName="users", Item={"id": {"S": k}})
        sim.unprocessed_next(2, "BatchGetItem")
        keys = [{"id": {"S": k}} for k in "abc"]
        got = ddb.batch_get_item(RequestItems={"users": {"Keys": keys, "ConsistentRead": True}})
        assert [i["id"]["S"] for i in got["Responses"]["users"]] == ["a"]
        assert got["UnprocessedKeys"]["users"] == {"ConsistentRead": True, "Keys": keys[1:]}
        again = ddb.batch_get_item(RequestItems=got["UnprocessedKeys"])          # the retry gets them
        assert sorted(i["id"]["S"] for i in again["Responses"]["users"]) == ["b", "c"] and again["UnprocessedKeys"] == {}
        with pytest.raises(ValueError):
            sim.unprocessed_next(1, "Query")


def test_ttl_change_window_moves_with_the_clock():
    with Simulator() as sim:
        ddb = client()
        table(ddb)
        ddb.update_time_to_live(TableName="users", TimeToLiveSpecification={"Enabled": True, "AttributeName": "exp"})
        with pytest.raises(ddb.exceptions.ClientError):
            ddb.update_time_to_live(TableName="users", TimeToLiveSpecification={"Enabled": False, "AttributeName": "exp"})
        sim.clock.advance(3600)
        ddb.update_time_to_live(TableName="users", TimeToLiveSpecification={"Enabled": False, "AttributeName": "exp"})


def test_regions_and_reset():
    with Simulator() as sim:
        east, west = client("us-east-1"), client("eu-west-1")
        table(east)
        with pytest.raises(west.exceptions.ResourceNotFoundException):
            west.describe_table(TableName="users")
        table(west)
        west.put_item(TableName="users", Item={"id": {"S": "w"}})
        assert sim.items("users", region="us-east-1") == [] and sim.items("users", region="eu-west-1") == [{"id": "w"}]
        sim.reset()
        assert sim.calls == [] and east.list_tables()["TableNames"] == []


def test_fixtures(dynamodb_client, dynamodb_simulator):
    table(dynamodb_client)
    boto3.client("dynamodb").put_item(TableName="users", Item={"id": {"S": "x"}})   # env credentials and region
    assert dynamodb_simulator.items("users") == [{"id": "x"}]
