# Limits

## Not simulated

Any operation outside the [reference](reference.md) raises `NotSimulated`. In particular: PartiQL
(`ExecuteStatement` and the batch and transaction forms), streams, backups and point-in-time recovery, global
tables, `UpdateTable`, tagging, import and export, Kinesis destinations, contributor insights.

Options that raise `NotSimulated`: provisioned capacity (`BillingMode` other than `PAY_PER_REQUEST`), and the legacy
parameters `KeyConditions`, `QueryFilter`, `ScanFilter`.

## Simulated with a difference

| Topic | Difference |
|---|---|
| `Scan` order | Items come sorted by key. Real DynamoDB returns them in its internal hash order, so a `Scan` with `Limit` or `ExclusiveStartKey` over several partition keys returns other pages than real DynamoDB. Counts and unpaged results agree |
| Ties in a local index | Items with equal index sort keys come in the order of the table's sort key; real DynamoDB uses another order |
| Multi-attribute index keys | A global index with more than two key elements is stored, but queried by its first two |
| A table created right after it was reported missing | usable at once; real DynamoDB may answer `ResourceNotFoundException` for some seconds |
| Time to live changes | one change per table is accepted, the next is refused as on real DynamoDB within its interval (about an hour there, for the life of the simulator here) |
| Table state | A table is `ACTIVE` at the next call; index back-filling does not exist |
| Consistency | Every read sees every write. Global secondary indexes are never behind |
| Time to live | The setting is stored; items are not expired |
| Capacity | `ConsumedCapacity` is estimated from item sizes; throttling never happens |
| Sizes | The 400 KB item limit and the 1 MB page limit are estimated from attribute sizes |
| Legacy `Expected`, `AttributeUpdates` | ignored: use the expression parameters |
| Parallel `Scan` | every item belongs to one segment, but not to the segment real DynamoDB would choose |
| Messages | Error codes follow the recordings; messages are exact for the recorded cases and may differ in wording elsewhere |

## Differences the held-out scenarios found

The held-out file was scored once and the engine was not changed afterwards, so these remain (13 of 39 scenarios).
On this file LocalStack 3.8.1, which embeds Amazon's DynamoDB Local, took the same success-or-error path as real
DynamoDB more often than this simulator (96.3% of calls against 92.0%); see the [comparison](comparison.md).

| Topic | Real DynamoDB | The simulator |
|---|---|---|
| Order of checks | a request with an invalid expression or parameter is refused with `ValidationException` even when the table does not exist | the missing table is reported first (`ResourceNotFoundException`) |
| A condition that compares an operand with itself (`a = a`, `a BETWEEN a AND :v`) | `ValidationException`: "The first operand must be distinct from the remaining operands" | evaluated |
| Size limits | 20 global indexes per table, attribute names of 255 bytes in key schemas, 100 items in a transaction, 100 operands of `IN`, an empty `RequestItems` | not checked |
| Empty attribute names | refused in items and in `ExpressionAttributeNames` | accepted |
| `LastEvaluatedKey` when a filtered page ends exactly at the last item | absent in this file, present in an earlier recording | present (a rule fitted on four cases that this file contradicts) |
| `ExclusiveStartKey` outside the sort-key condition | `ValidationException`: "The provided starting key does not match the range key predicate" | the query runs |
| Time to live | a later change is sometimes accepted | refused after the first change |

## What "checked against real DynamoDB" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of DynamoDB. If you find a difference, the most useful report is a scenario file that shows it.
