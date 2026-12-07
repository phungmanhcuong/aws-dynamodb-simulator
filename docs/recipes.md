# Recipes

Short, complete examples. Each block runs in the test suite (`tests/test_docs.py`). They start the same way:

```python
import boto3
from boto3.dynamodb.conditions import Key
from dynamodb_simulator import Simulator

KW = dict(region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")

def orders_table(ddb):
    ddb.create_table(TableName="orders", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk", "status")],
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                     GlobalSecondaryIndexes=[{"IndexName": "by-status", "Projection": {"ProjectionType": "ALL"},
                                              "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"},
                                                            {"AttributeName": "sk", "KeyType": "RANGE"}]}])
    return boto3.resource("dynamodb", **KW).Table("orders")
```

The blocks below assume that one.

## Single-table design: a customer and their orders

```python
with Simulator():
    table = orders_table(boto3.client("dynamodb", **KW))
    table.put_item(Item={"pk": "CUST#1", "sk": "PROFILE", "name": "Ann", "status": "active"})
    for n, status in ((1, "shipped"), (2, "open"), (3, "open")):
        table.put_item(Item={"pk": "CUST#1", "sk": f"ORDER#{n:03d}", "status": status, "total": n * 10})
    orders = table.query(KeyConditionExpression=Key("pk").eq("CUST#1") & Key("sk").begins_with("ORDER#"))["Items"]
    assert [o["sk"] for o in orders] == ["ORDER#001", "ORDER#002", "ORDER#003"]
    open_ = table.query(IndexName="by-status", KeyConditionExpression=Key("status").eq("open"))["Items"]
    assert [o["sk"] for o in open_] == ["ORDER#002", "ORDER#003"]
```

## Write only if absent, update only if unchanged

```python
with Simulator():
    table = orders_table(boto3.client("dynamodb", **KW))
    table.put_item(Item={"pk": "LOCK", "sk": "job-7", "owner": "worker-a", "status": "held"},
                   ConditionExpression="attribute_not_exists(pk)")
    try:
        table.put_item(Item={"pk": "LOCK", "sk": "job-7", "owner": "worker-b", "status": "held"},
                       ConditionExpression="attribute_not_exists(pk)")
    except table.meta.client.exceptions.ConditionalCheckFailedException as e:
        assert e.response["Error"]["Message"] == "The conditional request failed"
    table.update_item(Key={"pk": "LOCK", "sk": "job-7"}, UpdateExpression="SET #s = :free",
                      ConditionExpression="#o = :me", ExpressionAttributeNames={"#s": "status", "#o": "owner"},
                      ExpressionAttributeValues={":free": "free", ":me": "worker-a"})
```

## A transaction and why it was cancelled

```python
with Simulator():
    ddb = boto3.client("dynamodb", **KW)
    orders_table(ddb)
    ddb.put_item(TableName="orders", Item={"pk": {"S": "STOCK"}, "sk": {"S": "sku-1"}, "left": {"N": "0"},
                                           "status": {"S": "out"}})
    try:
        ddb.transact_write_items(TransactItems=[
            {"Put": {"TableName": "orders", "Item": {"pk": {"S": "CUST#1"}, "sk": {"S": "ORDER#9"},
                                                      "status": {"S": "open"}}}},
            {"Update": {"TableName": "orders", "Key": {"pk": {"S": "STOCK"}, "sk": {"S": "sku-1"}},
                        "UpdateExpression": "SET #l = #l - :one", "ConditionExpression": "#l > :zero",
                        "ExpressionAttributeNames": {"#l": "left"},
                        "ExpressionAttributeValues": {":one": {"N": "1"}, ":zero": {"N": "0"}}}}])
    except ddb.exceptions.TransactionCanceledException as e:
        reasons = [r["Code"] for r in e.response["CancellationReasons"]]
        assert reasons == ["None", "ConditionalCheckFailed"]
    assert "Item" not in ddb.get_item(TableName="orders", Key={"pk": {"S": "CUST#1"}, "sk": {"S": "ORDER#9"}})
```

## Reading a stream

```python
with Simulator():
    ddb = boto3.client("dynamodb", **KW)
    streams = boto3.client("dynamodbstreams", **KW)
    arn = ddb.create_table(TableName="events", BillingMode="PAY_PER_REQUEST",
                           AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                           KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                           StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_AND_OLD_IMAGES"},
                           )["TableDescription"]["LatestStreamArn"]
    ddb.put_item(TableName="events", Item={"id": {"S": "e1"}, "v": {"N": "1"}})
    ddb.put_item(TableName="events", Item={"id": {"S": "e1"}, "v": {"N": "2"}})
    shard = streams.describe_stream(StreamArn=arn)["StreamDescription"]["Shards"][0]["ShardId"]
    it = streams.get_shard_iterator(StreamArn=arn, ShardId=shard, ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
    records = streams.get_records(ShardIterator=it)["Records"]
    assert [r["eventName"] for r in records] == ["INSERT", "MODIFY"]
    assert records[1]["dynamodb"]["OldImage"]["v"] == {"N": "1"}
```

