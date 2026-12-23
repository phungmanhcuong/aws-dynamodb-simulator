# Limits

## Not simulated

Any operation outside the [reference](reference.md) raises `NotSimulated`. In particular: on-demand backups and restores, global tables, import and export,
Kinesis destinations, contributor insights, resource policies. So does an option with an effect the simulator does not have:
`ResourcePolicy`, `GlobalTableSourceArn` and `VectorIndexes` of `CreateTable`, `ReplicaUpdates`, `SSESpecification`,
`OnDemandThroughput`, `WarmThroughput` and `DisassociationProtectionEnabled` of `UpdateTable`. aiobotocore / aioboto3 clients are not answered
([FAQ](faq.md)).

## Simulated with a difference

| Topic | Difference |
|---|---|
| `Scan` order | Items come sorted by key. Real DynamoDB returns them in its internal hash order, so a `Scan` with `Limit` or `ExclusiveStartKey` over several partition keys returns other pages than real DynamoDB. Counts and unpaged results agree |
| Ties in a local index | Items with equal index sort keys come in the order of the table's sort key; real DynamoDB uses another order |
| A table created right after it was reported missing | usable at once; real DynamoDB may answer `ResourceNotFoundException` for some seconds |
| Time to live changes | one change per table is accepted, the next is refused for one hour of the simulator's clock (`sim.clock.advance(3600)`); real DynamoDB's interval is about an hour |
| Tags, point-in-time recovery | applied at once; on real DynamoDB a tag change shows in `ListTagsOfResource` some seconds later, and `UpdateContinuousBackups` right after `CreateTable` is refused (`ContinuousBackupsUnavailableException`) for up to a minute |
| Regions | each region has its own tables; a table created in another region is usable at once (real: some seconds) |
| Table and index state | A table is `ACTIVE` at the next call. After `UpdateTable` an index shows `CREATING` or `UPDATING` once and is then `ACTIVE`; real DynamoDB takes minutes, and how long is not repeatable |
| Consistency | Every read sees every write. Global secondary indexes are never behind |
| Time to live | Items are not expired by themselves: a test calls `sim.expire_items()` to remove what real DynamoDB would remove (it does so within days, at a time no test can wait for) |
| Capacity | `ConsumedCapacity` is estimated from item sizes (a 399 KB item: 390 units here, 391 on real DynamoDB), per index when asked for `INDEXES`; throttling happens only when a test asks for it with `sim.fail_next()` |
| `SSESpecification`, `OnDemandThroughput`, `WarmThroughput` of `CreateTable` | accepted without effect, and not shown by `DescribeTable` |
| `ClientRequestToken` | A token is remembered until `reset()`; real DynamoDB forgets it after about ten minutes |
| Sizes | The 400 KB item limit and the 1 MB page limit are estimated from attribute sizes |
| Legacy parameters | `Expected`, `AttributeUpdates`, `KeyConditions`, `QueryFilter`, `ScanFilter`, `AttributesToGet` and `ConditionalOperator` are evaluated, with the checks recorded; mixed with expression parameters they are refused as on DynamoDB |
| `BatchGetItem` order | Items come in the order of the keys; real DynamoDB returns them in no defined order |
| Parallel `Scan` | every item belongs to one segment, but not to the segment real DynamoDB would choose |
| Messages | Error codes follow the recordings; messages are exact for the recorded cases and may differ in wording elsewhere |
| Stream records | One shard per table, records in write order. On-demand tables on real DynamoDB have several shards, so the order across shards differs |
| `LastEvaluatedKey` when a page ends at the last item | Real DynamoDB sometimes returns one and sometimes not for the same request. `Simulator(page_end_key="auto")` follows the rule that fitted most recordings; `"always"` and `"never"` pin it |

## Not checked against AWS yet

0.4.0 and 0.4.1 were written without access to an AWS account. These answers follow the wording or the arithmetic of neighbouring
recordings; the error code or the field is right, the exact text or number may not be:

| Topic | What the simulator does |
|---|---|
| A value outside an option's list (`Select="Count"`, `BillingMode="ON_DEMAND"`) | `ValidationException` in the wording recorded for `AttributeType`; the order of the listed values may differ |
| `CreateTable` without `KeySchema` or `AttributeDefinitions`, an empty or repeated index update, a function with a wrong number of operands, a key compared with another attribute | `ValidationException`, own wording |
| `ConsumedCapacity` of `ExecuteStatement` writes, `BatchExecuteStatement`, `ExecuteTransaction` and `TransactGetItems` | As for the same reads and writes through the other operations; twice that in a transaction |
| `CancellationReasons` of a failed transaction, and the `Item` of a failed PartiQL statement | `Message` and, with `ReturnValuesOnConditionCheckFailure`, `Item`, as the API reference describes them; the recordings keep only an error's code and message |
| `ItemCollectionMetrics` of `BatchWriteItem` and `TransactWriteItems` | One entry per item collection, sized as for `PutItem` (recorded) |
| `ListStreams` in pages, `DescribeStream` with `ExclusiveStartShardId` or `ShardFilter` | One shard, which has no successor |

## Where real DynamoDB gives no fixed answer

The recordings that still differ from the simulator are of these kinds. A fixed answer is no use to a test, so none is
invented:

- the order of a `Scan` over several partition keys, of `BatchGetItem`, of ties in an index, of listed tags and of sets in
  PartiQL answers;
- whether a page that ends at the last item carries a `LastEvaluatedKey`;
- `ItemCount` and `TableSizeBytes` (0 for a new table; AWS updates them about every six hours);
- a table that is still settling: tags "being updated", a second change of deletion protection within 15 seconds, backups
  right after `CreateTable`, an index being removed that still checks types;
- internal errors of the service.

## What files written after the code found

These numbers are what to expect on requests that nobody has recorded yet. Each file was scored once on code that had not
seen it. Most of what they found was fixed later, so their scores today say less.

| File | Agreed on the first run | Today |
|---|---|---|
| Held-out file of 0.1.0 (Gemini) | 26 of 39 scenarios | 38 |
| Held-out file of 0.2.0 (Gemini) | 21 of 25 | 25 |
| Held-out file of 0.3.0 (Gemini) | 8 of 29 | 20 |

A scenario counts only when every request in it agrees, and these files were written to break an emulator. On the file of
0.2.0 LocalStack 3.8.1 took the same success-or-error path as real DynamoDB on slightly more calls (98.6% against 98.1%), but
agreed on no whole scenario; see the [comparison](comparison.md).

## What "checked against real DynamoDB" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of DynamoDB. If you find a difference, the most useful report is a scenario file that shows it.
