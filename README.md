<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="aws-dynamodb-simulator" src="docs/assets/logo-light.svg" width="430">
  </picture>
</p>

<p align="center"><em>Amazon DynamoDB in memory for boto3, with the responses and errors of real DynamoDB: every behaviour is checked against recordings of the real service.</em></p>

<p align="center">
  <a href="https://github.com/phungmanhcuong/aws-dynamodb-simulator/actions/workflows/tests.yml"><img src="https://github.com/phungmanhcuong/aws-dynamodb-simulator/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.13%20%7C%203.14-3776AB?logo=python&logoColor=white" alt="Python 3.10 | 3.13 | 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
</p>

---

aws-dynamodb-simulator keeps tables, items and indexes in memory and answers the boto3 calls your code already
makes, including the expression language (conditions, updates, key conditions, filters, projections). No server, no
Docker, no Java, no network. What it returns was not written from the documentation: each response field, error code
and message was copied from what real Amazon DynamoDB returned for the same calls, and those recordings are the test
suite.

## Highlights

| | |
|---|---|
| 🗄️ **boto3 unchanged** | The low-level client and the resource layer with Python values, paginators, waiters, modeled exceptions |
| 🎯 **Recorded from real DynamoDB** | Scenarios run on real Amazon DynamoDB, kept as fixtures; the tests replay every one |
| 🧮 **The expression language** | SET / REMOVE / ADD / DELETE, nested paths, functions, conditions, key conditions, filters, with real validation messages |
| 🔎 **Queries and indexes** | Sort-key conditions, paging with `LastEvaluatedKey`, local and global secondary indexes with their projections |
| 🚫 **No silent guesses** | An operation or option outside its scope raises `NotSimulated` with its name |

## Installation

```bash
pip install "aws-dynamodb-simulator @ git+https://github.com/phungmanhcuong/aws-dynamodb-simulator@v0.4.1"
```

Python 3.10+. The only dependency is `boto3`.

## A 30-second example

<!-- file: examples/quickstart.py -->
```python
import boto3

from dynamodb_simulator import Simulator

with Simulator():                                  # every boto3 DynamoDB client in the process now talks to memory
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb.create_table(
        TableName="orders", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "customer", "AttributeType": "S"},
                              {"AttributeName": "placed", "AttributeType": "N"}],
        KeySchema=[{"AttributeName": "customer", "KeyType": "HASH"}, {"AttributeName": "placed", "KeyType": "RANGE"}])
    for day, amount in ((1, "19.90"), (2, "5.00"), (3, "42.10")):
        ddb.put_item(TableName="orders", Item={"customer": {"S": "ann"}, "placed": {"N": str(day)},
                                               "amount": {"N": amount}})
    ddb.update_item(TableName="orders", Key={"customer": {"S": "ann"}, "placed": {"N": "2"}},
                    UpdateExpression="SET amount = amount + :tip", ExpressionAttributeValues={":tip": {"N": "1.5"}})

    page = ddb.query(TableName="orders", KeyConditionExpression="customer = :c AND placed >= :d",
                     FilterExpression="amount > :min", ScanIndexForward=False,
                     ExpressionAttributeValues={":c": {"S": "ann"}, ":d": {"N": "2"}, ":min": {"N": "6"}})
    print("matched", page["Count"], "of", page["ScannedCount"], "read:", [i["amount"]["N"] for i in page["Items"]])
    try:
        ddb.put_item(TableName="orders", Item={"customer": {"S": "ann"}, "placed": {"N": "1"}},
                     ConditionExpression="attribute_not_exists(customer)")
    except ddb.exceptions.ConditionalCheckFailedException as e:
        print("put:", e.response["Error"]["Code"])
    try:
        ddb.query(TableName="orders", KeyConditionExpression="placed = :d", ExpressionAttributeValues={":d": {"N": "1"}})
    except ddb.exceptions.ClientError as e:
        print("query:", e.response["Error"]["Message"])
```

