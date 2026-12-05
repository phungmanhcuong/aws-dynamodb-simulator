# Reference

## `Simulator`

```python
Simulator(clock=None)
```

| Member | Meaning |
|---|---|
| `clock` | A function returning a timezone-aware `datetime`; used for `CreationDateTime`. Default: the current time |
| `start()` / `stop()` | Begin and end serving DynamoDB calls; also `with Simulator():` |
| `calls` | The calls served so far: `[(operation name, parameters), ...]` |
| `engine` | The in-memory state (`engine.tables`), for assertions in tests |

Only the `dynamodb` service is served. Other services' clients are not touched.

## Operations

| Area | Operations |
|---|---|
| Tables | `CreateTable`, `DescribeTable`, `DeleteTable`, `ListTables`, `UpdateTimeToLive`, `DescribeTimeToLive` |
| Items | `PutItem`, `GetItem`, `UpdateItem`, `DeleteItem` |
| Reading many | `Query`, `Scan` |
| Batches | `BatchWriteItem`, `BatchGetItem` |
| Transactions | `TransactWriteItems`, `TransactGetItems` |

Any other operation raises `NotSimulated`.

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
| Time to live | the setting is stored and described; items are never expired |

## Errors

Errors are raised by botocore as `ClientError` or the modeled subclass (`ConditionalCheckFailedException`,
`ResourceNotFoundException`, `ResourceInUseException`, `TransactionCanceledException`), with the code and, for the
recorded cases, the message of real DynamoDB.
