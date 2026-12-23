# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [0.4.1] - 2026-12-23

### Fixed
- A failed `TransactWriteItems` gives each reason its `Message`, and the stored `Item` when that action asked for it with
  `ReturnValuesOnConditionCheckFailure="ALL_OLD"`. Before, the option was read and had no effect.
- The same option in PartiQL: `ExecuteStatement`, `BatchExecuteStatement` and `ExecuteTransaction`.
- `ReturnItemCollectionMetrics` of `BatchWriteItem` and `TransactWriteItems`; it was ignored.
- `DisassociationProtectionEnabled` of `UpdateTable` raises `NotSimulated`; it was ignored.

## [0.4.0] - 2026-12-23

### Changed
- A value outside an option's list is refused with `ValidationException`. Before, `ReturnConsumedCapacity="Total"`,
  `Select="Count"` or `BillingMode="ON_DEMAND"` were accepted and had no effect, so the mistake showed first on AWS.
- An option with an effect that is not simulated raises `NotSimulated` instead of being ignored: `ResourcePolicy`,
  `GlobalTableSourceArn`, `GlobalTableSettingsReplicationMode`, `VectorIndexes`, `ReplicaUpdates`, `OnDemandThroughput` and
  others ([limits](docs/limits.md)).
- The tests are stories: [docs/stories.md](docs/stories.md) lists what the simulator is checked to do.
- [docs/limits.md](docs/limits.md) is rewritten from a new check of every entry.

### Added
- `ConsumedCapacity` for `TransactGetItems` and for PartiQL writes, batches and transactions.
- `ListStreams` in pages (`Limit`, `ExclusiveStartStreamArn`, `LastEvaluatedStreamArn`).

### Fixed
- Malformed requests that ended in a Python error are a `ValidationException`: `CreateTable` without `KeySchema`, functions
  without operands, a key compared with an attribute, empty or repeated index updates, unknown actions in
  `AttributeUpdates`. Found by altering the recorded requests at random; 247,238 such
  requests end without a Python error now.
- `expire_items()` expires items in every region, not only in the region of the last call; `ListStreams` shows the streams of
  its own region.

## [0.3.0] - 2026-12-07

### Added
- Recorded on real DynamoDB first (`features_0_3.json`: first run 0 of 5, now 5 of 5): tables per region; tags
  (`TagResource`, `UntagResource`, `ListTagsOfResource`, `Tags` on `CreateTable`); deletion protection; table class;
  point-in-time recovery settings; global indexes with multi-attribute keys.
- `Clock` with `advance()`; the one-hour time-to-live change window on it; `Simulator.items()`, `Simulator.reset()`,
  `unprocessed_next(n, "BatchGetItem")`; pytest fixtures `dynamodb_simulator` and `dynamodb_client`.
- Docs: [recipes](docs/recipes.md), [migrating](docs/migrating.md), [errors](docs/errors.md), [FAQ](docs/faq.md); every
  Python block in the guides runs in the tests.

- From the Gemini review of the plan, each recorded on real DynamoDB (`gemini_r5.json`: first run 0 of 5, now 5 of
  5): tag limits (50 tags, 128/256 characters) and index ARNs refused; `RecoveryPeriodInDays` with recovery being
  turned off refused; at most four HASH and four RANGE attributes, and RANGE conditions left to right; table ARNs inside
  `BatchGetItem`, `BatchWriteItem`, `TransactGetItems`, `TransactWriteItems` (answered under the ARN); `"1"` and `"1.0"`
  are one item in a transaction but two keys in `BatchGetItem` (read once); `ADD` on a list element.

### Fixed (from the Gemini review of the 0.3.0 diff, each checked in the code)
- A lock per call (the engine keeps the region of the current call); malformed ARNs and binary values in batch
  errors no longer crash; `ADD` on a path that is not a map or list element is a `ValidationException`; transaction
  keys are checked before they are compared; RANGE conditions of multi-attribute indexes are type-checked, and items
  without a trailing RANGE attribute sort first; a class given at creation is not a class switch; recovery times never
  cross; tag keys may not be empty or hold tabs and newlines.