<!-- output: examples/quickstart.py -->
```text
matched 2 of 2 read: ['42.1', '6.5']
put: ConditionalCheckFailedException
query: Query condition missed key schema element: customer
```

In pytest the fixtures come with the package:

```python
def test_user_is_saved(dynamodb_client, dynamodb_simulator):
    dynamodb_client.create_table(TableName="users", BillingMode="PAY_PER_REQUEST",
                                 AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                                 KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    dynamodb_client.put_item(TableName="users", Item={"id": {"S": "u1"}})
    assert dynamodb_simulator.items("users") == [{"id": "u1"}]
```

## How it works

```mermaid
flowchart LR
    C["your code"] -->|"boto3 call"| B["botocore<br/>validates and serializes"]
    B -->|"before-call event"| H{{"simulator hook"}}
    H --> E[("engine<br/>tables · items · indexes")]
    E -->|"status + parsed response"| B
    B -->|"response or modeled exception"| C
    R[("recordings of real DynamoDB<br/>tests/fixtures/real")] -. "replayed by the tests" .-> E
```

botocore still validates parameters, runs the resource layer that converts Python values, and raises modeled
exceptions; the simulator only supplies what DynamoDB would have answered. Details: [how it works](docs/how-it-works.md).

## How close is it to real DynamoDB?

The same scenarios, run on real DynamoDB and on each emulator ([method and every number](docs/comparison.md)):

<!-- scores -->
Held-out scenarios (25 scenarios, 215 calls; the engine was frozen before they were written and not changed after):

| | aws-dynamodb-simulator | moto 5.2 | LocalStack 3.8.1 |
|---|---|---|---|
| Scenarios that agree with real DynamoDB | 21 of 25 | 0 of 25 | 0 of 25 |
| Calls with the same outcome (success, or the same error) | 98.1% | 81.9% | 98.6% |
| Calls with the same response fields and values | 96.7% | 50.7% | 80.9% |
<!-- /scores -->

> [!NOTE]
> The held-out numbers are the ones to expect on calls nobody has recorded yet. The numbers on the scenarios the
> engine was developed and corrected on, and every difference, are in the [comparison](docs/comparison.md).

## Documentation

| Guide | What is in it |
|---|---|
| [Getting started](docs/getting-started.md) | Install, pytest fixture, the client and the resource layer, inspecting state |
| [Recipes](docs/recipes.md) | Single-table design, conditional writes, transactions, streams, TTL, retries, multi-attribute indexes, tags |
| [A pipeline with other simulators](https://github.com/phungmanhcuong/aws-lambda-simulator/blob/main/docs/recipes.md#a-pipeline-upload-queue-function-table) | An S3 upload, an SQS queue, a Lambda function and a DynamoDB table in one test |
| [Migrating](docs/migrating.md) | From moto, LocalStack or DynamoDB Local; using it next to moto |
| [Errors](docs/errors.md) | Which exception for which situation; batches; `NotSimulated` |
| [FAQ](docs/faq.md) | aioboto3, PynamoDB, Scan order, threads, xdist, TTL, regions |
| [Reference](docs/reference.md) | The operations simulated, and `Simulator` |
| [How it works](docs/how-it-works.md) | The botocore hook, the engine, how recordings become tests |
| [Comparison](docs/comparison.md) | Agreement with real DynamoDB, next to moto and LocalStack |
| [Real DynamoDB findings](docs/real-dynamodb-findings.md) | Behaviours of real DynamoDB that surprised the first version of the engine |
| [Limits](docs/limits.md) | What is not simulated |
| [Stories](docs/stories.md) | Every test, as Given / When / Then: what the simulator is checked to do |
| [Related projects](docs/related.md) | moto, DynamoDB Local, LocalStack and others, and what their issue trackers showed |

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the setup, the tests and how a new
behaviour gets recorded. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). Not affiliated with Amazon Web Services. "Amazon DynamoDB" is a trademark of Amazon.com, Inc. or its
affiliates; see [NOTICE](NOTICE).
