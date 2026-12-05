"""The DynamoDB engine: tables, items and indexes in memory.

Response shapes, error codes and messages follow recordings of real Amazon DynamoDB (tests/fixtures/real).
`Engine.call(operation, params, request)` returns the parsed response or raises DynamoError.
"""
from __future__ import annotations

import copy
import datetime
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from . import expr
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


class Engine:
    def __init__(self, clock=None):
        self.tables: dict = {}
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

    def call(self, operation: str, params: dict, request: dict) -> dict:
        method = getattr(self, "op_" + operation, None)
        if method is None:
            raise NotSimulated(f"dynamodb.{operation} is not simulated")
        self.region = request.get("region") or "us-east-1"
        try:
            return method(params)
        except ValidationError as e:
            raise invalid(str(e)) from None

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
            billing["LastUpdateToPayPerRequestDateTime"] = t.created
        if state == "DELETING":
            return {"TableName": t.name, "TableStatus": "DELETING", "ProvisionedThroughput": zero, "TableSizeBytes": 0,
                    "ItemCount": 0, "TableArn": arn, "TableId": t.table_id, "BillingModeSummary": billing,
                    "DeletionProtectionEnabled": False}
        d = {"AttributeDefinitions": [{"AttributeName": n, "AttributeType": t.attrs[n]} for n in sorted(t.attrs)],
             "TableName": t.name, "KeySchema": [{"AttributeName": n, "KeyType": k} for n, k in t.schema],
             "TableStatus": state, "CreationDateTime": t.created, "ProvisionedThroughput": zero, "TableSizeBytes": 0,
             "ItemCount": 0, "TableArn": arn, "TableId": t.table_id, "BillingModeSummary": billing}
        for is_global, key in ((False, "LocalSecondaryIndexes"), (True, "GlobalSecondaryIndexes")):
            rows = []
            for ix in t.indexes.values():
                if ix.is_global != is_global:
                    continue
                row = {"IndexName": ix.name, "KeySchema": [{"AttributeName": n, "KeyType": k} for n, k in ix.schema],
                       "Projection": copy.deepcopy(ix.projection)}
                if is_global:
                    row.update(IndexStatus=state, ProvisionedThroughput=dict(zero))
                row.update(IndexSizeBytes=0, ItemCount=0, IndexArn=f"{arn}/index/{ix.name}")
                if is_global and state == "ACTIVE":
                    row["WarmThroughput"] = dict(warm)
                rows.append(row)
            if rows:
                d[key] = rows
        d["DeletionProtectionEnabled"] = False
        if state == "ACTIVE":
            d["WarmThroughput"] = dict(warm)
        return d

    def op_CreateTable(self, p):
        name = p["TableName"]
        if name in self.tables:
            raise DynamoError("ResourceInUseException", f"Table already exists: {name}")
        if p.get("BillingMode") != "PAY_PER_REQUEST":
            raise NotSimulated("CreateTable with provisioned capacity (only BillingMode=PAY_PER_REQUEST)")
        attrs = {a["AttributeName"]: a["AttributeType"] for a in p["AttributeDefinitions"]}
        schema = [(k["AttributeName"], k["KeyType"]) for k in p["KeySchema"]]
        t = Table(name, self.region, attrs, schema, self.clock(), str(uuid.uuid4()))
        used = {n for n, _ in schema}
        for is_global, key in ((True, "GlobalSecondaryIndexes"), (False, "LocalSecondaryIndexes")):
            for ix in p.get(key) or []:
                ischema = [(k["AttributeName"], k["KeyType"]) for k in ix["KeySchema"]]
                used |= {n for n, _ in ischema}
                t.indexes[ix["IndexName"]] = Index(ix["IndexName"], ischema, copy.deepcopy(ix["Projection"]), is_global)
        missing = sorted(used - set(attrs))
        if missing:
            raise invalid("One or more parameter values were invalid: Some index key attributes are not defined in "
                          f"AttributeDefinitions. Keys: [{', '.join(missing)}], AttributeDefinitions: "
                          f"[{', '.join(sorted(attrs))}]")
        if set(attrs) - used:
            raise invalid("One or more parameter values were invalid: Number of attributes in KeySchema does not exactly "
                          "match number of attributes defined in AttributeDefinitions")
        self.tables[name] = t
        return {"TableDescription": self._describe(t, "CREATING")}

    def op_DescribeTable(self, p):
        return {"Table": self._describe(self._table(p["TableName"], describe=True), "ACTIVE")}

    def op_DeleteTable(self, p):
        t = self._table(p["TableName"], describe=True)
        del self.tables[t.name]
        return {"TableDescription": self._describe(t, "DELETING")}

    def op_ListTables(self, p):
        names = sorted(self.tables)
        start = p.get("ExclusiveStartTableName")
        if start:
            names = [n for n in names if n > start]
        limit = p.get("Limit", 100)
        result = {"TableNames": names[:limit]}
        if len(names) > limit:
            result["LastEvaluatedTableName"] = names[limit - 1]
        return result

    def op_DescribeTimeToLive(self, p):
        t = self._table(p["TableName"])
        d = {"TimeToLiveStatus": "ENABLED", "AttributeName": t.ttl} if t.ttl else {"TimeToLiveStatus": "DISABLED"}
        return {"TimeToLiveDescription": d}

    def op_UpdateTimeToLive(self, p):
        t = self._table(p["TableName"])
        spec = p["TimeToLiveSpecification"]
        if spec["Enabled"]:
            if t.ttl:
                raise invalid("TimeToLive is already enabled")
            t.ttl = spec["AttributeName"]
        else:
            if not t.ttl:
                raise invalid("TimeToLive is already disabled")
            t.ttl = None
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
    def _check_key(self, t: Table, key: dict) -> dict:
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
        return cleaned

    def _check_item(self, t: Table, item: dict) -> dict:
        try:
            cleaned = {k: clean(v) for k, v in item.items()}
        except ValidationError as e:
            raise invalid(PREFIX + str(e)) from None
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
        if item_bytes(cleaned) > 400 * 1024:
            raise invalid("Item size has exceeded the maximum allowed size")
        return cleaned

    @staticmethod
    def _show(item: Optional[dict]) -> dict:
        return {k: out(v) for k, v in item.items()} if item is not None else {}

    @staticmethod
    def _project(item: dict, paths: Optional[list]) -> dict:
        if paths is None:
            return item
        result: dict = {}
        for path in paths:
            v = expr.get_path(item, path)
            if v is None:
                continue
            if len(path) == 1:
                result[path[0]] = v
            else:                          # a nested path keeps its containers
                cur_src, cur_dst = item[path[0]], result.setdefault(path[0], {type_of(item[path[0]]): {} if "M" in item[path[0]] else []})
                for depth, part in enumerate(path[1:], 1):
                    last = depth == len(path) - 1
                    if isinstance(part, int):
                        nxt = cur_src["L"][part]
                        if last:
                            cur_dst["L"].append(nxt)
                        else:
                            new = {type_of(nxt): {} if "M" in nxt else []}
                            cur_dst["L"].append(new)
                            cur_dst = new
                    else:
                        nxt = cur_src["M"][part]
                        if last:
                            cur_dst["M"][part] = nxt
                        else:
                            cur_dst = cur_dst["M"].setdefault(part, {type_of(nxt): {} if "M" in nxt else []})
                    cur_src = nxt
        return result

    def _condition(self, ctx, p: dict, old: Optional[dict], field_name: str = "ConditionExpression"):
        text = p.get(field_name)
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
        t.items[key] = item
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
        key = self._check_key(t, p["Key"])
        item = t.items.get(t.key_of(key))
        result = {"Item": self._show(self._project(item, paths))} if item is not None else {}
        result.update(self._capacity(p, t.name, 1.0 if p.get("ConsistentRead") else 0.5))
        return result

    def op_DeleteItem(self, p):
        t = self._table(p["TableName"])
        if p.get("ReturnValues") not in (None, "NONE", "ALL_OLD"):
            raise invalid(PREFIX + "ReturnValues can only be ALL_OLD or NONE")
        ctx = self._Ctx(p, "DeleteItem", ("ConditionExpression",))
        key = self._check_key(t, p["Key"])
        k = t.key_of(key)
        old = t.items.get(k)
        self._condition(ctx, p, old)
        ctx.finish()
        t.items.pop(k, None)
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

        for path, node in actions["SET"]:
            check_key(path)
            v = value_of(node)
            cur, last = parent(path), path[-1]
            if isinstance(last, int):
                if "L" not in cur:
                    raise invalid("The document path provided in the update expression is invalid for update")
                if last < len(cur["L"]):
                    cur["L"][last] = v
                else:
                    cur["L"].append(v)
            else:
                if "M" not in cur:
                    raise invalid("The document path provided in the update expression is invalid for update")
                cur["M"][last] = v
            touched.append(path)
        removals = []
        for path in actions["REMOVE"]:
            check_key(path)
            try:
                cur = parent(path)
            except DynamoError:
                continue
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
            existing = cur["M"].get(last) if "M" in cur and not isinstance(last, int) else None
            tv = type_of(v)
            if tv not in ("N", "SS", "NS", "BS") or (existing is not None and type_of(existing) != tv):
                raise invalid("An operand in the update expression has an incorrect data type")
            if existing is None:
                cur["M"][last] = v
            elif tv == "N":
                cur["M"][last] = expr.arithmetic("+", existing, v)
            else:
                cur["M"][last] = {tv: existing[tv] + [x for x in v[tv] if x not in existing[tv]]}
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
        ctx = self._Ctx(p, "UpdateItem", ("ConditionExpression", "UpdateExpression"))
        actions = ctx.parse(p["UpdateExpression"], "UpdateExpression", "update") if p.get("UpdateExpression") else \
            {"SET": [], "REMOVE": [], "ADD": [], "DELETE": []}
        tree = ctx.parse(p["ConditionExpression"], "ConditionExpression", "condition") \
            if p.get("ConditionExpression") else None
        ctx.finish()
        key = self._check_key(t, p["Key"])
        k = t.key_of(key)
        old = t.items.get(k)
        if tree is not None and not expr.evaluate(tree, old or {}):
            extra = {"Item": self._show(old)} if p.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old else {}
            raise DynamoError("ConditionalCheckFailedException", "The conditional request failed", **extra)
        new, touched = self._apply_update(t, old if old is not None else dict(key), actions)
        new = self._check_item(t, new)
        t.items[k] = new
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
        if name is None:
            return None
        if name not in t.indexes:
            raise invalid(f"The table does not have the specified index: {name}")
        return t.indexes[name]

    def _shape(self, t: Table, ix: Optional[Index], item: dict, select: str, paths) -> dict:
        """An item as an index returns it (its projected attributes), then the request's projection."""
        if ix is not None and select != "ALL_ATTRIBUTES":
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

    def _page(self, t, ix, rows, p, ctx, select, paths, filter_tree, scan: bool) -> dict:
        limit = p.get("Limit")
        start = p.get("ExclusiveStartKey")
        if start is not None:
            names = set(t.key_names()) | ({n for n, _ in ix.schema} if ix is not None else set())
            if set(start) != names:
                raise invalid("The provided starting key is invalid")
            start = {n: clean(v) for n, v in start.items()}
            if any(type_of(start[n]) != t.attrs[n] for n in names):
                raise invalid("The provided starting key is invalid")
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
        if last is not None and scanned < len(rows):      # real: no key when the page ends exactly at the last item
            result["LastEvaluatedKey"] = self._last_key(t, ix, last)
        units = max(0.5, -(-size // 4096) * (1.0 if p.get("ConsistentRead") else 0.5))
        result.update(self._capacity(p, t.name, units))
        return result

    def _select(self, t, ix, p, op: str) -> tuple:
        if p.get("AttributesToGet") and p.get("ProjectionExpression"):
            raise invalid("Can not use both expression and non-expression parameters in the same request: Non-expression "
                          "parameters: {AttributesToGet} Expression parameters: {ProjectionExpression}")
        select = p.get("Select")
        projecting = bool(p.get("ProjectionExpression") or p.get("AttributesToGet"))
        if select == "SPECIFIC_ATTRIBUTES" and not projecting:
            raise invalid(PREFIX + "Must specify the AttributesToGet or ProjectionExpression when choosing to get "
                                   "SPECIFIC_ATTRIBUTES")
        if projecting and select not in (None, "SPECIFIC_ATTRIBUTES"):
            raise invalid("Cannot specify the AttributesToGet when choosing to get " + select if p.get("AttributesToGet")
                          else "Cannot specify the ProjectionExpression when choosing to get " + select)
        if ix is not None and ix.is_global:
            if select == "ALL_ATTRIBUTES" and ix.projection.get("ProjectionType") != "ALL":
                raise invalid("One or more parameter values were invalid: Select type ALL_ATTRIBUTES is not supported "
                              f"for global secondary index {ix.name} because its projection type is not ALL")
            if p.get("ConsistentRead"):
                raise invalid("Consistent reads are not supported on global secondary indexes")
        return select or ("ALL_PROJECTED_ATTRIBUTES" if ix is not None else "ALL_ATTRIBUTES")

    def op_Query(self, p):
        t = self._table(p["TableName"])
        if p.get("KeyConditions") or p.get("QueryFilter"):
            raise NotSimulated("Query with the legacy KeyConditions / QueryFilter parameters")
        ctx = self._Ctx(p, "Query", ("KeyConditionExpression", "FilterExpression", "ProjectionExpression"))
        if not p.get("KeyConditionExpression"):
            raise invalid("Either the KeyConditions or KeyConditionExpression parameter must be specified in the request.")
        ix = self._index(t, p)
        select = self._select(t, ix, p, "Query")
        schema = ix.schema if ix is not None else t.schema
        hash_name = schema[0][0]
        range_name = schema[1][0] if len(schema) > 1 else None
        tree = ctx.parse(p["KeyConditionExpression"], "KeyConditionExpression", "condition")
        filter_tree = ctx.parse(p["FilterExpression"], "FilterExpression", "condition") if p.get("FilterExpression") else None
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
        return self._page(t, ix, rows, p, ctx, select, paths, filter_tree, scan=False)

    @staticmethod
    def _on(part, name: str) -> bool:
        target = part[2] if part[0] == "cmp" else part[1] if part[0] == "between" else \
            (part[2][0] if part[0] == "call" and part[2] else None)
        return target is not None and target[0] == "path" and target[1] == [name]

    def op_Scan(self, p):
        t = self._table(p["TableName"])
        if p.get("ScanFilter"):
            raise NotSimulated("Scan with the legacy ScanFilter parameter")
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
        ctx.finish()
        schema = ix.schema if ix is not None else t.schema
        names = [n for n, _ in schema] + [n for n in t.key_names() if n not in dict(schema)]
        rows = sorted(self._candidates(t, ix), key=lambda r: tuple(order_key(r[n]) for n in names))
        if p.get("TotalSegments", 1) > 1:        # every item belongs to one segment
            rows = [r for r in rows if hash(str(order_key(r[names[0]]))) % p["TotalSegments"] == p["Segment"]]
        return self._page(t, ix, rows, p, ctx, select, paths, filter_tree, scan=True)

    # ------------------------------------------------------------------------------------------- batches
    def op_BatchWriteItem(self, p):
        total = sum(len(v) for v in p["RequestItems"].values())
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
                    item = self._check_item(t, r["PutRequest"]["Item"])
                    key = t.key_of(item)
                    plan.append((t, key, item))
                else:
                    key = t.key_of(self._check_key(t, r["DeleteRequest"]["Key"]))
                    plan.append((t, key, None))
                if key in seen:
                    raise invalid("Provided list of item keys contains duplicates")
                seen.add(key)
        for t, key, item in plan:
            if item is None:
                t.items.pop(key, None)
            else:
                t.items[key] = item
        return {"UnprocessedItems": {}}

    def op_BatchGetItem(self, p):
        responses = {}
        if sum(len(v["Keys"]) for v in p["RequestItems"].values()) > 100:
            raise invalid(PREFIX + "Value at 'requestItems' failed to satisfy constraint: Member must have length less "
                          "than or equal to 100")
        for name, spec in p["RequestItems"].items():
            t = self._table(name)
            ctx = self._Ctx(spec, "BatchGetItem", ("ProjectionExpression",))
            paths = ctx.parse(spec["ProjectionExpression"], "ProjectionExpression", "projection") \
                if spec.get("ProjectionExpression") else None
            ctx.finish()
            seen, rows = set(), []
            for key in spec["Keys"]:
                k = t.key_of(self._check_key(t, key))
                if k in seen:
                    raise invalid("Provided list of item keys contains duplicates")
                seen.add(k)
                if k in t.items:
                    rows.append(self._show(self._project(t.items[k], paths)))
            responses[name] = rows
        return {"Responses": responses, "UnprocessedKeys": {}}

    def op_TransactWriteItems(self, p):
        plan, seen, reasons = [], set(), []
        for entry in p["TransactItems"]:
            (kind, a), = entry.items()
            t = self._table(a["TableName"])
            if kind == "Put":
                item = self._check_item(t, a["Item"])
                key = t.key_of(item)
            else:
                item = None
                key = t.key_of(self._check_key(t, a["Key"]))
            if (t.name, key) in seen:
                raise invalid("Transaction request cannot include multiple operations on one item")
            seen.add((t.name, key))
            plan.append((kind, a, t, key, item))
        staged = []
        for kind, a, t, key, item in plan:
            ctx = self._Ctx(a, "Transact", ("ConditionExpression", "UpdateExpression"))
            old = t.items.get(key)
            try:
                if kind == "Update":
                    actions = ctx.parse(a["UpdateExpression"], "UpdateExpression", "update")
                self._condition(ctx, a, old)
                ctx.finish()
                if kind == "Update":
                    base = old if old is not None else {n: clean(v) for n, v in a["Key"].items()}
                    item = self._check_item(t, self._apply_update(t, base, actions)[0])
                reasons.append("None")
                staged.append((kind, t, key, item))
            except DynamoError as e:
                if e.code != "ConditionalCheckFailedException":
                    raise
                reasons.append("ConditionalCheckFailed")
        if "ConditionalCheckFailed" in reasons:
            raise DynamoError("TransactionCanceledException", "Transaction cancelled, please refer cancellation reasons "
                              f"for specific reasons [{', '.join(reasons)}]",
                              CancellationReasons=[{"Code": r} for r in reasons])
        for kind, t, key, item in staged:
            if kind in ("Put", "Update"):
                t.items[key] = item
            elif kind == "Delete":
                t.items.pop(key, None)
        return {}

    def op_TransactGetItems(self, p):
        rows = []
        for entry in p["TransactItems"]:
            a = entry["Get"]
            t = self._table(a["TableName"])
            ctx = self._Ctx(a, "TransactGetItems", ("ProjectionExpression",))
            paths = ctx.parse(a["ProjectionExpression"], "ProjectionExpression", "projection") \
                if a.get("ProjectionExpression") else None
            ctx.finish()
            item = t.items.get(t.key_of(self._check_key(t, a["Key"])))
            rows.append({"Item": self._show(self._project(item, paths))} if item is not None else {})
        return {"Responses": rows}
