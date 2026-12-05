# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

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

[0.1.0]: https://github.com/phungmanhcuong/aws-dynamodb-simulator/commits/main
