# What real Amazon DynamoDB does

Behaviours found in the recordings (region ap-southeast-1, December 2026, boto3 1.44) that the first version of the
engine got wrong, or that differ from what is commonly assumed.

## Paging

| Request | Real DynamoDB |
|---|---|
| `Query` with `Limit` and a filter that matches nothing on the page | `Items` empty, `ScannedCount` equal to the limit, and a `LastEvaluatedKey` |
| `Scan` over several partition keys | the order is DynamoDB's hash order, not the order of the keys; a `Scan` with `Limit` cannot be predicted |
| `Query` with `Limit`, page ending exactly at the last item | no `LastEvaluatedKey` on a table or a global index without a filter; a `LastEvaluatedKey` with a filter, or on a local index (4 recorded cases) |
| `ExclusiveStartKey` of a key that does not exist | the query goes on after the place where it would be |
| `ExclusiveStartKey` with another partition key | `ValidationException`: "The provided starting key is outside query boundaries based on provided conditions" |
| items with equal sort keys in a local index | returned in an order that is neither the table's sort key order nor insertion order |

## Indexes

| Request | Real DynamoDB |
|---|---|
| `ProjectionExpression` naming an attribute a global index does not hold | `ValidationException`: "Global secondary index gsi does not project [attr]" |
| the same on a local index | the attribute is fetched from the table and returned |
| a filter on an attribute an index does not hold | `ValidationException` for both kinds of index |
| an empty string for an index key attribute | refused on `PutItem` and on `UpdateItem`, with different messages |
| a global index with three key elements | accepted (multi-attribute keys) |
| a local index on the table's own sort key | accepted |

## Batches and transactions

| Request | Real DynamoDB |
|---|---|
| 26 writes across two tables / in one table | "Too many items requested for the BatchWriteItem call" / a constraint message on `requestItems` |
| a transaction item that an index cannot take, or an update that does not fit the stored value | `TransactionCanceledException` with the reason `ValidationError`, not a `ValidationException` |
| the same `ClientRequestToken` with the same request / another request | succeeds and changes nothing / `IdempotentParameterMismatchException` |
| a table that a request just found missing, then created | writes and transactions on it answered `ResourceNotFoundException` for some seconds although `DescribeTable` showed it `ACTIVE` (not simulated) |
| a second `UpdateTimeToLive` change | `ValidationException`: "Time to live has been modified multiple times within a fixed interval" |

## Expressions

| Request | Real DynamoDB |
|---|---|
| `size = :v` as a condition | accepted: `size` is read as an attribute name here |
| a reserved word as an attribute name (`name`, `total`) | `ValidationException`: "Attribute name is a reserved keyword" |
| an unused `ExpressionAttributeValues` entry | rejected, also when the condition would have failed anyway |
| two clauses on the same path (`ADD ss :a DELETE ss :b`) | "Two document paths overlap with each other" |

## Values

| Request | Real DynamoDB |
|---|---|
| `{"N": "0010.500"}` / `{"N": "-0"}` | returned as `10.5` / `0` |
| a number with 39 significant digits, or a magnitude above 1E+126 | `ValidationException` |
| a string given for a binary attribute through boto3 | stored as the UTF-8 bytes of the string |
| string and number sets | returned sorted |

## Messages

Write operations prefix validation messages with "1 validation error detected: " where read operations do not: the
same undefined placeholder is "1 validation error detected: Invalid ConditionExpression: ..." on `PutItem` and
"Invalid FilterExpression: ..." on `Scan`.

## Tables

| Request | Real DynamoDB |
|---|---|
| `CreateTable` | answers `CREATING` without `WarmThroughput`; `DescribeTable` then shows `ACTIVE`, `WarmThroughput` and `LastUpdateToPayPerRequestDateTime` |
| `DescribeTable` on a missing table / `GetItem` on a missing table | "Requested resource not found: Table: x not found" / "Requested resource not found" |
| `UpdateTimeToLive` enabling what is enabled | `ValidationException`: "TimeToLive is already enabled" |

## Updates and conditions, continued

| Request | Real DynamoDB |
|---|---|
| `SET l[50] = :a, l[10] = :b` on a three-element list | both are appended, in the order of their indexes: `:b` then `:a` |
| `REMOVE` of an attribute that is absent, or of a list index past the end | succeeds; `REMOVE` below a parent that is absent or not a map is refused |
| `UpdateItem` with only `REMOVE` or `DELETE` on a key that has no item | creates nothing and returns nothing, also with `ReturnValues=ALL_NEW` |
| `a <> :v` where `a` is absent (also on a missing item) | true |
| `size(n)` on a number, a boolean or a null | the condition fails; it is not a validation error |
| `b < :t` where `:t` is a boolean, a map, a list or a set | `ValidationException` before the item is read: "Incorrect operand type for operator or function" |
| `BETWEEN :n AND :s` with bounds of different types, `attribute_type(a, :x)` with `:x` not a type name | `ValidationException` with its own message |
| an empty expression string, empty `ExpressionAttributeNames` or `ExpressionAttributeValues` | `ValidationException` |
| `{"NULL": false}` | `ValidationException`: "Null attribute value types must have the value of true" |
| `ProjectionExpression "l[2], l[0].x"` | list elements come back in the order of the list; paths into the same element are merged |
