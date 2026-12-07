# Migrating from moto, LocalStack or DynamoDB Local

The simulator answers the same boto3 calls, so the code under test does not change: only the test setup does.
Each block below runs in the test suite.

| Before | aws-dynamodb-simulator |
|---|---|
| moto: `@mock_aws` / `with mock_aws():` | `with Simulator() as sim:` or the `dynamodb_simulator` fixture |
| LocalStack or DynamoDB Local: `endpoint_url="http://localhost:8000"` | drop `endpoint_url` (a client that keeps it is answered too), start a `Simulator` |
| a container or a JVM started before the tests | nothing to start |
| waiting for a table to become `ACTIVE` | not needed: the next call finds it `ACTIVE`; waiters return at once |
| `time.sleep` or freezegun for TTL | `sim.clock.advance(seconds)` and `sim.expire_items()` |
| reading the backend to assert | `sim.items("table")` |

```python
import boto3
from dynamodb_simulator import Simulator

# before: with mock_aws(): ...  or  boto3.client("dynamodb", endpoint_url="http://localhost:8000", ...)
with Simulator() as sim:
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    ddb.get_waiter("table_exists").wait(TableName="users")      # returns at once
    ddb.put_item(TableName="users", Item={"id": {"S": "u1"}})
    assert sim.items("users") == [{"id": "u1"}]
```

Differences you may notice: error codes and messages are those of real DynamoDB (moto's differ on many validation
paths; DynamoDB Local is closer, see the [comparison](comparison.md)); tables are per region, as on AWS; an operation
outside the simulator raises `NotSimulated`.

## moto for the other services

The simulator answers only DynamoDB and DynamoDB Streams clients, before any HTTP layer, so it can sit inside
`mock_aws`:

```python
import boto3
from moto import mock_aws
from dynamodb_simulator import Simulator

with mock_aws(), Simulator():
    kw = dict(region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3, ddb = boto3.client("s3", **kw), boto3.client("dynamodb", **kw)
    s3.create_bucket(Bucket="exports")                                  # moto
    ddb.create_table(TableName="jobs", BillingMode="PAY_PER_REQUEST",    # the simulator
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
```

## What you lose

The simulator lives in one Python process. Another process or a non-Python service cannot reach it: keep DynamoDB
Local or LocalStack for those tests ([related projects](related.md)).
