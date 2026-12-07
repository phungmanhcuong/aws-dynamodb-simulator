# How it works

## The hook

botocore emits a `before-call` event after it has validated the parameters and built the request. A handler that
returns a response is used instead of sending the request. The simulator registers such a handler on every DynamoDB
client the first time the client makes a call.

```mermaid
sequenceDiagram
    autonumber
    participant Code as your code
    participant Boto as botocore client
    participant Sim as simulator
    Code->>Boto: table.update_item(Key=..., UpdateExpression=...)
    Boto->>Boto: resource layer turns Python values into attribute values
    Boto->>Boto: validate parameters against the DynamoDB model
    Boto->>Sim: before-call
    Sim->>Sim: parse expressions, apply to the item, check the result
    Sim-->>Boto: (HTTP status, parsed response)
    Boto->>Boto: resource layer turns attribute values into Python values
    Boto-->>Code: response, or ClientError / ConditionalCheckFailedException
```

## The engine

| Module | Role |
|---|---|
| `values.py` | attribute values: validation, the stored form of numbers, comparison, sizes |
| `expr.py` | tokenizer and parser for the four kinds of expression, and their evaluation |
| `engine.py` | tables (per region), items and indexes, the `Clock`; one method per operation, `op_<OperationName>` |
| `extras.py` | `UpdateTable`, transactions, streams, time-to-live expiry, capacity details |
| `partiql.py` | the PartiQL statements of `ExecuteStatement`, `BatchExecuteStatement`, `ExecuteTransaction` |
| `tables.py` | tags, deletion protection, table class, point-in-time recovery settings |
| `hook.py` | the botocore hook and the `Simulator` class (`items`, `reset`, `fail_next`, `unprocessed_next`) |
| `pytest_plugin.py` | the `dynamodb_simulator` and `dynamodb_client` fixtures (`pytest11` entry point) |

An index is not stored: a query on an index selects the table's items that carry the index's key attributes with the
right types and orders them by the index's sort key, then projects the attributes the index holds.

## From real DynamoDB to tests

1. A **scenario** is data: a list of operations with their parameters (`tests/fixtures/scenarios`). Later steps can
   use values from earlier responses (`"${7.LastEvaluatedKey}"`).
2. The scenario is run once against **real Amazon DynamoDB** and the responses are recorded
   (`tests/fixtures/real`), with table names replaced by placeholders, dates by `<date>`, table ids by numbered
   symbols and the account id removed.
3. `tests/test_real.py` runs every scenario in a fresh simulator, masks the result the same way and compares it with
   the recording, call by call.

Scenario files named `gemini_*` and `holdout_*` were written by Google Gemini, asked for cases an emulator is likely
to get wrong. Each was scored once before the engine was changed for it; the held-out files were scored once and the
engine was not changed afterwards.
