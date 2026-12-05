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

## What "checked against real DynamoDB" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of DynamoDB. If you find a difference, the most useful report is a scenario file that shows it.
