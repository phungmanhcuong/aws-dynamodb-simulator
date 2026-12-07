# Reference

## `Simulator`

```python
Simulator(clock=None, page_end_key="auto")
```

| Member | Meaning |
|---|---|
| `clock` | A `Clock` (call it for the time; `advance(seconds)` moves it), or the function returning an aware `datetime` you passed; used for `CreationDateTime`, stream records, time-to-live expiry and the one-hour time-to-live change window |
| `page_end_key` | Whether a page that ends exactly at the last item carries a `LastEvaluatedKey`. Real DynamoDB does both. `"auto"` (default) follows the recorded cases, `"always"` and `"never"` let a test force each path of a pagination loop |
| `start()` / `stop()` | Begin and end serving DynamoDB calls; also `with Simulator():` |
| `calls` | The calls served so far: `[(operation name, parameters), ...]` |
| `items(table, region=None)` | The items of a table as plain Python values (`str`, `Decimal`, `bytes`, `set`, `list`, `dict`), in key order, read without a call. `KeyError` if there is no such table |
| `reset()` | Drop every table, item, stream, pending fault and recorded call; keep the clock and `page_end_key` |
| `engine` | The in-memory state (`engine.regions[region][name]`, `engine.streams`); internal, may change between versions: prefer `items()` |
| `expire_items(now=None)` | Delete the items whose time-to-live attribute has passed, as the service does in the background; returns how many. With a stream, each is a `REMOVE` record with the service's `userIdentity` |
| `fail_next(operation="*", code="ProvisionedThroughputExceededException", message=..., status=400, times=1)` | Make the next call of that operation fail with this error, to test retries |
| `unprocessed_next(count, operation="BatchWriteItem")` | Leave the last `count` requests of the next `BatchWriteItem` in `UnprocessedItems`, or with `"BatchGetItem"` the last `count` keys of the next `BatchGetItem` in `UnprocessedKeys` |

The `dynamodb` and `dynamodbstreams` services are served. Other services' clients are not touched.

Public names: `from dynamodb_simulator import Simulator, Clock, DynamoError, NotSimulated`. pytest fixtures
(`pytest11` entry point): `dynamodb_simulator` (a started `Simulator`; dummy AWS credentials and region us-east-1 in
the environment for the test) and `dynamodb_client`.

## Operations

| Area | Operations |
|---|---|
| Tables | `CreateTable`, `DescribeTable`, `UpdateTable`, `DeleteTable`, `ListTables`, `UpdateTimeToLive`, `DescribeTimeToLive` |
| Tags | `TagResource`, `UntagResource`, `ListTagsOfResource` (and tags given to `CreateTable`) |
| Point-in-time recovery settings | `DescribeContinuousBackups`, `UpdateContinuousBackups` (restores are not simulated) |
| Items | `PutItem`, `GetItem`, `UpdateItem`, `DeleteItem` |
| Reading many | `Query`, `Scan` |
| Batches | `BatchWriteItem`, `BatchGetItem` |
| Transactions | `TransactWriteItems`, `TransactGetItems` |
| PartiQL | `ExecuteStatement`, `BatchExecuteStatement`, `ExecuteTransaction` |
| Streams (the `dynamodbstreams` client) | `ListStreams`, `DescribeStream`, `GetShardIterator`, `GetRecords` |

Any other operation raises `NotSimulated`.

## Tables

| | |
|---|---|
| Billing | `PAY_PER_REQUEST` and `PROVISIONED` with `ProvisionedThroughput`, described as real DynamoDB describes each; capacity is never enforced (use `fail_next` to test throttling) |
| `UpdateTable` | billing mode, throughput, `StreamSpecification`, and `GlobalSecondaryIndexUpdates` (`Create`, `Delete`); the answer reads `UPDATING` / `CREATING` / `DELETING` as on real DynamoDB and the change is complete at the next call |
| Names | a table can be named by its ARN in `TableName` |
| Regions | each region has its own tables, as on AWS |
| Deletion protection, table class | `DeletionProtectionEnabled` and `TableClass` (`STANDARD`, `STANDARD_INFREQUENT_ACCESS`) on `CreateTable` and `UpdateTable`; `TableClassSummary` once a class was given; a protected table cannot be deleted |
| Global indexes with multi-attribute keys | up to four HASH and four RANGE attributes; a query needs an equality on every HASH attribute and is sorted by the RANGE attributes in order |
| Limits | 20 global indexes, 255-byte key attribute names, key sizes of 2048 and 1024 bytes, 400 KB items, 32 nesting levels, 100 operands of `IN`, 25 and 100 requests per batch, 100 items per transaction |