## Time to live

```python
import time

with Simulator() as sim:
    ddb = boto3.client("dynamodb", **KW)
    table = orders_table(ddb)
    ddb.update_time_to_live(TableName="orders", TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"})
    now = int(time.time())
    table.put_item(Item={"pk": "SESSION", "sk": "a", "status": "x", "expires": now + 60})
    table.put_item(Item={"pk": "SESSION", "sk": "b", "status": "x", "expires": now + 3600})
    sim.clock.advance(120)
    assert sim.expire_items() == 1                         # what DynamoDB would remove by now, removed now
    assert [i["sk"] for i in sim.items("orders")] == ["b"]
```

DynamoDB removes expired items in the background, within days. A test calls `sim.expire_items()` at the moment it
wants that to have happened.

## Retries: throttling and unprocessed batches

```python
with Simulator() as sim:
    ddb = boto3.client("dynamodb", **KW)
    orders_table(ddb)
    sim.fail_next("PutItem")                               # ProvisionedThroughputExceededException, once
    try:
        ddb.put_item(TableName="orders", Item={"pk": {"S": "A"}, "sk": {"S": "1"}, "status": {"S": "x"}})
    except ddb.exceptions.ProvisionedThroughputExceededException:
        ddb.put_item(TableName="orders", Item={"pk": {"S": "A"}, "sk": {"S": "1"}, "status": {"S": "x"}})

    sim.unprocessed_next(1)                                # the next BatchWriteItem leaves its last request
    puts = [{"PutRequest": {"Item": {"pk": {"S": "B"}, "sk": {"S": str(i)}, "status": {"S": "x"}}}} for i in range(3)]
    left = ddb.batch_write_item(RequestItems={"orders": puts})["UnprocessedItems"]
    assert len(left["orders"]) == 1
    ddb.batch_write_item(RequestItems=left)                # the retry your code must make

    sim.unprocessed_next(2, "BatchGetItem")                # the next BatchGetItem leaves its last 2 keys
    keys = [{"pk": {"S": "B"}, "sk": {"S": str(i)}} for i in range(3)]
    got = ddb.batch_get_item(RequestItems={"orders": {"Keys": keys}})
    assert len(got["Responses"]["orders"]) == 1 and len(got["UnprocessedKeys"]["orders"]["Keys"]) == 2
```

`boto3.resource(...).Table(...).batch_writer()` retries unprocessed items by itself; the client calls above do not.

## An index with several key attributes

```python
with Simulator():
    ddb = boto3.client("dynamodb", **KW)
    ddb.create_table(TableName="games", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"},
                                           {"AttributeName": "region", "AttributeType": "S"},
                                           {"AttributeName": "mode", "AttributeType": "S"},
                                           {"AttributeName": "score", "AttributeType": "N"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                     GlobalSecondaryIndexes=[{"IndexName": "leaderboard", "Projection": {"ProjectionType": "ALL"},
                                              "KeySchema": [{"AttributeName": "region", "KeyType": "HASH"},
                                                            {"AttributeName": "mode", "KeyType": "HASH"},
                                                            {"AttributeName": "score", "KeyType": "RANGE"}]}])
    games = boto3.resource("dynamodb", **KW).Table("games")
    for i, (region, mode, score) in enumerate([("eu", "solo", 30), ("eu", "solo", 10), ("eu", "duo", 99)]):
        games.put_item(Item={"id": str(i), "region": region, "mode": mode, "score": score})
    top = games.query(IndexName="leaderboard", ScanIndexForward=False,
                      KeyConditionExpression=Key("region").eq("eu") & Key("mode").eq("solo"))["Items"]
    assert [g["score"] for g in top] == [30, 10]
```

Every HASH attribute of such an index needs an equality, as on DynamoDB (recorded); a query that leaves one out is a
`ValidationException`.

## Tags and deletion protection

```python
with Simulator():
    ddb = boto3.client("dynamodb", **KW)
    arn = ddb.create_table(TableName="prod-like", BillingMode="PAY_PER_REQUEST", DeletionProtectionEnabled=True,
                           AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                           KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                           Tags=[{"Key": "team", "Value": "payments"}])["TableDescription"]["TableArn"]
    assert ddb.list_tags_of_resource(ResourceArn=arn)["Tags"] == [{"Key": "team", "Value": "payments"}]
    try:
        ddb.delete_table(TableName="prod-like")
    except ddb.exceptions.ClientError as e:
        assert "protected against deletion" in e.response["Error"]["Message"]
    ddb.update_table(TableName="prod-like", DeletionProtectionEnabled=False)
    ddb.delete_table(TableName="prod-like")
```
