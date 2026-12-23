"""The DynamoDB engine: tables, items and indexes in memory.

Response shapes, error codes and messages follow recordings of real Amazon DynamoDB (tests/fixtures/real).
`Engine.call(operation, params, request)` returns the parsed response or raises DynamoError.
"""
from __future__ import annotations

import copy
import datetime
import json
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from . import checks, expr
from .extras import Extras
from .tables import TableSettings
from .values import ValidationError, clean, compare, item_bytes, out, type_of

ACCOUNT = "123456789012"
PREFIX = "1 validation error detected: "
WRITES = {"PutItem", "UpdateItem", "DeleteItem"}
PAGE_BYTES = 1024 * 1024


class DynamoError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **extra):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status, self.extra = code, message, status, extra


class NotSimulated(NotImplementedError):
    """The operation or option is outside what this simulator covers (see docs/limits.md)."""


def invalid(message: str) -> DynamoError:
    return DynamoError("ValidationException", message)


def not_found(table: Optional[str] = None) -> DynamoError:
    return DynamoError("ResourceNotFoundException", "Requested resource not found"
                       + (f": Table: {table} not found" if table else ""))


def order_key(v: dict):
    """A sortable form of a key attribute value."""
    t = type_of(v)
    return Decimal(v["N"]) if t == "N" else v["S"].encode() if t == "S" else bytes(v["B"])


@dataclass
class Index:
    name: str
    schema: list                  # [(attribute, "HASH" | "RANGE")]
    projection: dict
    is_global: bool


@dataclass
class Table:
    name: str
    region: str
    attrs: dict                   # attribute name -> type, from AttributeDefinitions
    schema: list
    created: datetime.datetime
    table_id: str
    indexes: dict = field(default_factory=dict)
    items: dict = field(default_factory=dict)       # key tuple -> item
    ttl: Optional[str] = None
    ttl_changed: Optional[datetime.datetime] = None
    billing: str = "PAY_PER_REQUEST"
    rcu: int = 0
    wcu: int = 0
    last_increase: Optional[datetime.datetime] = None
    last_decrease: Optional[datetime.datetime] = None
    ppr_since: Optional[datetime.datetime] = None
    stream: Optional[dict] = None

    @property
    def hash_name(self) -> str:
        return self.schema[0][0]

    @property
    def range_name(self) -> Optional[str]:
        return self.schema[1][0] if len(self.schema) > 1 else None

    def key_names(self) -> list:
        return [n for n, _ in self.schema]

    def key_of(self, item: dict) -> tuple:
        return tuple((type_of(item[n]), order_key(item[n])) for n in self.key_names())


class _NeedTable(Exception):
    """A request went as far as it can without its table: everything left to check depends on the table."""


class Phantom(Table):
    """Stands in for a table that does not exist, so that a request is checked the way the service checks it first:
    expressions, values and parameters. What depends on the table is skipped."""
    phantom = True

    def key_names(self) -> list:
        return []

    def key_of(self, item: dict) -> tuple:
        return ("phantom", repr(sorted(item.items(), key=str)))


PROBED = ("PutItem", "GetItem", "DeleteItem", "UpdateItem", "Query", "Scan", "BatchWriteItem", "BatchGetItem",
          "TransactWriteItems", "TransactGetItems")


class Clock:
    """The simulator's time: the current UTC time plus whatever you add. Called, it returns an aware datetime;
    `advance(seconds)` moves it (time-to-live expiry, the one-hour TTL change window, stream record ages)."""

    def __init__(self):
        self.offset = 0.0

    def __call__(self) -> datetime.datetime:
        return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=self.offset)

    def advance(self, seconds: float):
        self.offset += float(seconds)


