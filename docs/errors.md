# Errors

The simulator raises what botocore raises for real DynamoDB: a `botocore.exceptions.ClientError`, or the modeled
subclass (`ConditionalCheckFailedException`, `ResourceNotFoundException`, `TransactionCanceledException`, ...).

```python
import boto3
from dynamodb_simulator import Simulator

with Simulator():
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    try:
        ddb.get_item(TableName="missing", Key={"id": {"S": "x"}})
    except ddb.exceptions.ResourceNotFoundException as e:
        assert e.response["Error"]["Message"] == "Requested resource not found"
    try:
        ddb.query(TableName="missing", KeyConditionExpression="id = :v",
                  ExpressionAttributeValues={":v": {"S": "x"}, ":unused": {"S": "y"}})
    except ddb.exceptions.ClientError as e:          # the expression is checked before the table
        assert e.response["Error"]["Code"] == "ValidationException"
```

## The ones tests meet most

| Situation | Code |
|---|---|
| table or index does not exist | `ResourceNotFoundException` |
| a condition expression is false | `ConditionalCheckFailedException` (the item with `ReturnValuesOnConditionCheckFailure`) |
| a transaction item fails | `TransactionCanceledException` with one `CancellationReasons` entry per item |
| two writes to one item in a transaction, bad expressions, wrong key types, sizes over the limits | `ValidationException` |
| throttling (only when a test asks: `sim.fail_next()`) | `ProvisionedThroughputExceededException` or the code you give |
| create a table that exists, change a table that is changing | `ResourceInUseException` |
| delete a table with deletion protection | `ValidationException` |
| tags on a table that does not exist | `ResourceNotFoundException` (`ResourceArn: ... not found`) |
| point-in-time recovery settings of a table that does not exist | `TableNotFoundException` |

A `ValidationException` message is the one real DynamoDB sends for the recorded cases (the order of checks too:
an expression error wins over a missing table, as above).

## Batches do not raise for single items

`BatchWriteItem` and `BatchGetItem` answer with `UnprocessedItems` / `UnprocessedKeys`; your code must retry them.
`sim.unprocessed_next(n)` and `sim.unprocessed_next(n, "BatchGetItem")` make that happen in a test.

## `NotSimulated`

An operation or option outside the [reference](reference.md) raises `dynamodb_simulator.NotSimulated` (a
`NotImplementedError`) naming it. It is not a `ClientError`: a test that hits it shows a gap of the simulator.