## Streams

A table with `StreamSpecification` has one stream with one shard. Every write that changes an item adds a record
(`INSERT`, `MODIFY`, `REMOVE`) with `Keys`, `NewImage` / `OldImage` by `StreamViewType`, `SequenceNumber` and
`SizeBytes`; a write that changes nothing adds none. Iterator types `TRIM_HORIZON`, `LATEST`, `AT_SEQUENCE_NUMBER`,
`AFTER_SEQUENCE_NUMBER`. A disabled stream stays readable.

## PartiQL

| Statement | Supported |
|---|---|
| `SELECT` | `*` or a list of paths; `FROM "table"` or `"table"."index"`; `WHERE` with `=`, `<>`, `<`, `<=`, `>`, `>=`, `AND`, `OR`, `NOT`, `IN [...]`, `BETWEEN`, `IS MISSING`, `IS NOT MISSING`, `begins_with`, `contains`, `attribute_exists`, `attribute_type`, `size`; `ORDER BY` a key; `Limit` and `NextToken` |
| `INSERT INTO "table" VALUE {...}` | strings, numbers, booleans, `null`, lists `[...]`, maps `{...}`, sets `<<...>>`, `?` parameters |
| `UPDATE` | `SET` (values, `+`, `-`, `list_append`, `set_add`, `set_delete`), `REMOVE`, `RETURNING ALL OLD *`, `ALL NEW *`, `MODIFIED OLD *`, `MODIFIED NEW *` |
| `DELETE` | with the full key, further conditions, `RETURNING ALL OLD *` |
| `EXISTS(SELECT ...)` | in `ExecuteTransaction` |

## Legacy parameters

`Expected`, `AttributeUpdates`, `KeyConditions`, `QueryFilter`, `ScanFilter`, `ConditionalOperator` and
`AttributesToGet` work, with every `ComparisonOperator`; mixing one with its expression counterpart is refused as on
real DynamoDB.

## Expressions

| Expression | Supported |
|---|---|
| `ConditionExpression`, `FilterExpression` | `=`, `<>`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `IN`, `AND`, `OR`, `NOT`, parentheses, `attribute_exists`, `attribute_not_exists`, `attribute_type`, `begins_with`, `contains`, `size` |
| `KeyConditionExpression` | the partition key with `=`, and one sort-key condition: `=`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `begins_with` |
| `UpdateExpression` | `SET` (values, `+`, `-`, `if_not_exists`, `list_append`), `REMOVE`, `ADD` (numbers and sets), `DELETE` (sets), nested map paths and list indexes |
| `ProjectionExpression` | top-level attributes, nested paths, list indexes |
| Names and values | `ExpressionAttributeNames`, `ExpressionAttributeValues`; unused and undefined ones are rejected with DynamoDB's messages; reserved words are rejected as attribute names |

## Behaviour covered

| Behaviour | Notes |
|---|---|
| Data types | `S`, `N`, `B`, `BOOL`, `NULL`, `L`, `M`, `SS`, `NS`, `BS`; numbers normalised as DynamoDB stores them, 38 significant digits, the magnitude limits |
| Keys | partition and sort keys of type `S`, `N`, `B`; key and item validation with DynamoDB's messages |
| Return values | `ALL_OLD`, `ALL_NEW`, `UPDATED_OLD`, `UPDATED_NEW`, `ReturnValuesOnConditionCheckFailure` |
| Query | order by sort key, `ScanIndexForward`, `Limit`, `ExclusiveStartKey`, `Count` and `ScannedCount`, `Select` |
| Indexes | local and global secondary indexes; `KEYS_ONLY`, `INCLUDE`, `ALL`; sparse indexes; the index rules for `Select` and `ConsistentRead` |
| Batches and transactions | the 25-request limit, duplicate keys, all-or-nothing transactions with cancellation reasons |
| Time to live | the setting is stored and described; items expire when the test calls `expire_items()` |
| Order of checks | a request is checked the way real DynamoDB checks it: expressions, values and parameters first, then the table, then what depends on the table |

## Errors

Errors are raised by botocore as `ClientError` or the modeled subclass (`ConditionalCheckFailedException`,
`ResourceNotFoundException`, `ResourceInUseException`, `TransactionCanceledException`), with the code and, for the
recorded cases, the message of real DynamoDB.

More in [errors](errors.md).
