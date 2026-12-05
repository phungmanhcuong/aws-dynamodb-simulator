# What real Amazon DynamoDB does

Behaviours found in the recordings (region ap-southeast-1, December 2026, boto3 1.44) that the first version of the
engine got wrong, or that differ from what is commonly assumed.

## Paging

| Request | Real DynamoDB |
|---|---|
| `Query` with `Limit` equal to the number of matching items | no `LastEvaluatedKey`: the page ended at the last item |
| `Query` with `Limit` and a filter that matches nothing on the page | `Items` empty, `ScannedCount` equal to the limit, and a `LastEvaluatedKey` |
| `Scan` over several partition keys | the order is DynamoDB's hash order, not the order of the keys; a `Scan` with `Limit` cannot be predicted |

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