### Changed
- Tables are per region (they were shared by all regions).
- `docs/limits.md`: the broken table is whole again; multi-attribute indexes and the TTL window rows updated.

## [0.2.1] - 2026-12-05

### Fixed
- Found by the 0.2.0 held-out file, each recorded on real DynamoDB: a `BatchWriteItem` entry with both or neither of
  `PutRequest` and `DeleteRequest`, and a transaction item with two actions, are refused with the recorded messages
  (0.2.0 failed with an internal error); legacy `Expected` with both `Exists` and `ComparisonOperator` is refused;
  `ItemCollectionMetrics` for tables with a local index; `ConsumedCapacity` per index for `INDEXES`; the index
  throughput shown by the `UpdateTable` call that switches to on-demand.
- `BatchGetItem` returns `ConsumedCapacity` when asked for.

## [0.2.0] - 2026-12-05

### Added
- `UpdateTable`: billing mode, provisioned throughput, stream settings, creating and deleting a global index.
- Provisioned tables (`BillingMode="PROVISIONED"`), described as real DynamoDB describes them.
- DynamoDB Streams: `StreamSpecification`, and `ListStreams`, `DescribeStream`, `GetShardIterator`, `GetRecords`
  through the `dynamodbstreams` client.
- PartiQL: `ExecuteStatement`, `BatchExecuteStatement`, `ExecuteTransaction`.
- The legacy parameters `Expected`, `AttributeUpdates`, `KeyConditions`, `QueryFilter`, `ScanFilter`,
  `ConditionalOperator`.
- Hooks for tests: `Simulator.expire_items()`, `fail_next()`, `unprocessed_next()`, and
  `Simulator(page_end_key=...)`.
- Limits: 20 global indexes, 255-byte key attribute names, key sizes, 32 nesting levels, 100 operands of `IN`, 100
  keys of a `BatchGetItem`, 100 items of a transaction; empty attribute names are refused.
- `ConsumedCapacity` of `TransactWriteItems`; a table named by its ARN.
- [docs/related.md](docs/related.md): the closest projects and what their issue trackers showed.

### Changed
- A request is checked in the order real DynamoDB uses: expressions, values and parameters before the table is
  looked up. 0.1.0 reported a missing table first.
- An operand compared with itself (`a = a`, `a BETWEEN a AND :v`, `begins_with(s, s)`) is refused.
- `ExclusiveStartKey` outside the sort-key condition of a `Query` is refused.

### Measured
- New held-out file (25 scenarios scored, engine frozen first): 21 agree with real DynamoDB, 98.1% of calls with the
  same outcome; moto 5.2 0 of 25 (81.9%), LocalStack 3.8.1 0 of 25 (98.6%). Its misses are in
  [docs/limits.md](docs/limits.md). Corrected after the tag: the file was recorded twice within ten minutes, which
  made real DynamoDB refuse the reused `ClientRequestToken` values of one scenario; that scenario was recorded again
  alone and the frozen engine scored once on it (the tag said 20 of 25 and 96.7%).
- The 0.1.0 held-out file: 26 of 39 at 0.1.0, 38 of 39 now (it was used for fixes, so it is no longer held out).

## [0.1.0] - 2026-12-05

First version.

### Added
- `Simulator`: Amazon DynamoDB in memory behind boto3's own clients and resource layer, through botocore's
  `before-call` event.
- 16 operations: tables, items, query and scan, batches, transactions, time-to-live settings
  ([reference](docs/reference.md)), with the expression language.
- Recordings of real Amazon DynamoDB as the test suite; scenario files written by Google Gemini, each scored once
  before the engine was changed for it ([comparison](docs/comparison.md)).
- [docs/real-dynamodb-findings.md](docs/real-dynamodb-findings.md).

[0.2.0]: https://github.com/phungmanhcuong/aws-dynamodb-simulator/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/phungmanhcuong/aws-dynamodb-simulator/releases/tag/v0.1.0
[0.3.0]: https://github.com/phungmanhcuong/aws-dynamodb-simulator/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/phungmanhcuong/aws-dynamodb-simulator/compare/v0.2.0...v0.2.1
