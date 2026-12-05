# Related projects

Read through the GitHub API on 2026-12-05 before version 0.2.0: what each project is, and what this one took from
its issue tracker. Ideas only; no code was copied.

| Project | Licence | What it is | Fit for a Python unit test |
|---|---|---|---|
| [getmoto/moto](https://github.com/getmoto/moto) | Apache-2.0 | Mocks of many AWS services for boto3, DynamoDB among them | In process, no server; behaviour written from the documentation, see the [comparison](comparison.md) |
| DynamoDB Local (Amazon, closed source; samples in [awslabs/amazon-dynamodb-local-samples](https://github.com/awslabs/amazon-dynamodb-local-samples)) | AWS licence | Amazon's own local DynamoDB, a Java program | Closest to the service; needs Java or Docker and a port |
| [localstack/localstack](https://github.com/localstack/localstack) | Apache-2.0 (community image) | A local AWS in a container; its DynamoDB is DynamoDB Local | As DynamoDB Local, plus other services; needs Docker |
| [architect/dynalite](https://github.com/architect/dynalite) | Apache-2.0 | DynamoDB on LevelDB for Node.js | A server to start; no transactions, no PartiQL |

When Docker can run where the tests run, DynamoDB Local is the reference. This package is for the case where nothing
may be installed or started: pure Python inside the test process, a new empty account per `Simulator()`, and a list of
what it does not cover.

## What the issue trackers showed

The issues users discussed most name what an emulator gets wrong first. Each was checked here against real DynamoDB:

| Issue (comments) | Here in 0.2.0 |
|---|---|
| moto #7531, #7570, #3909; dynalite #71, #95: `ExclusiveStartKey` and `LastEvaluatedKey` wrong in some cases | start keys are validated as recorded (wrong attributes, wrong types, outside the key condition); whether a page that ends at the last item carries a key is not stable on real DynamoDB, so it is an option: `Simulator(page_end_key=...)` |
| moto #3866: key size limits not enforced (23) | 2048 bytes for a partition key and 1024 for a sort key, with the recorded messages |
| moto #5713, #9522, #5022: no validation of attributes and numbers | numbers of 38 digits and the magnitude limits, empty sets, duplicates in sets, empty attribute names, nesting of 32 levels |
| moto #4223: `batch_execute_statement` not supported (9); moto #6900 | `ExecuteStatement`, `BatchExecuteStatement` and `ExecuteTransaction`, recorded on real DynamoDB |
| moto #7595: no error for `ADD` of an empty set; moto #2580: `list_append` with `if_not_exists` | both recorded in the base scenarios |
| moto #7554, dynalite #50: paginated query with `ScanIndexForward=False` | recorded with start keys in both directions |
| moto #5345: `get_item` with an empty key | "The provided key element does not match the schema", and nothing before the table is looked up |
| moto #6696: special characters in a projection expression | names with dots and dashes through `ExpressionAttributeNames` |
| dynalite #98: transactions not supported (open) | `TransactWriteItems`, `TransactGetItems` with cancellation reasons, idempotency tokens and consumed capacity |
| dynalite #24, #99: expression support and parentheses | the expression grammar with the service's own error messages |
| dynalite #46: attribute definitions not validated against the key schema | recorded |
| dynalite #62: a way to force `UnprocessedItems` (open) | `Simulator.unprocessed_next(n)`; `Simulator.fail_next(...)` for throttling and other errors |
| LocalStack #236: time to live not implemented (15) | `Simulator.expire_items()` deletes what has expired, when the test asks |
| LocalStack #6306, #3851: stream records missing or with the wrong images | stream records by `StreamViewType`, recorded for every kind of write |
| LocalStack #789: `PutItem` on a missing table hangs | `ResourceNotFoundException` after the request itself was checked, in the order real DynamoDB uses |
| LocalStack #1205: speed | in process; the test suite of this repository replays about 1,500 calls in a second |

The lesson taken from those trackers: most reports are about what happens at the edges of a request (the last page,
the invalid input, the second error in one request), not about the main path. So this project records those edges on
real DynamoDB, and where the service itself is not repeatable (the key at the end of a page, the order of a `Scan`)
it says so and gives the test a switch.

## What Gemini was asked

Gemini 4 Neon was asked which missing features break application code most often. Its list was used as leads and
each item was recorded on real DynamoDB before it was written: validation before the table lookup, streams, PartiQL,
`UpdateTable`, provisioned capacity, the legacy parameters, limits, start-key validation, a time-to-live expiry hook
and fault injection were added. `ReturnItemCollectionMetrics`, tagging, parallel `Scan` in the service's own segment
assignment and the 1 MB page limit as the service counts it are still open ([limits](limits.md)).
