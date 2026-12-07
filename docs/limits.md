# Limits

## Not simulated

Any operation outside the [reference](reference.md) raises `NotSimulated`. In particular: on-demand backups and restores, global tables, import and export, Kinesis destinations, contributor insights, resource policies. aiobotocore / aioboto3 clients are not answered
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
| Sizes | The 400 KB item limit and the 1 MB page limit are estimated from attribute sizes |
| Legacy parameters | `Expected`, `AttributeUpdates`, `KeyConditions`, `QueryFilter`, `ScanFilter`, `AttributesToGet` and `ConditionalOperator` are evaluated, with the checks recorded; mixed with expression parameters they are refused as on DynamoDB |
| `BatchGetItem` order | Items come in the order of the keys; real DynamoDB returns them in no defined order |
| Parallel `Scan` | every item belongs to one segment, but not to the segment real DynamoDB would choose |
| Messages | Error codes follow the recordings; messages are exact for the recorded cases and may differ in wording elsewhere |
| Stream records | One shard per table, records in write order. On-demand tables on real DynamoDB have several shards, so the order across shards differs |
| `LastEvaluatedKey` when a page ends at the last item | Real DynamoDB sometimes returns one and sometimes not for the same request. `Simulator(page_end_key="auto")` follows the rule that fitted most recordings; `"always"` and `"never"` pin it |

## Differences the held-out scenarios found

Each release is scored once on a held-out file written after the engine was frozen; its misses are listed here and
not fitted.

**0.2.0** (`holdout_b.json`, 28 scenarios; 3 left out because they named a stream without a reference, 4 of the
other 25 differ). On this file LocalStack 3.8.1 took the same success-or-error path as real DynamoDB on slightly
more calls than this simulator (98.6% against 98.1%), but agreed on no whole scenario; see the
[comparison](comparison.md).

| Topic | Real DynamoDB | The simulator |
|---|---|---|
| An `AttributeValue` with two data types inside `BatchWriteItem` | `ValidationException`: "Supplied AttributeValue has more than one datatypes set" | accepted, or an internal error |
| A transaction item naming two actions (`Put` and `Update`) | `ValidationException`: "TransactItems can only contain one of Check, Put, Update or Delete" | an internal error |
| Legacy `Expected` with both `Exists` and `ComparisonOperator` | `ValidationException` | evaluated |
| `ItemCollectionMetrics` on a table with a local index | returned when asked for | not returned |
| `ConsumedCapacity` with `INDEXES` | per index | table only |
| `LastDecreaseDateTime` after lowering provisioned throughput | present | absent |

After 0.2.0 these were fixed from the recordings (version after 0.2.0): all 25 scenarios of this file agree now; the
file no longer counts as held out.

**0.1.0** (`holdout_a.json`, 39 scenarios). 0.1.0 agreed on 26; after the 0.2.0 fixes 38 agree. The one left is the
page-end `LastEvaluatedKey` above, which real DynamoDB does not repeat.

## What "checked against real DynamoDB" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of DynamoDB. If you find a difference, the most useful report is a scenario file that shows it.
