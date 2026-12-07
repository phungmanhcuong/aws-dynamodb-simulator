# Getting started

Every Python block on this page runs in the test suite (`tests/test_docs.py`), so it works as copied.

## 1. Install

```bash
pip install "aws-dynamodb-simulator @ git+https://github.com/phungmanhcuong/aws-dynamodb-simulator@v0.3.0"
```

Pin a tag so CI runs the same version every time. The package is not on PyPI yet. Python 3.10+; the only
dependency is `boto3`.

## 2. Turn it on around your code

```python
import boto3
from dynamodb_simulator import Simulator

with Simulator() as sim:
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    ddb.put_item(TableName="users", Item={"id": {"S": "u1"}, "name": {"S": "Ann"}})
```

Inside the block every boto3 and botocore DynamoDB client in the process is answered from memory, including clients
created before the block. Outside it, clients talk to AWS again. A table is usable at once: `CreateTable` answers
`CREATING` as real DynamoDB does, and the next call already finds it `ACTIVE`, so waiters return immediately.

## 3. pytest

Installing the package registers two fixtures (a `pytest11` entry point; nothing to import):
`dynamodb_simulator`, a started `Simulator` with dummy AWS credentials and region us-east-1 in the environment for
the test, and `dynamodb_client`, a boto3 client answered by it.

```python
import boto3


def save_user(user_id, name):
    """The code under test: it makes its own resource."""
    boto3.resource("dynamodb").Table("users").put_item(Item={"id": user_id, "name": name})


def test_user_is_saved(dynamodb_client, dynamodb_simulator):
    dynamodb_client.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                                 AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                                 KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    save_user("u1", "Ann")
    assert dynamodb_simulator.items("users") == [{"id": "u1", "name": "Ann"}]
```

Each `Simulator()` starts empty, so tests do not see each other's tables. `sim.reset()` starts over within a test.

## 4. The resource layer and Python values

`boto3.resource("dynamodb")` works as against AWS: Python numbers, `Decimal`, sets, lists and dicts go in and come
back, and `Key(...)` / `Attr(...)` conditions are turned into expressions by boto3 before they reach the simulator.

## 5. Inspection and time

```python
import boto3
from dynamodb_simulator import Simulator

with Simulator() as sim:
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    ddb.put_item(TableName="users", Item={"id": {"S": "u1"}, "visits": {"N": "3"}})
    assert sim.items("users") == [{"id": "u1", "visits": 3}]       # plain values, read without a call
    assert [name for name, _ in sim.calls] == ["CreateTable", "PutItem"]
    sim.clock.advance(3600)                                          # time-to-live, change windows, stream ages
```

## 6. What is outside

A call or option the simulator does not cover raises `dynamodb_simulator.NotSimulated` with its name. The list is in
[limits](limits.md).

## Next

- Single-table design, transactions, streams, TTL, retries: [recipes](recipes.md).
- Coming from moto, LocalStack or DynamoDB Local: [migrating](migrating.md).
- The operations and the expression language: [reference](reference.md). Errors: [errors](errors.md). Questions:
  [FAQ](faq.md).
- How close it is to real DynamoDB: [comparison](comparison.md).
