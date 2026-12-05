# Getting started

## 1. Install

```bash
pip install "aws-dynamodb-simulator @ git+https://github.com/phungmanhcuong/aws-dynamodb-simulator"
```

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

## 3. A pytest fixture

```python
import boto3
import pytest
from dynamodb_simulator import Simulator

@pytest.fixture()
def table():
    with Simulator():
        ddb = boto3.resource("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
        yield ddb.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                               AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                               KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])

def test_user_is_saved(table):
    my_code.save_user(table, "u1", "Ann")
    assert table.get_item(Key={"id": "u1"})["Item"]["name"] == "Ann"
```

Each `Simulator()` starts empty, so tests do not see each other's tables.

## 4. The resource layer and Python values

`boto3.resource("dynamodb")` works as against AWS: Python numbers, `Decimal`, sets, lists and dicts go in and come
back, and `Key(...)` / `Attr(...)` conditions are turned into expressions by boto3 before they reach the simulator.

## 5. Inspection

```python
with Simulator() as sim:
    ...
    sim.calls                                    # [(operation name, parameters), ...] in order
    sim.engine.tables["users"].items             # the stored items, for assertions
```

## 6. What is outside

A call or option the simulator does not cover raises `dynamodb_simulator.NotSimulated` with its name. The list is in
[limits](limits.md).

## Next

- The operations and the expression language: [reference](reference.md).
- How close it is to real DynamoDB: [comparison](comparison.md).