class Engine(Extras, TableSettings):
    account = ACCOUNT

    def __init__(self, clock=None):
        self.regions: dict = {}       # region -> {name: Table}: the same name in two regions is two tables
        self.tables: dict = self.regions.setdefault("us-east-1", {})      # the tables of the current call's region
        self.streams: dict = {}       # stream ARN -> stream, also of streams that were disabled
        self.tokens: dict = {}        # ClientRequestToken -> the request it was used with
        self.page_end_key = "auto"    # LastEvaluatedKey when a page ends exactly at the last item: auto, always, never
        self.clock = clock or Clock()

    def call(self, operation: str, params: dict, request: dict) -> dict:
        method = getattr(self, "op_" + operation, None)
        if method is None:
            raise NotSimulated(f"dynamodb.{operation} is not simulated")
        self.region = request.get("region") or "us-east-1"
        self.tables = self.regions.setdefault(self.region, {})
        for t in list(self.tables.values()):
            self._settle_class(t)
        given = params.get("TableName") if isinstance(params, dict) else None
        if isinstance(given, str) and given.startswith("arn:aws:dynamodb:") and ":table/" in given:
            if given.split(":")[3] != self.region:
                if operation in ("DescribeTable",):
                    raise invalid(f"1 validation error detected: Invalid AWS region in '{given}'")
                raise invalid(f"1 validation error detected: Value '{given}' at 'tableName' failed to satisfy "
                              "constraint: Invalid AWS region")
            name = given.split(":table/", 1)[1].split("/")[0]
            result = self.call(operation, {**params, "TableName": name}, request)
            capacity = result.get("ConsumedCapacity") if isinstance(result, dict) else None
            if isinstance(capacity, dict) and capacity.get("TableName") == name:
                capacity["TableName"] = given                # the answer names the table the way the request did
            return result
        if operation in ("BatchGetItem", "BatchWriteItem") and any(":table/" in k for k in params.get("RequestItems") or {}):
            names = {k: k.split(":table/", 1)[1].split("/")[0] if ":table/" in k else k for k in params["RequestItems"]}
            for k in params["RequestItems"]:
                if ":table/" in k and k.count(":") >= 5 and k.split(":")[3] != self.region:
                    shown = json.dumps({k: params["RequestItems"][k]}, separators=(",", ":"), default=str)
                    raise invalid(f"1 validation error detected: Value '{shown}' at 'requestItems' failed to satisfy "
                                  "constraint: Map keys must satisfy constraint: [Valid resource name or resource arn must "
                                  "be given. Valid resource arn format is 'arn:<awsPartition>:<vendor>:<region>:"
                                  "<subscriber>:resourceType/resourceName', where Resource name must have length less than "
                                  "or equal to 255, Resource name must have length greater than or equal to 3, Resource "
                                  "name must satisfy regular expression pattern: [a-zA-Z0-9_.-]+]")
            plain: dict = {}
            for k, v in params["RequestItems"].items():      # the same table twice: the first entry counts (recorded)
                plain.setdefault(names[k], (k, v))
            result = self.call(operation, {**params, "RequestItems": {n: kv[1] for n, kv in plain.items()}}, request)
            back = {n: kv[0] for n, kv in plain.items()}
            for field_ in ("Responses", "UnprocessedKeys", "UnprocessedItems"):
                if isinstance(result.get(field_), dict):
                    result[field_] = {back.get(k, k): v for k, v in result[field_].items()}
            for c in result.get("ConsumedCapacity") or []:
                c["TableName"] = back.get(c.get("TableName"), c.get("TableName"))
            return result
        if operation in ("TransactGetItems", "TransactWriteItems") and any(
                ":table/" in str(a.get("TableName", "")) for item in params.get("TransactItems") or [] for a in item.values()
                if isinstance(a, dict)):
            for n, item in enumerate(params["TransactItems"], 1):
                for verb, a in item.items():
                    arn = str(a.get("TableName", "")) if isinstance(a, dict) else ""
                    if ":table/" in arn and arn.count(":") >= 5 and arn.split(":")[3] != self.region:
                        raise invalid(f"1 validation error detected: Value '{arn}' at 'transactItems.{n}.member."
                                      f"{verb[0].lower() + verb[1:]}.tableName' failed to satisfy constraint: Invalid AWS "
                                      "region")
            items = [{verb: ({**a, "TableName": a["TableName"].split(":table/", 1)[1].split("/")[0]}
                             if isinstance(a, dict) and ":table/" in str(a.get("TableName", "")) else a)
                      for verb, a in item.items()} for item in params["TransactItems"]]
            return self.call(operation, {**params, "TransactItems": items}, request)
        refused = checks.not_simulated(operation, params)
        if refused:
            raise NotSimulated(f"{operation} with {', '.join(refused)}")
        self._check_shape(operation, params)
        missing = self._missing_tables(operation, params)
        if missing:
            self._probe(method, params, missing)
        try:
            result = method(params)
        except ValidationError as e:
            raise invalid(str(e)) from None
        if operation in ("PutItem", "UpdateItem", "DeleteItem") and isinstance(result, dict):
            self._write_extras(params, result)
        return result

    @staticmethod
    def _check_shape(operation: str, p: dict):
        """Values outside an option's list, and entries that name two actions or none, are refused before anything else."""
        problems = checks.bad_enums(p)
        if problems:
            raise invalid(f"{len(problems)} validation error{'s' if len(problems) > 1 else ''} detected: " + "; ".join(problems))
        if operation == "BatchWriteItem":
            for requests in (p.get("RequestItems") or {}).values():
                for r in requests:
                    if len([k for k in ("PutRequest", "DeleteRequest") if k in r]) != 1:
                        raise invalid("Supplied AttributeValue has more than one datatypes set, must contain exactly one "
                                      "of the supported datatypes")
        if operation == "TransactWriteItems":
            for entry in p.get("TransactItems") or []:
                if len([k for k in ("ConditionCheck", "Put", "Update", "Delete") if k in entry]) != 1:
                    raise invalid("TransactItems can only contain one of Check, Put, Update or Delete")

    def _write_extras(self, p: dict, result: dict):
        """ItemCollectionMetrics of a table with a local index, and ConsumedCapacity per index when asked for INDEXES."""
        t = self.tables.get(p.get("TableName"))
        if t is None:
            return
        item = p.get("Item") or p.get("Key") or {}
        hash_name = t.key_names()[0]
        locals_ = [ix for ix in t.indexes.values() if not ix.is_global]
        if p.get("ReturnItemCollectionMetrics") == "SIZE" and locals_ and hash_name in item:
            result["ItemCollectionMetrics"] = {"ItemCollectionKey": {hash_name: item[hash_name]},
                                               "SizeEstimateRangeGB": [0.0, 1.0]}
        capacity = result.get("ConsumedCapacity")
        if p.get("ReturnConsumedCapacity") == "INDEXES" and isinstance(capacity, dict) and "Item" in p:
            table_units = capacity["CapacityUnits"]
            touched = {"GlobalSecondaryIndexes": {}, "LocalSecondaryIndexes": {}}
            for ix in t.indexes.values():           # an index is written when the item has its key attributes
                if all(name in item for name, _ in ix.schema):
                    touched["GlobalSecondaryIndexes" if ix.is_global else "LocalSecondaryIndexes"][ix.name] = \
                        {"CapacityUnits": table_units}
            capacity["Table"] = {"CapacityUnits": table_units}
            for kind, rows in touched.items():
                if rows:
                    capacity[kind] = rows
                    capacity["CapacityUnits"] = capacity["CapacityUnits"] + sum(r["CapacityUnits"] for r in rows.values())

    def _missing_tables(self, operation: str, p: dict) -> list:
        if operation not in PROBED:
            return []
        named = [p["TableName"]] if "TableName" in p else list(p.get("RequestItems") or {})
        named += [a["TableName"] for entry in p.get("TransactItems") or [] for a in entry.values()
                  if isinstance(a, dict) and "TableName" in a]
        return [n for n in dict.fromkeys(named) if n not in self.tables]

    def _probe(self, method, params: dict, missing: list):
        """A request that names a missing table: what the service refuses before it looks for the table is reported,
        everything else is ResourceNotFoundException."""
        named = [params["TableName"]] if "TableName" in params else list(params.get("RequestItems") or {})
        named += [a["TableName"] for entry in params.get("TransactItems") or [] for a in entry.values()
                  if isinstance(a, dict) and "TableName" in a]
        kept = {n: self.tables[n] for n in named if n in self.tables}      # a missing table wins over their schemas
        for name in list(missing) + list(kept):
            self.tables[name] = Phantom(name, self.region, {}, [("\x00hash", "HASH")], self.clock(), "")
        try:
            method(params)
        except DynamoError as e:
            if e.code == "ValidationException":
                raise
        except ValidationError as e:
            raise invalid(str(e)) from None
        except NotSimulated:
            raise
        except Exception:  # noqa: BLE001  (a check that needs the table)
            pass
        finally:
            for name in missing:
                self.tables.pop(name, None)
            self.tables.update(kept)
        raise not_found()

    @staticmethod
    def _invalid(message: str) -> DynamoError:
        return invalid(message)

    @staticmethod
    def _real(t: Table):
        if getattr(t, "phantom", False):
            raise _NeedTable()

    # ------------------------------------------------------------------------------------------- tables
    def _table(self, name: str, describe: bool = False) -> Table:
        t = self.tables.get(name)
        if t is None:
            raise not_found(name if describe else None)
        return t

    def _describe(self, t: Table, state: str) -> dict:
        arn = f"arn:aws:dynamodb:{t.region}:{ACCOUNT}:table/{t.name}"
        zero = {"NumberOfDecreasesToday": 0, "ReadCapacityUnits": 0, "WriteCapacityUnits": 0}
        warm = {"ReadUnitsPerSecond": 12000, "WriteUnitsPerSecond": 4000, "Status": "ACTIVE"}
        billing = {"BillingMode": "PAY_PER_REQUEST"}
        if state != "CREATING":
            billing["LastUpdateToPayPerRequestDateTime"] = t.ppr_since or t.created
        throughput = dict(zero)
        if t.last_increase is not None:
            throughput = {"LastIncreaseDateTime": t.last_increase, **throughput}
        if t.billing == "PROVISIONED":
            throughput.update(ReadCapacityUnits=t.rcu, WriteCapacityUnits=t.wcu,
                              NumberOfDecreasesToday=getattr(t, "decreases", 0))
            if t.last_decrease is not None:
                throughput["LastDecreaseDateTime"] = t.last_decrease
            high = getattr(t, "warm", (t.rcu, t.wcu))
            warm_table = {"ReadUnitsPerSecond": max(high[0], t.rcu), "WriteUnitsPerSecond": max(high[1], t.wcu),
                          "Status": "ACTIVE"}
        else:
            warm_table = dict(warm)
        if state == "DELETING":
            d = {"TableName": t.name, "TableStatus": "DELETING",
                 "ProvisionedThroughput": {"NumberOfDecreasesToday": 0, "ReadCapacityUnits": t.rcu,
                                           "WriteCapacityUnits": t.wcu} if t.billing == "PROVISIONED" else zero,
                 "TableSizeBytes": 0, "ItemCount": 0, "TableArn": arn, "TableId": t.table_id}
            if t.billing != "PROVISIONED":
                d["BillingModeSummary"] = billing
            return self._settings_in(t, d)
        d = {"AttributeDefinitions": [{"AttributeName": n, "AttributeType": t.attrs[n]} for n in sorted(t.attrs)],
             "TableName": t.name, "KeySchema": [{"AttributeName": n, "KeyType": k} for n, k in t.schema],
             "TableStatus": state, "CreationDateTime": t.created, "ProvisionedThroughput": throughput, "TableSizeBytes": 0,
             "ItemCount": 0, "TableArn": arn, "TableId": t.table_id}
        if t.billing != "PROVISIONED":
            d["BillingModeSummary"] = billing
        if t.stream is not None:
            d["LatestStreamArn"], d["LatestStreamLabel"] = t.stream["arn"], t.stream["label"]
            if t.stream["enabled"]:
                d["StreamSpecification"] = {"StreamEnabled": True, "StreamViewType": t.stream["view"]}
        for is_global, key in ((False, "LocalSecondaryIndexes"), (True, "GlobalSecondaryIndexes")):
            rows = []
            for ix in t.indexes.values():
                if ix.is_global != is_global:
                    continue
                row = {"IndexName": ix.name, "KeySchema": [{"AttributeName": n, "KeyType": k} for n, k in ix.schema],
                       "Projection": copy.deepcopy(ix.projection)}
                units = getattr(ix, "throughput", None) if t.billing == "PROVISIONED" else None
                if is_global:
                    row.update(IndexStatus=state, ProvisionedThroughput=dict(zero) if units is None else {
                        "NumberOfDecreasesToday": 0, "ReadCapacityUnits": units[0], "WriteCapacityUnits": units[1]})
                    if getattr(ix, "decreased", None) is not None:      # its throughput was given up for on-demand
                        row["ProvisionedThroughput"] = {"LastDecreaseDateTime": ix.decreased, "NumberOfDecreasesToday": 1,
                                                        "ReadCapacityUnits": 0, "WriteCapacityUnits": 0}
                row.update(IndexSizeBytes=0, ItemCount=0, IndexArn=f"{arn}/index/{ix.name}")
                if is_global and state == "ACTIVE":
                    row["WarmThroughput"] = dict(warm) if units is None else {
                        "ReadUnitsPerSecond": units[0], "WriteUnitsPerSecond": units[1], "Status": "ACTIVE"}
                rows.append(row)
            if rows:
                d[key] = rows
        self._settings_in(t, d)
        if state == "ACTIVE":
            d["WarmThroughput"] = warm_table
        return d

    def op_CreateTable(self, p):
        name = p["TableName"]
        for needed in ("KeySchema", "AttributeDefinitions"):
            if not p.get(needed):
                raise invalid(f"{PREFIX}Value null at '{needed[0].lower() + needed[1:]}' failed to satisfy constraint: Member "
                              "must not be null")
        mode, throughput = p.get("BillingMode", "PROVISIONED"), p.get("ProvisionedThroughput")
        if mode == "PROVISIONED" and throughput is None:
            raise invalid("One or more parameter values were invalid: ReadCapacityUnits and WriteCapacityUnits must both "
                          "be specified when BillingMode is PROVISIONED")
        if mode == "PAY_PER_REQUEST" and throughput is not None:
            raise invalid("One or more parameter values were invalid: Neither ReadCapacityUnits nor WriteCapacityUnits can "
                          "be specified when BillingMode is PAY_PER_REQUEST")
        for ix in p.get("GlobalSecondaryIndexes") or []:
            kinds = [k["KeyType"] for k in ix.get("KeySchema") or []]
            names_ = [k["AttributeName"] for k in ix.get("KeySchema") or []]
            if len(set(names_)) != len(names_):
                raise invalid("The KeySchema contains multiple key attributes with the same name")
            if "RANGE" in kinds and "HASH" in kinds[kinds.index("RANGE"):]:
                raise invalid("One or more parameter values were invalid: All HASH key attributes must precede RANGE key "
                              "attributes in the KeySchema")
            for kind in ("HASH", "RANGE"):                       # multi-attribute keys: four of each (recorded)
                if kinds.count(kind) > 4:
                    raise invalid("One or more parameter values were invalid: The KeySchema exceeds the maximum allowed "
                                  f"number of {kind} key attributes")
            if mode == "PROVISIONED" and ix.get("ProvisionedThroughput") is None:
                raise invalid("One or more parameter values were invalid: ProvisionedThroughput is not specified for "
                              f"index: {ix['IndexName']}")
            if mode == "PAY_PER_REQUEST" and ix.get("ProvisionedThroughput") is not None:
                raise invalid("One or more parameter values were invalid: ProvisionedThroughput should not be specified "
                              f"for index: {ix['IndexName']} when BillingMode is PAY_PER_REQUEST")
        stream = p.get("StreamSpecification") or {}
        if stream.get("StreamEnabled") and not stream.get("StreamViewType"):
            raise invalid("One or more parameter values were invalid: StreamViewType is required when StreamEnabled is true")
        schema = [(k["AttributeName"], k["KeyType"]) for k in p["KeySchema"]]
        problems = [f"Value '{n}' at 'keySchema.{i}.member.attributeName' failed to satisfy constraint: Member must have "
                    "length less than or equal to 255" for i, (n, _) in enumerate(schema, 1) if len(n.encode()) > 255]
        for i, a in enumerate(p["AttributeDefinitions"], 1):
            if len(a["AttributeName"].encode()) > 255:
                problems.append(f"Value '{a['AttributeName']}' at 'attributeDefinitions.{i}.member.attributeName' failed to "
                                "satisfy constraint: Member must have length less than or equal to 255")
            if a["AttributeType"] not in ("S", "N", "B"):
                problems.append(f"Value '{a['AttributeType']}' at 'attributeDefinitions.{i}.member.attributeType' failed to "
                                "satisfy constraint: Member must satisfy enum value set: [B, N, S]")
        if problems:
            raise invalid(f"{len(problems)} validation error{'s' if len(problems) > 1 else ''} detected: " + "; ".join(problems))
        if len(p.get("GlobalSecondaryIndexes") or []) > 20:
            raise invalid("One or more parameter values were invalid: GlobalSecondaryIndex count exceeds the per-table "
                          "limit of 20")
        if len(schema) > 2:
            shown = ", ".join(f"KeySchemaElement(attributeName={n}, keyType={k})" for n, k in schema)
            raise invalid(f"{PREFIX}Value '[{shown}]' at 'keySchema' failed to satisfy constraint: Member must have "
                          "length less than or equal to 2")
        if schema[0][1] != "HASH":
            raise invalid("Invalid KeySchema: The first KeySchemaElement is not a HASH key type")
        if len(schema) > 1 and schema[1][1] != "RANGE":
            raise invalid("Invalid KeySchema: The second KeySchemaElement is not a RANGE key type")
        attrs = {}
        for a in p["AttributeDefinitions"]:
            if a["AttributeName"] in attrs:
                raise invalid(f"Attribute Name is duplicated: {a['AttributeName']}")
            attrs[a["AttributeName"]] = a["AttributeType"]
        if any(n not in attrs for n, _ in schema):
            raise invalid("Invalid KeySchema: Some index key attribute have no definition")
        bad = "One or more parameter values were invalid: "
        seen_names = set()
        for is_global, key in ((False, "LocalSecondaryIndexes"), (True, "GlobalSecondaryIndexes")):
            for ix in p.get(key) or []:
                iname = ix["IndexName"]
                ischema = [(k["AttributeName"], k["KeyType"]) for k in ix["KeySchema"]]
                if not is_global:
                    if len(schema) < 2:
                        raise invalid(bad + "Table KeySchema does not have a range key, which is required when "
                                            "specifying a LocalSecondaryIndex")
                    if len(ischema) < 2:
                        raise invalid(bad + f"Index KeySchema does not have a range key for index: {iname}")
                    if ischema[0][0] != schema[0][0]:
                        raise invalid(bad + "Index KeySchema does not have the same leading hash key as table KeySchema "
                                            f"for index: {iname}. index hash key: {ischema[0][0]}, table hash key: "
                                            f"{schema[0][0]}")
                kind = (ix.get("Projection") or {}).get("ProjectionType", "ALL")
                extra = (ix.get("Projection") or {}).get("NonKeyAttributes")
                if kind == "INCLUDE" and not extra:
                    raise invalid(bad + "ProjectionType is INCLUDE, but NonKeyAttributes is not specified")
                if kind != "INCLUDE" and extra is not None:
                    raise invalid(bad + f"ProjectionType is {kind}, but NonKeyAttributes is specified")
                if iname in seen_names:
                    raise invalid(bad + f"Duplicate index name: {iname}")
                seen_names.add(iname)
        if name in self.tables:
            raise DynamoError("ResourceInUseException", f"Table already exists: {name}")
        t = Table(name, self.region, attrs, schema, self.clock(), str(uuid.uuid4()))
        used = {n for n, _ in schema}
        for is_global, key in ((True, "GlobalSecondaryIndexes"), (False, "LocalSecondaryIndexes")):
            for ix in p.get(key) or []:
                ischema = [(k["AttributeName"], k["KeyType"]) for k in ix["KeySchema"]]
                used |= {n for n, _ in ischema}
                t.indexes[ix["IndexName"]] = Index(ix["IndexName"], ischema, copy.deepcopy(ix["Projection"]), is_global)
                if ix.get("ProvisionedThroughput"):
                    t.indexes[ix["IndexName"]].throughput = (ix["ProvisionedThroughput"]["ReadCapacityUnits"],
                                                             ix["ProvisionedThroughput"]["WriteCapacityUnits"])
        missing = sorted(used - set(attrs))
        if missing:
            raise invalid("One or more parameter values were invalid: Some index key attributes are not defined in "
                          f"AttributeDefinitions. Keys: [{', '.join(missing)}], AttributeDefinitions: "
                          f"[{', '.join(sorted(attrs))}]")
        if set(attrs) - used:
            raise invalid("One or more parameter values were invalid: Number of attributes in KeySchema does not exactly "
                          "match number of attributes defined in AttributeDefinitions")
        if mode == "PROVISIONED":
            t.billing, t.rcu, t.wcu = "PROVISIONED", throughput["ReadCapacityUnits"], throughput["WriteCapacityUnits"]
        if p.get("Tags"):
            self._check_tags(p["Tags"])
            if len(p["Tags"]) > 50:
                raise invalid("Number of Tags exceed the current limit for the provided ResourceArn")
            t.__dict__["_tags"] = [dict(x) for x in p["Tags"]]
        if p.get("TableClass") is not None:
            self._settings_update(t, {"TableClass": p["TableClass"]})
            t.__dict__["_class"] = (t.__dict__.pop("_class_pending"), None)
            t.__dict__["_class_switches"] = []              # a class given at creation is no switch
        t.__dict__["_protect"] = bool(p.get("DeletionProtectionEnabled"))
        self.tables[name] = t
        if stream.get("StreamEnabled"):
            self._stream_open(t, stream["StreamViewType"])
        return {"TableDescription": self._describe(t, "CREATING")}

    def op_DescribeTable(self, p):
        return {"Table": self._describe(self._table(p["TableName"], describe=True), "ACTIVE")}

    def op_DeleteTable(self, p):
        t = self._table(p["TableName"], describe=True)
        if t.__dict__.get("_protect"):
            raise invalid("Resource cannot be deleted as it is currently protected against deletion. Disable deletion "
                          "protection first.")
        del self.tables[t.name]
        return {"TableDescription": self._describe(t, "DELETING")}

    def op_ListTables(self, p):
        names = sorted(self.tables)
        start = p.get("ExclusiveStartTableName")
        if start:
            names = [n for n in names if n > start]
        limit = p.get("Limit", 100)
        if limit > 100:
            raise invalid(f"{PREFIX}Value '{limit}' at 'limit' failed to satisfy constraint: Member must have value less "
                          "than or equal to 100")
        result = {"TableNames": names[:limit]}
        if len(names) > limit:
            result["LastEvaluatedTableName"] = names[limit - 1]
        return result

    def op_DescribeTimeToLive(self, p):
        t = self._table(p["TableName"], describe=True)
        d = {"TimeToLiveStatus": "ENABLED", "AttributeName": t.ttl} if t.ttl else {"TimeToLiveStatus": "DISABLED"}
        return {"TimeToLiveDescription": d}

    def op_UpdateTimeToLive(self, p):
        name = p["TimeToLiveSpecification"].get("AttributeName", "")
        if len(name) > 255:
            raise invalid(f"{PREFIX}Value '{name}' at 'timeToLiveSpecification.attributeName' failed to satisfy constraint: "
                          "Member must have length less than or equal to 255")
        t = self._table(p["TableName"], describe=True)
        spec = p["TimeToLiveSpecification"]
        if spec["Enabled"] and t.ttl and t.ttl != spec["AttributeName"]:
            raise invalid(f"TimeToLive is active on a different AttributeName: current AttributeName is {t.ttl}")
        if spec["Enabled"] and t.ttl:
            raise invalid("TimeToLive is already enabled")
        if not spec["Enabled"] and not t.ttl:
            raise invalid("TimeToLive is already disabled")
        if t.ttl_changed and (self.clock() - t.ttl_changed).total_seconds() < 3600:
            # real DynamoDB allows one change, then refuses for up to an hour (here: one hour of the clock)
            raise invalid("Time to live has been modified multiple times within a fixed interval")
        t.ttl = spec["AttributeName"] if spec["Enabled"] else None
        t.ttl_changed = self.clock()
        return {"TimeToLiveSpecification": {"Enabled": spec["Enabled"], "AttributeName": spec["AttributeName"]}}

    # ------------------------------------------------------------------------------------------- expressions
    class _Ctx:
        """The expression attribute names and values of one request, with what was used."""

        def __init__(self, p: dict, op: str, fields: tuple):
            self.op = op
            self.names, self.values = p.get("ExpressionAttributeNames"), p.get("ExpressionAttributeValues")
            self.used_names, self.used_values = set(), set()
            present = [f for f in fields if p.get(f)]
            pre = PREFIX if op in WRITES else ""
            for f in fields:
                if p.get(f) == "":
                    raise invalid(pre + f"Invalid {f}: The expression can not be empty;")
            for f in ("ExpressionAttributeNames", "ExpressionAttributeValues"):
                if p.get(f) == {}:
                    raise invalid(PREFIX + f + " must not be empty")
            for kind, given in (("Names", self.names), ("Values", self.values)):
                for k in given or {}:
                    if len(k) > 255:
                        raise invalid(f"{pre}ExpressionAttribute{kind} contains invalid key: The expression attribute map "
                                      f"contains a key that is too long; size of key: {len(k)}")
            for k, v in (self.names or {}).items():
                if not re.fullmatch(r"#[A-Za-z0-9_]+", k):
                    raise invalid(f'{pre}ExpressionAttributeNames contains invalid key: Syntax error; key: "{k}"')
                if v == "":
                    raise invalid(f"{pre}ExpressionAttributeNames contains invalid value: Empty attribute name for key {k}")
            for k in self.values or {}:
                if not re.fullmatch(r":[A-Za-z0-9_]+", k):
                    raise invalid(f'{pre}ExpressionAttributeValues contains invalid key: Syntax error; key: "{k}"')
            check = p.get("ReturnValuesOnConditionCheckFailure")
            if check not in (None, "ALL_OLD", "NONE"):
                raise invalid(f"{PREFIX}Value '{check}' at 'returnValuesOnConditionCheckFailure' failed to satisfy "
                              "constraint: Member must satisfy enum value set: [ALL_OLD, NONE]")
            if not present:
                if self.names is not None:
                    raise invalid(pre + "ExpressionAttributeNames can only be specified when using expressions")
                if self.values is not None:
                    raise invalid(pre + "ExpressionAttributeValues can only be specified when using expressions")
            self.cleaned = {k: clean(v) for k, v in (self.values or {}).items()}

        def parser(self, text: str, kind: str) -> expr.Parser:
            return expr.Parser(text, kind, self.names or {}, self.cleaned, self.used_names, self.used_values)

        def parse(self, text: str, kind: str, method: str):
            try:
                return getattr(self.parser(text, kind), method)()
            except expr.Syntax as e:
                raise invalid((PREFIX if self.op in WRITES else "") + str(e)) from None

        def finish(self):
            pre = PREFIX if self.op in WRITES else ""
            unused = sorted(set(self.cleaned) - self.used_values)
            if unused:
                raise invalid(pre + "Value provided in ExpressionAttributeValues unused in expressions: keys: {"
                              + ", ".join(unused) + "}")
            unused = sorted(set(self.names or {}) - self.used_names)
            if unused:
                raise invalid(pre + "Value provided in ExpressionAttributeNames unused in expressions: keys: {"
                              + ", ".join(unused) + "}")

    # ------------------------------------------------------------------------------------------- items
    @staticmethod
    def _key_sizes(t: Table, cleaned: dict):
        for n, (limit, text) in zip(t.key_names(), ((2048, "Size of hashkey has exceeded the maximum size limit of2048 bytes"),
                                                    (1024, "Aggregated size of all range keys has exceeded the size limit "
                                                           "of 1024 bytes"))):
            v = cleaned.get(n)
            kind = type_of(v) if v is not None else None
            if kind in ("S", "B") and len(v[kind].encode() if kind == "S" else v[kind]) > limit:
                raise invalid("One or more parameter values were invalid: " + text)

    def _check_key(self, t: Table, key: dict) -> dict:
        if getattr(t, "phantom", False):
            return {n: clean(v) for n, v in key.items()}
        if set(key) != set(t.key_names()):
            raise invalid("The provided key element does not match the schema")
        cleaned = {}
        for n in t.key_names():
            v = clean(key[n])
            if type_of(v) != t.attrs[n]:
                raise invalid("The provided key element does not match the schema")
            if type_of(v) in ("S", "B") and len(v[type_of(v)]) == 0:
                raise invalid("One or more parameter values are not valid. The AttributeValue for a key attribute cannot "
                              f"contain an empty string value. Key: {n}")
            cleaned[n] = v
        self._key_sizes(t, cleaned)
        return cleaned

    def _check_item(self, t: Table, item: dict, updating: bool = False) -> dict:
        try:
            if "" in item:
                raise ValidationError("Empty attribute name")
            cleaned = {k: clean(v) for k, v in item.items()}
        except ValidationError as e:
            raise invalid(PREFIX + str(e)) from None
        if getattr(t, "phantom", False):
            return cleaned
        for n in t.key_names():
            if n not in cleaned:
                raise invalid(f"One or more parameter values were invalid: Missing the key {n} in the item")
            v = cleaned[n]
            if type_of(v) != t.attrs[n]:
                raise invalid(f"One or more parameter values were invalid: Type mismatch for key {n} expected: "
                              f"{t.attrs[n]} actual: {type_of(v)}")
            if type_of(v) in ("S", "B") and len(v[type_of(v)]) == 0:
                raise invalid("One or more parameter values are not valid. The AttributeValue for a key attribute cannot "
                              f"contain an empty string value. Key: {n}")
        for ix in t.indexes.values():
            for n, _ in ix.schema:
                if n in cleaned and type_of(cleaned[n]) != t.attrs[n]:
                    raise invalid(f"One or more parameter values were invalid: Type mismatch for Index Key {n} "
                                  f"Expected: {t.attrs[n]} Actual: {type_of(cleaned[n])} IndexName: {ix.name}")
                if n in cleaned and n not in t.key_names() and t.attrs[n] in ("S", "B") and len(cleaned[n][t.attrs[n]]) == 0:
                    if updating:
                        raise invalid("One or more parameter values are not valid. The update expression attempted to "
                                      "update a secondary index key to a value that is not supported. The AttributeValue "
                                      "for a key attribute cannot contain an empty string value.")
                    raise invalid("One or more parameter values are not valid. A value specified for a secondary index "
                                  "key is not supported. The AttributeValue for a key attribute cannot contain an empty "
                                  f"string value. IndexName: {ix.name}, IndexKey: {n}")
        self._key_sizes(t, cleaned)
        if item_bytes(cleaned) > 400 * 1024:
            raise invalid("Item size has exceeded the maximum allowed size")
        return cleaned

    @staticmethod
    def _show(item: Optional[dict]) -> dict:
        return {k: out(v) for k, v in item.items()} if item is not None else {}

    @staticmethod
    def _project(item: dict, paths: Optional[list]) -> dict:
        """The parts of an item the paths name. Nested paths keep their containers; paths into the same list element
        are merged and list elements come in the order of the list, not of the expression."""
        if paths is None:
            return item
        tree: dict = {}
        for path in paths:
            v = expr.get_path(item, path)
            if v is None:
                continue
            node = tree
            for part in path[:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    break
            else:
                node[path[-1]] = ("leaf", v)

        def build(node):
            if isinstance(node, tuple):
                return node[1]
            if any(isinstance(k, int) for k in node):
                return {"L": [build(node[k]) for k in sorted(node)]}
            return {"M": {k: build(v) for k, v in node.items()}}

        return {k: build(v) for k, v in tree.items()}

    def _condition(self, ctx, p: dict, old: Optional[dict], field_name: str = "ConditionExpression"):
        text = p.get(field_name)
        if p.get("Expected") is not None and not text:
            tree = self._legacy_tree(p["Expected"], p.get("ConditionalOperator"), "Expected", write=True)
            if tree is not None and not expr.evaluate(tree, old or {}):
                extra = {"Item": self._show(old)} if p.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old else {}
                raise DynamoError("ConditionalCheckFailedException", "The conditional request failed", **extra)
            return
        if not text:
            return
        tree = ctx.parse(text, field_name, "condition")
        if not expr.evaluate(tree, old or {}):
            extra = {}
            if p.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old is not None:
                extra["Item"] = self._show(old)
            raise DynamoError("ConditionalCheckFailedException", "The conditional request failed", **extra)

    @staticmethod
    def _capacity(p: dict, table: str, units: float) -> dict:
        if p.get("ReturnConsumedCapacity") in ("TOTAL", "INDEXES"):
            return {"ConsumedCapacity": {"TableName": table, "CapacityUnits": units}}
        return {}

    def op_PutItem(self, p):
        t = self._table(p["TableName"])
        if p.get("ReturnValues") not in (None, "NONE", "ALL_OLD"):
            raise invalid(PREFIX + "ReturnValues can only be ALL_OLD or NONE")
        self._legacy_conflict(p, write=True)
        ctx = self._Ctx(p, "PutItem", ("ConditionExpression",))
        item = self._check_item(t, p["Item"])
        key = t.key_of(item)
        old = t.items.get(key)
        tree_error = None
        try:
            self._condition(ctx, p, old)
        except DynamoError as e:
            tree_error = e
        if tree_error is None or tree_error.code != "ValidationException":
            ctx.finish()
        if tree_error is not None:
            raise tree_error
        self._real(t)
        self._write(t, key, item)
        result = {}
        if p.get("ReturnValues") == "ALL_OLD" and old is not None:
            result["Attributes"] = self._show(old)
        result.update(self._capacity(p, t.name, float(max(1, -(-item_bytes(item) // 1024)))))
        return result

    def op_GetItem(self, p):
        t = self._table(p["TableName"])
        if p.get("AttributesToGet") and p.get("ProjectionExpression"):
            raise invalid("Can not use both expression and non-expression parameters in the same request: Non-expression "
                          "parameters: {AttributesToGet} Expression parameters: {ProjectionExpression}")
        ctx = self._Ctx(p, "GetItem", ("ProjectionExpression",))
        paths = ctx.parse(p["ProjectionExpression"], "ProjectionExpression", "projection") \
            if p.get("ProjectionExpression") else None
        if p.get("AttributesToGet"):
            paths = [[a] for a in p["AttributesToGet"]]
        ctx.finish()
        self._real(t)
        key = self._check_key(t, p["Key"])
        item = t.items.get(t.key_of(key))
        result = {"Item": self._show(self._project(item, paths))} if item is not None else {}
        result.update(self._capacity(p, t.name, 1.0 if p.get("ConsistentRead") else 0.5))
        return result

    def op_DeleteItem(self, p):
        t = self._table(p["TableName"])
        if p.get("ReturnValues") not in (None, "NONE", "ALL_OLD"):
            raise invalid(PREFIX + "ReturnValues can only be ALL_OLD or NONE")
        self._legacy_conflict(p, write=True)
        ctx = self._Ctx(p, "DeleteItem", ("ConditionExpression",))
        key = self._check_key(t, p["Key"])
        k = t.key_of(key)
        old = t.items.get(k)
        if getattr(t, "phantom", False) and p.get("ConditionExpression"):
            ctx.parse(p["ConditionExpression"], "ConditionExpression", "condition")
            ctx.finish()
        self._real(t)
        self._condition(ctx, p, old)
        ctx.finish()
        self._write(t, k, None)
        result = {}
        if p.get("ReturnValues") == "ALL_OLD" and old is not None:
            result["Attributes"] = self._show(old)
        result.update(self._capacity(p, t.name, 1.0))
        return result

    # -- update
    def _apply_update(self, t: Table, item: dict, actions: dict) -> tuple:
        """The item after the update, and the paths that were written."""
        new = copy.deepcopy(item)
        touched = []

        def value_of(node):
            if node[0] == "arith":
                return expr.arithmetic(node[1], value_of(node[2]), value_of(node[3]))
            if node[0] == "func" and node[1] == "if_not_exists":
                cur = expr.get_path(item, node[2][0][1])
                return cur if cur is not None else value_of(node[2][1])
            if node[0] == "func" and node[1] == "list_append":
                a, b = value_of(node[2][0]), value_of(node[2][1])
                if a is None or b is None or type_of(a) != "L" or type_of(b) != "L":
                    raise invalid("An operand in the update expression has an incorrect data type")
                return {"L": a["L"] + b["L"]}
            v = expr.resolve(node, item)
            if v is None:
                raise invalid("The provided expression refers to an attribute that does not exist in the item")
            return v

        def parent(path):
            cur = {"M": new}
            for part in path[:-1]:
                nxt = None
                if isinstance(part, int):
                    if "L" in cur and part < len(cur["L"]):
                        nxt = cur["L"][part]
                elif "M" in cur:
                    nxt = cur["M"].get(part)
                if nxt is None:
                    raise invalid("The document path provided in the update expression is invalid for update")
                cur = nxt
            return cur

        def check_key(path):
            if path[0] in t.key_names():
                raise invalid(f"One or more parameter values were invalid: Cannot update attribute {path[0]}. This "
                              "attribute is part of the key")

        appended: dict = {}        # elements set past the end of a list are appended in the order of their indexes
        for path, node in actions["SET"]:
            check_key(path)
            v = value_of(node)
            cur, last = parent(path), path[-1]
            if isinstance(last, int):
                if "L" not in cur:
                    raise invalid("The document path provided in the update expression is invalid for update")
                if last < len(cur["L"]) - len(appended.get(id(cur), (0, []))[1]):
                    cur["L"][last] = v
                else:
                    start, rows = appended.setdefault(id(cur), (len(cur["L"]), []))
                    rows.append((last, v))
                    rows.sort(key=lambda r: r[0])
                    cur["L"][start:] = [x for _, x in rows]
            else:
                if "M" not in cur:
                    raise invalid("The document path provided in the update expression is invalid for update")
                cur["M"][last] = v
            touched.append(path)
        removals = []
        for path in actions["REMOVE"]:
            check_key(path)
            cur = parent(path)
            if ("L" if isinstance(path[-1], int) else "M") not in cur:
                raise invalid("The document path provided in the update expression is invalid for update")
            removals.append((cur, path[-1]))
            touched.append(path)
        for cur, last in sorted((r for r in removals if isinstance(r[1], int)), key=lambda r: -r[1]):
            if "L" in cur and last < len(cur["L"]):
                del cur["L"][last]
        for cur, last in removals:
            if not isinstance(last, int) and "M" in cur:
                cur["M"].pop(last, None)
        for path, node in actions["ADD"]:
            check_key(path)
            v = value_of(node)
            cur, last = parent(path), path[-1]
            in_list = "L" in cur and isinstance(last, int)          # ADD l[0] :n (recorded)
            if not in_list and ("M" not in cur or isinstance(last, int)):
                raise invalid("The document path provided in the update expression is invalid for update")
            existing = (cur["L"][last] if last < len(cur["L"]) else None) if in_list else \
                cur["M"].get(last) if "M" in cur and not isinstance(last, int) else None
            tv = type_of(v)
            if tv not in ("N", "SS", "NS", "BS") or (existing is not None and type_of(existing) != tv):
                raise invalid("An operand in the update expression has an incorrect data type")
            if existing is None:
                new_value = v
            elif tv == "N":
                new_value = expr.arithmetic("+", existing, v)
            else:
                new_value = {tv: existing[tv] + [x for x in v[tv] if x not in existing[tv]]}
            if in_list:
                if last < len(cur["L"]):
                    cur["L"][last] = new_value
                else:
                    cur["L"].append(new_value)
            else:
                cur["M"][last] = new_value
            touched.append(path)
        for path, node in actions["DELETE"]:
            check_key(path)
            v = value_of(node)
            cur, last = parent(path), path[-1]
            existing = cur["M"].get(last) if "M" in cur and not isinstance(last, int) else None
            tv = type_of(v)
            if tv not in ("SS", "NS", "BS") or (existing is not None and type_of(existing) != tv):
                raise invalid("An operand in the update expression has an incorrect data type")
            if existing is not None:
                left = [x for x in existing[tv] if x not in v[tv]]
                if left:
                    cur["M"][last] = {tv: left}
                else:
                    del cur["M"][last]
            touched.append(path)
        return new, touched

    def op_UpdateItem(self, p):
        t = self._table(p["TableName"])
        if p.get("ReturnValues") not in (None, "ALL_OLD", "UPDATED_OLD", "ALL_NEW", "UPDATED_NEW", "NONE"):
            raise invalid(PREFIX + "Failed to satisfy constraint: Member must satisfy enum value set: [ALL_OLD, UPDATED_OLD, "
                                   "ALL_NEW, UPDATED_NEW, NONE]")
        self._legacy_conflict(p, write=True)
        ctx = self._Ctx(p, "UpdateItem", ("ConditionExpression", "UpdateExpression"))
        actions = ctx.parse(p["UpdateExpression"], "UpdateExpression", "update") if p.get("UpdateExpression") else \
            {"SET": [], "REMOVE": [], "ADD": [], "DELETE": []}
        if p.get("AttributeUpdates") is not None:
            actions = self._legacy_actions(p["AttributeUpdates"])
        tree = ctx.parse(p["ConditionExpression"], "ConditionExpression", "condition") \
            if p.get("ConditionExpression") else None
        if p.get("Expected") is not None:
            tree = self._legacy_tree(p["Expected"], p.get("ConditionalOperator"), "Expected", write=True)
        ctx.finish()
        self._real(t)
        key = self._check_key(t, p["Key"])
        k = t.key_of(key)
        old = t.items.get(k)
        if tree is not None and not expr.evaluate(tree, old or {}):
            extra = {"Item": self._show(old)} if p.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old else {}
            raise DynamoError("ConditionalCheckFailedException", "The conditional request failed", **extra)
        new, touched = self._apply_update(t, old if old is not None else dict(key), actions)
        new = self._check_item(t, new, updating=True)
        if old is None and (actions["REMOVE"] or actions["DELETE"]) and not (actions["SET"] or actions["ADD"]):
            return self._capacity(p, t.name, 1.0)       # removing from an item that is not there creates nothing
        self._write(t, k, new)
        rv = p.get("ReturnValues") or "NONE"
        result = {}
        if rv == "ALL_OLD" and old is not None:
            result["Attributes"] = self._show(old)
        elif rv == "ALL_NEW":
            result["Attributes"] = self._show(new)
        elif rv in ("UPDATED_OLD", "UPDATED_NEW"):
            source = old if rv == "UPDATED_OLD" else new
            shown = self._project(source, touched) if source is not None else {}
            if shown:
                result["Attributes"] = self._show(shown)
        result.update(self._capacity(p, t.name, float(max(1, -(-item_bytes(new) // 1024)))))
        return result

    # ------------------------------------------------------------------------------------------- query and scan
    def _index(self, t: Table, p: dict) -> Optional[Index]:
        name = p.get("IndexName")
        if name is None or getattr(t, "phantom", False):
            return None
        if name not in t.indexes:
            raise invalid(f"The table does not have the specified index: {name}")
        return t.indexes[name]

    def _shape(self, t: Table, ix: Optional[Index], item: dict, select: str, paths) -> dict:
        """An item as an index returns it (its projected attributes), then the request's projection."""
        if ix is not None and select != "ALL_ATTRIBUTES" and (ix.is_global or paths is None):
            kind = ix.projection.get("ProjectionType", "ALL")
            if kind != "ALL":
                keep = set(t.key_names()) | {n for n, _ in ix.schema}
                if kind == "INCLUDE":
                    keep |= set(ix.projection.get("NonKeyAttributes") or [])
                item = {k: v for k, v in item.items() if k in keep}
        return self._show(self._project(item, paths))

    def _candidates(self, t: Table, ix: Optional[Index]) -> list:
        """Items of the table, or those an index holds, with their ordering keys."""
        schema = ix.schema if ix is not None else t.schema
        rows = []
        for item in t.items.values():
            if any(n not in item or type_of(item[n]) != t.attrs[n] for n, _ in schema):
                continue
            rows.append(item)
        return rows

    def _last_key(self, t: Table, ix: Optional[Index], item: dict) -> dict:
        names = t.key_names() + ([n for n, _ in ix.schema] if ix is not None else [])
        return {n: out(item[n]) for n in dict.fromkeys(names)}

    def _page(self, t, ix, rows, p, ctx, select, paths, filter_tree, scan: bool, hash_value=None, range_cond=None) -> dict:
        limit = p.get("Limit")
        start = p.get("ExclusiveStartKey")
        if start is not None:
            names = set(t.key_names()) | ({n for n, _ in ix.schema} if ix is not None else set())
            if set(start) != names:
                raise invalid("The provided starting key is invalid")
            start = {n: clean(v) for n, v in start.items()}
            if any(type_of(start[n]) != t.attrs[n] for n in names):
                raise invalid("The provided starting key is invalid")
            if hash_value is not None and compare(start[(ix.schema if ix is not None else t.schema)[0][0]], hash_value) != 0:
                raise invalid("The provided starting key is outside query boundaries based on provided conditions")
            if range_cond is not None:
                if range_cond[0] == "cmp" and range_cond[1] == "=":
                    raise invalid("The provided exclusive start key is invalid")
                if not expr.evaluate(range_cond, start):
                    raise invalid("The provided starting key does not match the range key predicate")
            ids = [self._last_key(t, ix, r) for r in rows]
            shown = {n: out(v) for n, v in start.items()}
            if shown in ids:
                rows = rows[ids.index(shown) + 1:]
            else:                         # a key that is not there: go on after where it would be
                schema = (ix.schema if ix is not None else t.schema)
                rk = [n for n, _ in schema][1:] + [n for n in t.key_names() if n not in dict(schema)]
                pos = tuple(order_key(start[n]) for n in rk)
                forward = p.get("ScanIndexForward", True)
                rows = [r for r in rows if (tuple(order_key(r[n]) for n in rk) > pos) == forward
                        and tuple(order_key(r[n]) for n in rk) != pos] if not scan else rows
        items, scanned, size, last = [], 0, 0, None
        for r in rows:
            if limit is not None and scanned >= limit:
                break
            if size >= PAGE_BYTES:
                break
            scanned += 1
            size += item_bytes(r)
            last = r
            if filter_tree is None or expr.evaluate(filter_tree, r):
                items.append(r)
        result = {}
        if select != "COUNT":
            result["Items"] = [self._shape(t, ix, r, select, paths) for r in items]
        result.update(Count=len(items), ScannedCount=scanned)
        # A page that ends exactly at the last item: real DynamoDB returned no key for a plain query on a table or a
        # global index, and a key when a filter was given or the index was local (4 recorded cases; a fitted rule).
        peeks = filter_tree is None and (ix is None or ix.is_global)
        if self.page_end_key == "always":            # real DynamoDB does both; see docs/limits.md
            peeks = False
        elif self.page_end_key == "never":
            peeks = True
        if last is not None and (scanned < len(rows) or (limit is not None and scanned >= limit and not peeks)):
            result["LastEvaluatedKey"] = self._last_key(t, ix, last)
        units = max(0.5, -(-size // 4096) * (1.0 if p.get("ConsistentRead") else 0.5))
        result.update(self._capacity(p, t.name, units))
        return result

    def _select(self, t, ix, p, op: str) -> tuple:
        if p.get("AttributesToGet") and p.get("ProjectionExpression"):
            used = [k for k in ("ProjectionExpression", "FilterExpression", "KeyConditionExpression") if p.get(k)]
            raise invalid("Can not use both expression and non-expression parameters in the same request: Non-expression "
                          "parameters: {AttributesToGet} Expression parameters: {" + ", ".join(used) + "}")
        select = p.get("Select")
        if select == "ALL_PROJECTED_ATTRIBUTES" and ix is None and not getattr(t, "phantom", False):
            raise invalid(PREFIX + "ALL_PROJECTED_ATTRIBUTES can be used only when Querying using an IndexName")
        projecting = bool(p.get("ProjectionExpression") or p.get("AttributesToGet"))
        if select == "SPECIFIC_ATTRIBUTES" and not projecting:
            raise invalid(PREFIX + "Must specify the AttributesToGet or ProjectionExpression when choosing to get "
                                   "SPECIFIC_ATTRIBUTES")
        if projecting and select not in (None, "SPECIFIC_ATTRIBUTES"):
            what = "only the Count" if select == "COUNT" else select
            raise invalid(PREFIX + ("Cannot specify the AttributesToGet when choosing to get " + what
                                    if p.get("AttributesToGet")
                                    else "Cannot specify the ProjectionExpression when choosing to get " + what))
        if ix is not None and ix.is_global:
            if select == "ALL_ATTRIBUTES" and ix.projection.get("ProjectionType") != "ALL":
                raise invalid("One or more parameter values were invalid: Select type ALL_ATTRIBUTES is not supported "
                              f"for global secondary index {ix.name} because its projection type is not ALL")
            if p.get("ConsistentRead"):
                raise invalid("Consistent reads are not supported on global secondary indexes")
        return select or ("ALL_PROJECTED_ATTRIBUTES" if ix is not None else "ALL_ATTRIBUTES")

    def op_Query(self, p):
        t = self._table(p["TableName"])
        self._legacy_conflict(p, write=False)
        ctx = self._Ctx(p, "Query", ("KeyConditionExpression", "FilterExpression", "ProjectionExpression"))
        if not p.get("KeyConditionExpression") and not p.get("KeyConditions"):
            raise invalid("Either the KeyConditions or KeyConditionExpression parameter must be specified in the request.")
        ix = self._index(t, p)
        select = self._select(t, ix, p, "Query")
        schema = ix.schema if ix is not None else t.schema
        hash_name = schema[0][0]
        range_name = schema[1][0] if len(schema) > 1 else None
        if p.get("KeyConditions"):
            tree = self._legacy_tree(p["KeyConditions"], "AND", "KeyConditions")
        else:
            tree = ctx.parse(p["KeyConditionExpression"], "KeyConditionExpression", "condition")
        filter_tree = ctx.parse(p["FilterExpression"], "FilterExpression", "condition") if p.get("FilterExpression") else None
        if p.get("QueryFilter"):
            filter_tree = self._legacy_tree(p["QueryFilter"], p.get("ConditionalOperator"), "QueryFilter")
        paths = ctx.parse(p["ProjectionExpression"], "ProjectionExpression", "projection") \
            if p.get("ProjectionExpression") else ([[a] for a in p["AttributesToGet"]] if p.get("AttributesToGet") else None)
        ctx.finish()
        # the key condition: hash = value, optionally AND one condition on the range key
        parts = []

        def flatten(node):
            if node[0] == "and":
                flatten(node[1])
                flatten(node[2])
            else:
                parts.append(node)

        flatten(tree)
        bad_op = "Invalid KeyConditionExpression: Invalid operator used in KeyConditionExpression"
        for part in parts:
            if part[0] in ("or", "not") or (part[0] == "cmp" and part[1] == "<>") or \
                    (part[0] == "call" and part[1] != "begins_with") or part[0] == "in":
                raise invalid(bad_op)
            others = part[3:] if part[0] == "cmp" else part[2:] if part[0] == "between" else part[2][1:]
            if any(x[0] != "value" for x in others):         # a key is compared with a value, never with an attribute
                raise invalid(bad_op)
        for part in parts:                    # what can be checked without the table's schema
            if part[0] == "between" and part[2][0] == "value" and part[3][0] == "value" and \
                    type_of(part[2][1]) == type_of(part[3][1]) and compare(part[2][1], part[3][1]) > 0:
                def text(v):
                    kind = type_of(v)
                    return "{" + kind + ":" + str(out(v)[kind]) + "}"
                raise invalid("Invalid KeyConditionExpression: The BETWEEN operator requires upper bound to be greater "
                              f"than or equal to lower bound; lower bound operand: AttributeValue: {text(part[2][1])}, "
                              f"upper bound operand: AttributeValue: {text(part[3][1])}")
        self._real(t)
        if sum(1 for _, k in schema if k == "HASH") > 1 or sum(1 for _, k in schema if k == "RANGE") > 1:
            return self._query_multi(t, ix, p, ctx, select, paths, filter_tree, parts, schema)
        named = [n for part in parts for n in [k for k in dict(schema) if self._on(part, k)]]
        if len(named) != len(set(named)):
            raise invalid("Invalid KeyConditionExpression: KeyConditionExpressions must only contain one condition per key")
        hash_value, range_cond = None, None
        for part in parts:
            if part[0] == "cmp" and part[2][0] == "path" and part[2][1] == [hash_name]:
                if part[1] != "=":
                    raise invalid("Query key condition not supported")
                hash_value = expr.resolve(part[3], {})
            elif range_name is not None and self._on(part, range_name):
                if part[0] not in ("cmp", "between", "call") or (part[0] == "cmp" and part[1] == "<>") or \
                        (part[0] == "call" and part[1] != "begins_with"):
                    raise invalid("Query key condition not supported")
                range_cond = part
            else:
                missing = hash_name if hash_value is None and not any(
                    q[0] == "cmp" and q[2][0] == "path" and q[2][1] == [hash_name] for q in parts) else range_name
                if missing is None:
                    raise invalid("Query key condition not supported")
                raise invalid(f"Query condition missed key schema element: {missing}")
        if hash_value is None:
            raise invalid(f"Query condition missed key schema element: {hash_name}")
        if len(parts) > 2:
            raise invalid("Query key condition not supported")
        if type_of(hash_value) != t.attrs[hash_name]:
            raise invalid("One or more parameter values were invalid: Condition parameter type does not match schema type")
        if range_cond is not None:
            operands = [expr.resolve(x, {}) for x in (range_cond[3:4] if range_cond[0] == "cmp" else
                                                      range_cond[2:4] if range_cond[0] == "between" else range_cond[2][1:])]
            if range_cond[0] == "call" and type_of(operands[0]) not in ("S", "B"):
                raise invalid("Invalid KeyConditionExpression: Incorrect operand type for operator or function; operator "
                              f"or function: begins_with, operand type: {type_of(operands[0])}")
            if any(type_of(v) != t.attrs[range_name] for v in operands):
                raise invalid("One or more parameter values were invalid: Condition parameter type does not match schema "
                              "type")
            if range_cond[0] == "between" and compare(operands[0], operands[1]) > 0:
                def text(v):
                    kind = type_of(v)
                    return "{" + kind + ":" + str(out(v)[kind]) + "}"
                raise invalid("Invalid KeyConditionExpression: The BETWEEN operator requires upper bound to be greater "
                              f"than or equal to lower bound; lower bound operand: AttributeValue: {text(operands[0])}, "
                              f"upper bound operand: AttributeValue: {text(operands[1])}")
        if ix is not None:
            kind = ix.projection.get("ProjectionType", "ALL")
            held = set(t.key_names()) | {n for n, _ in ix.schema} | set(ix.projection.get("NonKeyAttributes") or [])
            if kind != "ALL":
                lost = sorted({path[0] for path in (paths or [])} - held)
                if lost and ix.is_global and p.get("ProjectionExpression"):
                    raise invalid("One or more parameter values were invalid: Global secondary index "
                                  f"{ix.name} does not project [{', '.join(lost)}]")
                lost = sorted({path[0] for path in expr.paths_in(filter_tree)} - held) if filter_tree is not None else []
                if lost:
                    raise invalid(f"One or more parameter values were invalid: Secondary index {ix.name} does not "
                                  f"project one or more filter attributes: [{', '.join(lost)}]")
        if filter_tree is not None:
            keys = [n for n, _ in schema]
            for path in expr.paths_in(filter_tree):
                if path[0] in keys:
                    raise invalid("Filter Expression can only contain non-primary key attributes: Primary key "
                                  f"attribute: {path[0]}")
        rows = [r for r in self._candidates(t, ix) if compare(r[hash_name], hash_value) == 0]
        if range_cond is not None:
            rows = [r for r in rows if expr.evaluate(range_cond, r)]
        tie = [n for n in t.key_names() if n not in dict(schema)]
        rows.sort(key=lambda r: ((order_key(r[range_name]),) if range_name else ()) + tuple(order_key(r[n]) for n in tie))
        if p.get("ScanIndexForward") is False:
            rows.reverse()
        return self._page(t, ix, rows, p, ctx, select, paths, filter_tree, scan=False, hash_value=hash_value,
                          range_cond=range_cond)

    def _query_multi(self, t, ix, p, ctx, select, paths, filter_tree, parts, schema):
        """A global index with multi-attribute keys (up to four HASH and four RANGE attributes): every HASH attribute
        needs an equality, RANGE attributes are matched left to right (recorded: features_0_3.json)."""
        hashes = [n for n, k in schema if k == "HASH"]
        ranges = [n for n, k in schema if k == "RANGE"]
        named = [n for part in parts for n in hashes + ranges if self._on(part, n)]
        if len(named) != len(set(named)):
            raise invalid("Invalid KeyConditionExpression: KeyConditionExpressions must only contain one condition per key")
        eq = {part[2][1][0]: expr.resolve(part[3], {}) for part in parts
              if part[0] == "cmp" and part[1] == "=" and part[2][0] == "path" and len(part[2][1]) == 1}
        missing = [n for n in hashes if n not in eq]
        if missing:
            raise invalid(f"HASH key attributes {', '.join(missing)} must have equality conditions specified in the "
                          "query")
        conds = [part for part in parts if not any(self._on(part, h) for h in hashes)]
        on = [n for n in ranges if any(self._on(c, n) for c in conds)]
        for i, n in enumerate(ranges):                  # a condition on a RANGE attribute needs equality on those before
            if n in on:
                for before in ranges[:i]:
                    if before not in eq or not any(c[0] == "cmp" and c[1] == "=" and self._on(c, before) for c in conds):
                        raise invalid(f"RANGE key attributes {before} must have equality conditions specified in the query "
                                      f"because a condition is present on key attribute {n}")
        for n in hashes:
            if type_of(eq[n]) in ("S", "B") and not out(eq[n])[type_of(eq[n])]:
                raise invalid("One or more parameter values are not valid. The AttributeValue for a key attribute cannot "
                              f"contain an empty string value. Key: {n}")
        if filter_tree is not None:
            for path in expr.paths_in(filter_tree):
                if path[0] in hashes + ranges:
                    raise invalid("Filter Expression can only contain non-primary key attributes: Primary key "
                                  f"attribute: {path[0]}")
        kind = ix.projection.get("ProjectionType", "ALL")
        if kind != "ALL":
            held = set(t.key_names()) | set(hashes + ranges) | set(ix.projection.get("NonKeyAttributes") or [])
            lost = sorted({path[0] for path in (paths or [])} - held)
            if lost and p.get("ProjectionExpression"):
                raise invalid(f"One or more parameter values were invalid: Global secondary index {ix.name} does not "
                              f"project [{', '.join(lost)}]")
            lost = sorted({path[0] for path in expr.paths_in(filter_tree)} - held) if filter_tree is not None else []
            if lost:
                raise invalid(f"One or more parameter values were invalid: Secondary index {ix.name} does not project "
                              f"one or more filter attributes: [{', '.join(lost)}]")
        for n in hashes:
            if type_of(eq[n]) != t.attrs.get(n):
                raise invalid("One or more parameter values were invalid: Condition parameter type does not match "
                              "schema type")
        for c in conds:
            for n in ranges:
                if self._on(c, n):
                    operands = [expr.resolve(x, {}) for x in (c[3:4] if c[0] == "cmp" else c[2:4] if c[0] == "between"
                                                              else c[2][1:])]
                    if any(type_of(v) != t.attrs.get(n) for v in operands):
                        raise invalid("One or more parameter values were invalid: Condition parameter type does not "
                                      "match schema type")
        rows = [r for r in self._candidates(t, ix) if all(n in r and compare(r[n], eq[n]) == 0 for n in hashes)]
        rows = [r for r in rows if all(expr.evaluate(c, r) for c in conds)]
        tie = [n for n in t.key_names() if n not in dict(schema)]
        rows.sort(key=lambda r: tuple((0, order_key(r[n])) if n in r else (-1, "") for n in ranges)
                  + tuple(order_key(r[n]) for n in tie))
        if p.get("ScanIndexForward") is False:
            rows.reverse()
        return self._page(t, ix, rows, p, ctx, select, paths, filter_tree, scan=False, hash_value=eq[hashes[0]],
                          range_cond=None)

    @staticmethod
    def _on(part, name: str) -> bool:
        target = part[2] if part[0] == "cmp" else part[1] if part[0] == "between" else \
            (part[2][0] if part[0] == "call" and part[2] else None)
        return target is not None and target[0] == "path" and target[1] == [name]

    def op_Scan(self, p):
        t = self._table(p["TableName"])
        self._legacy_conflict(p, write=False)
        if p.get("Segment") is not None and p.get("TotalSegments") is None:
            raise invalid("The TotalSegments parameter is required but was not present in the request when Segment "
                          "parameter is present")
        if p.get("TotalSegments") is not None and p.get("Segment") is None:
            raise invalid("The Segment parameter is required but was not present in the request when parameter "
                          "TotalSegments is present")
        if p.get("Segment") is not None and p["Segment"] >= p["TotalSegments"]:
            raise invalid("The Segment parameter is zero-based and must be less than parameter TotalSegments")
        ctx = self._Ctx(p, "Scan", ("FilterExpression", "ProjectionExpression"))
        ix = self._index(t, p)
        select = self._select(t, ix, p, "Scan")
        filter_tree = None
        if p.get("FilterExpression"):
            try:
                filter_tree = ctx.parser(p["FilterExpression"], "FilterExpression").condition()
            except expr.Syntax as e:
                raise invalid(str(e)) from None
        paths = ctx.parse(p["ProjectionExpression"], "ProjectionExpression", "projection") \
            if p.get("ProjectionExpression") else ([[a] for a in p["AttributesToGet"]] if p.get("AttributesToGet") else None)
        if p.get("ScanFilter"):
            filter_tree = self._legacy_tree(p["ScanFilter"], p.get("ConditionalOperator"), "ScanFilter")
        ctx.finish()
        self._real(t)
        schema = ix.schema if ix is not None else t.schema
        names = [n for n, _ in schema] + [n for n in t.key_names() if n not in dict(schema)]
        rows = sorted(self._candidates(t, ix), key=lambda r: tuple(order_key(r[n]) for n in names))
        if p.get("TotalSegments", 1) > 1:        # every item belongs to one segment
            rows = [r for r in rows if hash(str(order_key(r[names[0]]))) % p["TotalSegments"] == p["Segment"]]
        return self._page(t, ix, rows, p, ctx, select, paths, filter_tree, scan=True)

    # ------------------------------------------------------------------------------------------- batches
    def op_BatchWriteItem(self, p):
        if not p["RequestItems"]:
            raise invalid("The requestItems parameter is required for BatchWriteItem")
        total = sum(len(v) for v in p["RequestItems"].values())
        if total > 25 and all(len(v) <= 25 for v in p["RequestItems"].values()):
            raise invalid("Too many items requested for the BatchWriteItem call")
        if total > 25:
            raise invalid(PREFIX + "Value at 'requestItems' failed to satisfy constraint: Map value must satisfy "
                          "constraint: [Member must have length less than or equal to 25, Member must have length "
                          "greater than or equal to 1]")
        plan = []
        for name, requests in p["RequestItems"].items():
            t = self._table(name)
            seen = set()
            for r in requests:
                if "PutRequest" in r:
                    try:
                        item = self._check_item(t, r["PutRequest"]["Item"])
                    except DynamoError as e:
                        if getattr(t, "phantom", False) and e.message.startswith(PREFIX):
                            raise invalid(e.message[len(PREFIX):]) from None
                        raise
                    key = t.key_of(item)
                    plan.append((t, key, item))
                else:
                    key = t.key_of(self._check_key(t, r["DeleteRequest"]["Key"]))
                    plan.append((t, key, None))
                if getattr(t, "phantom", False):
                    continue
                if key in seen:
                    raise invalid("Provided list of item keys contains duplicates")
                seen.add(key)
        for t, key, item in plan:
            self._real(t)
        held = self._take_unprocessed(len(plan))
        left: dict = {}
        for (t, key, item), raw in zip(plan[len(plan) - held:], [r for rs in p["RequestItems"].values() for r in rs][len(plan) - held:]):
            left.setdefault(t.name, []).append(raw)
        units: dict = {}
        requests = [(self._table(name), r.get("PutRequest", {}).get("Item") or r["DeleteRequest"]["Key"])
                    for name, rs in p["RequestItems"].items() for r in rs]
        for t, key, item in plan[:len(plan) - held]:
            size = item_bytes({a: clean(v) for a, v in (item or t.items.get(key) or {}).items()})
            units[t.name] = units.get(t.name, 0.0) + max(1, -(-size // 1024))    # 1 KB write units per request
            self._write(t, key, item)
        out = {"UnprocessedItems": left}
        if p.get("ReturnConsumedCapacity") in ("TOTAL", "INDEXES"):
            out["ConsumedCapacity"] = [{"TableName": n, "CapacityUnits": float(u)} for n, u in units.items()]
        out.update(self._collections(p, requests[:len(plan) - held]))
        return out

    @staticmethod
    def _collections(p: dict, written: list) -> dict:
        """ItemCollectionMetrics of a request that writes to several tables: one entry per collection of a table with a
        local index."""
        found: dict = {}
        for t, item in written:
            if p.get("ReturnItemCollectionMetrics") == "SIZE" and any(not ix.is_global for ix in t.indexes.values()):
                name = t.key_names()[0]
                row = {"ItemCollectionKey": {name: item[name]}, "SizeEstimateRangeGB": [0.0, 1.0]}
                if row not in found.setdefault(t.name, []):
                    found[t.name].append(row)
        return {"ItemCollectionMetrics": found} if found else {}

    def op_BatchGetItem(self, p):
        responses = {}
        if not p["RequestItems"]:
            raise invalid(PREFIX + "Value at 'RequestItems' failed to satisfy constraint: Member must have length greater "
                                   "than or equal to 1")
        for name, spec in p["RequestItems"].items():
            if len(spec["Keys"]) > 100:
                raise invalid(f"{PREFIX}Value at 'RequestItems.{name}.member.Keys' failed to satisfy constraint: Member "
                              "must have length less than or equal to 100")
        if sum(len(v["Keys"]) for v in p["RequestItems"].values()) > 100:
            raise invalid(PREFIX + "Value at 'requestItems' failed to satisfy constraint: Member must have length less "
                          "than or equal to 100")
        capacity = []
        held = min(getattr(self, "unprocessed_get", 0), sum(len(v["Keys"]) for v in p["RequestItems"].values()))
        self.unprocessed_get = 0
        back = {}                                   # table -> the keys left unprocessed, from the end of the request
        for name in reversed(list(p["RequestItems"])):
            keys = p["RequestItems"][name]["Keys"]
            take = min(held, len(keys))
            if take:
                back[name] = keys[len(keys) - take:]
            held -= take
        back = dict(reversed(list(back.items())))
        for name, spec in p["RequestItems"].items():
            t = self._table(name)
            if spec.get("AttributesToGet") and spec.get("ProjectionExpression"):
                raise invalid("Can not use both expression and non-expression parameters in the same request: "
                              "Non-expression parameters: {AttributesToGet} Expression parameters: {ProjectionExpression}")
            ctx = self._Ctx(spec, "BatchGetItem", ("ProjectionExpression",))
            paths = ctx.parse(spec["ProjectionExpression"], "ProjectionExpression", "projection") \
                if spec.get("ProjectionExpression") else ([[n] for n in spec["AttributesToGet"]] if spec.get("AttributesToGet") else None)
            ctx.finish()
            seen, rows, units, read = set(), [], 0.0, set()
            for key in spec["Keys"]:
                k = t.key_of(self._check_key(t, key))
                raw = repr(sorted((a, repr(v)) for a, v in key.items()))
                if raw in seen:              # the same key written the same way; "1" and "1.00" are not (recorded)
                    raise invalid("Provided list of item keys contains duplicates")
                seen.add(raw)
                if k in read:                # ... but the item comes back once
                    continue
                read.add(k)
                size = item_bytes({a: clean(v) for a, v in t.items[k].items()}) if k in t.items else 0
                # each key read is charged as a GetItem: 4 KB units of the whole item, half for eventual consistency
                units += max(1, -(-size // 4096)) * (1.0 if spec.get("ConsistentRead") else 0.5)
                if k in t.items and not any(key is b for b in back.get(name, [])):
                    rows.append(self._show(self._project(t.items[k], paths)))
            responses[name] = rows
            capacity.append({"TableName": name, "CapacityUnits": units})
        out = {"Responses": responses, "UnprocessedKeys": {}}
        if back:                         # Simulator.unprocessed_next(n, "BatchGetItem"): the last n keys come back
            for name, keys in back.items():
                spec = p["RequestItems"][name]
                out["UnprocessedKeys"][name] = {**{k: v for k, v in spec.items() if k != "Keys"}, "Keys": keys}
        if p.get("ReturnConsumedCapacity") in ("TOTAL", "INDEXES"):
            out["ConsumedCapacity"] = capacity
        return out

    def _take_unprocessed(self, total: int) -> int:
        """How many of a batch's requests to leave unprocessed (set by Simulator.unprocessed_next)."""
        n = min(getattr(self, "unprocessed", 0), total)
        self.unprocessed = 0
        return n

    def op_TransactWriteItems(self, p):
        if len(p["TransactItems"]) > 100:
            raise invalid(PREFIX + "Value at 'TransactItems' failed to satisfy constraint: Member must have length less "
                                   "than or equal to 100")
        token = p.get("ClientRequestToken")
        if token is not None:
            if len(token) > 36:
                raise invalid(PREFIX + "Value at 'ClientRequestToken' failed to satisfy constraint: Member must have "
                                       "length less than or equal to 36")
            body = repr(p["TransactItems"])
            if token in self.tokens:        # the same request again within ten minutes changes nothing
                if self.tokens[token] != body:
                    raise DynamoError("IdempotentParameterMismatchException", "Specified idempotent token was used with "
                                      "different request parameters within the idempotency window")
                return self._transaction_capacity(p, "ReadCapacityUnits")
        plan, seen, reasons = [], set(), []
        for entry in p["TransactItems"]:
            (kind, a), = entry.items()
            t = self._table(a["TableName"])
            if kind == "Put":
                try:
                    item = self._check_item(t, a["Item"])
                except DynamoError as e:
                    if getattr(t, "phantom", False) or not ("Index Key" in e.message or "Missing the key" in e.message):
                        raise
                    item = e                # an item an index cannot take cancels the transaction, see below
                    key = ("invalid", len(plan))
                    plan.append((kind, a, t, key, item))
                    continue
                key = t.key_of(item)
            else:
                item = None
                key = t.key_of(self._check_key(t, a["Key"]))
            if (t.name, key) in seen and not getattr(t, "phantom", False):
                raise invalid("Transaction request cannot include multiple operations on one item")
            seen.add((t.name, key))
            plan.append((kind, a, t, key, item))
        staged, details = [], []            # details: what a failed action adds to its reason
        refused = any(isinstance(item, DynamoError) for _, _, _, _, item in plan)
        for kind, a, t, key, item in plan:
            ctx = self._Ctx(a, "Transact", ("ConditionExpression", "UpdateExpression"))
            old = t.items.get(key)
            if isinstance(item, DynamoError):
                reasons.append("ValidationError")
                details.append({"Message": item.message})
                continue
            if refused:                     # with an item that cannot be stored, the others are not looked at
                reasons.append("None")
                details.append({})
                continue
            try:
                if kind == "Update":
                    actions = ctx.parse(a["UpdateExpression"], "UpdateExpression", "update")
                self._condition(ctx, a, old)
                ctx.finish()
                if kind == "Update":
                    base = old if old is not None else {n: clean(v) for n, v in a["Key"].items()}
                    try:
                        item = self._check_item(t, self._apply_update(t, base, actions)[0], updating=True)
                    except (DynamoError, ValidationError) as e:
                        reasons.append("ValidationError")       # the update does not fit the stored item
                        details.append({"Message": getattr(e, "message", str(e))})
                        continue
                reasons.append("None")
                details.append({})
                staged.append((kind, t, key, item))
            except DynamoError as e:
                if e.code != "ConditionalCheckFailedException":
                    raise
                reasons.append("ConditionalCheckFailed")
                details.append({"Message": e.message, **e.extra})
        if any(r != "None" for r in reasons):
            raise DynamoError("TransactionCanceledException", "Transaction cancelled, please refer cancellation reasons "
                              f"for specific reasons [{', '.join(reasons)}]",
                              CancellationReasons=[{"Code": r, **more} for r, more in zip(reasons, details)])
        for kind, t, key, item in staged:
            if kind in ("Put", "Update"):
                self._write(t, key, item)
            elif kind == "Delete":
                self._write(t, key, None)
        if token is not None:
            self.tokens[token] = body
        return {**self._transaction_capacity(p, "WriteCapacityUnits"),
                **self._collections(p, [(t, a.get("Item") or a["Key"]) for kind, a, t, _, _ in plan
                                       if kind != "ConditionCheck"])}

    def _transaction_capacity(self, p: dict, kind: str) -> dict:
        """ConsumedCapacity of a write transaction: two units per kilobyte of each item, per table. A repeated request
        with the same token is charged as reads."""
        if p.get("ReturnConsumedCapacity") not in ("TOTAL", "INDEXES"):
            return {}
        totals: dict = {}
        for entry in p["TransactItems"]:
            (_, a), = entry.items()
            size = item_bytes({k: clean(v) for k, v in (a.get("Item") or a.get("Key") or {}).items()})
            totals[a["TableName"]] = totals.get(a["TableName"], 0.0) + 2.0 * max(1, -(-size // 1024))
        rows = [{"TableName": name, "CapacityUnits": units, kind: units} for name, units in totals.items()]
        return {"ConsumedCapacity": rows}

    def op_TransactGetItems(self, p):
        if len(p["TransactItems"]) > 100:
            raise invalid(PREFIX + "Value at 'TransactItems' failed to satisfy constraint: Member must have length less "
                                   "than or equal to 100")
        rows, seen, used = [], set(), {}
        for entry in p["TransactItems"]:
            a = entry["Get"]
            t = self._table(a["TableName"])
            if not getattr(t, "phantom", False):
                self._check_key(t, a["Key"])
            ident = t.key_of(a["Key"]) if not getattr(t, "phantom", False) and all(
                n in a["Key"] for n in t.key_names()) else repr(a["Key"])
            if (t.name, ident) in seen and not getattr(t, "phantom", False):   # "1" and "1.0" are one item (recorded)
                raise invalid("Transaction request cannot include multiple operations on one item")
            seen.add((t.name, ident))
            ctx = self._Ctx(a, "TransactGetItems", ("ProjectionExpression",))
            paths = ctx.parse(a["ProjectionExpression"], "ProjectionExpression", "projection") \
                if a.get("ProjectionExpression") else None
            ctx.finish()
            item = t.items.get(t.key_of(self._check_key(t, a["Key"])))
            rows.append({"Item": self._show(self._project(item, paths))} if item is not None else {})
            used[t.name] = used.get(t.name, 0.0) + 2.0 * max(1, -(-item_bytes(item or {}) // 4096))
        return {"Responses": rows, **self._capacities(p, used, "ReadCapacityUnits")}
