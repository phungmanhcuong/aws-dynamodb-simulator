# FAQ

## Does it work with aioboto3 / aiobotocore?

No. The simulator hooks the synchronous botocore client; aiobotocore clients go through their own async code path,
which the hook does not reach (measured for the SQS simulator of the same family). Use DynamoDB Local for async code.

## Does PynamoDB work?

PynamoDB calls botocore directly, so its calls go through the hook. Give its models a region and dummy credentials
(the `dynamodb_simulator` fixture sets both in the environment).

## Why is my `Scan` order different from production?

Real DynamoDB returns items in its internal hash order, which nobody can reproduce; the simulator returns them in key
order. Do not depend on `Scan` order. Counts and unpaged results agree ([limits](limits.md)).

## Can I make a call fail?

`sim.fail_next(operation="*", code="ProvisionedThroughputExceededException", ...)`, and
`sim.unprocessed_next(n)` / `sim.unprocessed_next(n, "BatchGetItem")` for partial batches ([recipes](recipes.md)).

## Is it thread-safe? Can I use pytest-xdist?

Calls are answered in the calling thread with no locking: concurrent writes from your own threads are not ordered as
DynamoDB would order them. pytest-xdist workers are separate processes, each with its own simulators: that works.

## Are items with an expired TTL removed?

Only when the test says so: `sim.expire_items()` removes what DynamoDB would have removed by the simulator's clock.

## Do tables live per region?

Yes, since 0.3.0, as on AWS: a client in another region does not see the table.

## I found a difference from real DynamoDB. What is the most useful report?

A scenario in the JSON form of `tests/fixtures/scenarios` with what real DynamoDB returned; see
[how it works](how-it-works.md) and [CONTRIBUTING](../CONTRIBUTING.md).
