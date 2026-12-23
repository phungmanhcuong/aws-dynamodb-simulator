"""More of DynamoDB for the engine: UpdateTable, streams, PartiQL, the legacy (non-expression) parameters, and the
hooks a test uses to make time-to-live expiry and partial batches happen."""
from __future__ import annotations

import base64
import copy
import datetime
import uuid
from typing import Optional

from . import expr, partiql
from .values import ValidationError, clean, compare, item_bytes, out, type_of

OPERATORS = ("IN", "NULL", "BETWEEN", "LT", "NOT_CONTAINS", "EQ", "GT", "NOT_NULL", "NE", "LE", "BEGINS_WITH", "GE", "CONTAINS")
COMPARE = {"EQ": "=", "NE": "<>", "LT": "<", "LE": "<=", "GT": ">", "GE": ">="}
BAD = "One or more parameter values were invalid: "
PREFIX = "1 validation error detected: "
NO_UPDATE = ("At least one of ProvisionedThroughput, BillingMode, UpdateStreamEnabled, GlobalSecondaryIndexUpdates, "
             "SSESpecification, ReplicaUpdates, MultiAccountReplicaReady, ReplicaTransitRoleArn, MultiRegionConsistency, "
             "DeletionProtectionEnabled, OnDemandThroughput, WarmThroughput or TableClass is required")


def stream_bytes(item: dict) -> int:
    """The size a stream record reports for an image: names plus values, a number as its digit pairs plus one."""
    def value(v) -> int:
        kind = type_of(v)
        x = v[kind]
        if kind == "S":
            return len(x.encode())
        if kind == "B":
            return len(x)
        if kind == "N":
            digits = len(x.replace("-", "").replace(".", "").strip("0")) or 1
            return (digits + 1) // 2 + 1
        if kind in ("BOOL", "NULL"):
            return 1
        if kind in ("SS", "BS"):
            return sum(len(i.encode()) if isinstance(i, str) else len(i) for i in x)
        if kind == "NS":
            return sum(value({"N": i}) for i in x)
        if kind == "L":
            return 3 + sum(1 + value(i) for i in x)
        return 3 + sum(len(k.encode()) + 1 + value(i) for k, i in x.items())
    return sum(len(k.encode()) + value(v) for k, v in item.items())


class Extras:
    # ------------------------------------------------------------------------------- legacy parameters
    def _legacy_conflict(self, p: dict, write: bool):
        legacy = [k for k in ("AttributeUpdates", "AttributesToGet", "Expected", "KeyConditions", "QueryFilter", "ScanFilter")
                  if p.get(k) is not None]
        modern = [k for k in ("UpdateExpression", "ConditionExpression", "KeyConditionExpression", "FilterExpression",
                              "ProjectionExpression") if p.get(k)]
        if "KeyConditions" in legacy and "KeyConditionExpression" not in modern:
            legacy.remove("KeyConditions")                   # recorded: KeyConditions goes with a FilterExpression
        if legacy and modern:
            raise self._invalid((PREFIX if write else "") + "Can not use both expression and non-expression parameters "
                                "in the same request: Non-expression parameters: {" + ", ".join(legacy)
                                + "} Expression parameters: {" + ", ".join(modern) + "}")
        seen = set()
        for name in p.get("AttributesToGet") or []:
            if name in seen:
                raise self._invalid(BAD + f"Duplicate value in attribute name: {name}")
            seen.add(name)
        if p.get("ConditionalOperator") is not None:
            filters = [p[k] for k in ("Expected", "QueryFilter", "ScanFilter") if p.get(k)]
            if not filters:
                raise self._invalid((PREFIX if write else "") + "ConditionalOperator cannot be used without Filter or Expected")
            if all(len(f) < 2 for f in filters):
                raise self._invalid((PREFIX if write else "") + "ConditionalOperator can only be used when Filter or Expected "
                                                                "has two or more elements")

    def _legacy_tree(self, conditions: dict, operator: Optional[str], where: str, write: bool = False):
        """A condition tree from Expected, KeyConditions, QueryFilter or ScanFilter."""
        parts = []
        for name, c in conditions.items():
            path = ("path", [name])
            op, values = c.get("ComparisonOperator"), c.get("AttributeValueList")
            if op is not None and "Exists" in c:
                raise self._invalid((PREFIX if write else "") + BAD + "Exists and ComparisonOperator cannot be used "
                                    f"together for Attribute: {name}")
            if op is not None and "Value" in c:
                raise self._invalid((PREFIX if write else "") + BAD + "Value and AttributeValueList cannot be used together "
                                    f"for Attribute: {name}")
            if op is None:                                   # the oldest form: Exists and Value
                if c.get("Exists") is False and "Value" in c:
                    raise self._invalid((PREFIX if write else "") + BAD + "Value cannot be used when Exists is false for "
                                        f"Attribute: {name}")
                if c.get("Exists") is False:
                    parts.append(("not", ("call", "attribute_exists", [path])))
                    continue
                if "Value" not in c:
                    raise self._invalid((PREFIX if write else "") + BAD + "Value must be provided when Exists is "
                                        f"{'true' if c.get('Exists') else 'null'} for Attribute: {name}")
                parts.append(("cmp", "=", path, ("value", clean(c["Value"]))))
                continue
            if op not in OPERATORS:
                raise self._invalid(f"Value '{op}' at '{where[0].lower() + where[1:]}.{name}.member.comparisonOperator' failed "
                                    f"to satisfy constraint: Member must satisfy enum value set: [{', '.join(OPERATORS)}]")
            given = [("value", clean(v)) for v in values or []]
            need = 0 if op in ("NULL", "NOT_NULL") else 2 if op == "BETWEEN" else None if op == "IN" else 1
            if (need is None and not given) or (need is not None and len(given) != need):
                raise self._invalid(BAD + f"Invalid number of argument(s) for the {op} ComparisonOperator")
            if op in ("IN", "BETWEEN") and len({type_of(v[1]) for v in given}) > 1:
                raise self._invalid(BAD + "AttributeValues inside AttributeValueList must be of same type")
            if op == "BETWEEN" and (compare(given[0][1], given[1][1]) or 0) > 0:
                raise self._invalid(BAD + "The BETWEEN condition was provided a range where the lower bound is greater than "
                                          "the upper bound")
            if op in COMPARE:
                parts.append(("cmp", COMPARE[op], path, given[0]))
            elif op == "NOT_NULL":
                parts.append(("call", "attribute_exists", [path]))
            elif op == "NULL":
                parts.append(("not", ("call", "attribute_exists", [path])))
            elif op == "CONTAINS":
                parts.append(("call", "contains", [path, given[0]]))
            elif op == "NOT_CONTAINS":                       # true only for an attribute that is there
                parts.append(("and", ("call", "attribute_exists", [path]), ("not", ("call", "contains", [path, given[0]]))))
            elif op == "BEGINS_WITH":
                parts.append(("call", "begins_with", [path, given[0]]))
            elif op == "IN":
                parts.append(("in", path, given))
            else:
                parts.append(("between", path, given[0], given[1]))
        tree = None
        joiner = "or" if str(operator or "AND").upper() == "OR" else "and"
        for part in parts:
            tree = part if tree is None else (joiner, tree, part)
        return tree

    def _legacy_actions(self, updates: dict) -> dict:
        actions = {"SET": [], "REMOVE": [], "ADD": [], "DELETE": []}
        for name, u in updates.items():
            action = u.get("Action", "PUT")
            if "Value" not in u:
                if action != "DELETE":
                    raise self._invalid(PREFIX + BAD + "Only DELETE action is allowed when no attribute value is specified")
                actions["REMOVE"].append([name])
                continue
            value = ("value", clean(u["Value"]))
            actions[{"PUT": "SET", "ADD": "ADD", "DELETE": "DELETE"}[action]].append(([name], value))
        return actions

    # ------------------------------------------------------------------------------- UpdateTable
    def op_UpdateTable(self, p):
        from .engine import DynamoError, Index
        changes = [k for k in ("ProvisionedThroughput", "BillingMode", "StreamSpecification", "GlobalSecondaryIndexUpdates",
                               "DeletionProtectionEnabled", "TableClass") if p.get(k) is not None]
        if not changes:
            raise self._invalid(NO_UPDATE)
        t = self._table(p["TableName"], describe=True)
        if p.get("TableClass") is not None and len(changes) > 1:
            raise self._invalid(BAD + "TableClass modification must be the only operation in the request")
        if p.get("DeletionProtectionEnabled") is not None and len(changes) > 1:
            raise self._invalid(BAD + "DeletionProtection modification must be the only operation in the request")
        updating = self._settings_update(t, p)
        if not [k for k in changes if k not in ("DeletionProtectionEnabled", "TableClass")]:
            d = self._describe(t, "ACTIVE")
            if updating:
                d["TableStatus"] = "UPDATING"
                for row in d.get("GlobalSecondaryIndexes") or []:     # indexes change class with the table
                    row["IndexStatus"] = "UPDATING"
            return {"TableDescription": d}
        now = self.clock()
        mode, thr = p.get("BillingMode"), p.get("ProvisionedThroughput")
        target = mode or t.billing
        if target == "PAY_PER_REQUEST" and thr is not None:
            raise self._invalid(BAD + ("ProvisionedThroughput cannot be specified when BillingMode is PAY_PER_REQUEST"
                                       if mode else "Neither ReadCapacityUnits nor WriteCapacityUnits can be specified "
                                                    "when BillingMode is PAY_PER_REQUEST"))
        if mode == "PROVISIONED" and thr is None:
            raise self._invalid(BAD + "ProvisionedThroughput must be specified when BillingMode is PROVISIONED")
        if thr is not None and t.billing == "PROVISIONED" and (thr["ReadCapacityUnits"], thr["WriteCapacityUnits"]) == (t.rcu, t.wcu):
            raise self._invalid("The provisioned throughput for the table will not change. The requested value equals the "
                                f"current value. Current ReadCapacityUnits provisioned for the table: {t.rcu}. Requested "
                                f"ReadCapacityUnits: {t.rcu}. Current WriteCapacityUnits provisioned for the table: {t.wcu}. "
                                f"Requested WriteCapacityUnits: {t.wcu}. Refer to the Amazon DynamoDB Developer Guide for "
                                "current limits and how to request higher limits.")
        spec = p.get("StreamSpecification")
        if spec is not None:
            if spec.get("StreamEnabled"):
                if not spec.get("StreamViewType"):
                    raise self._invalid(BAD + "If stream is being enabled then UpdateViewType is required")
                if t.stream is not None and t.stream["enabled"]:
                    raise self._invalid(f"Table already has an enabled stream: TableName: {t.name}")
            elif t.stream is None or not t.stream["enabled"]:
                raise self._invalid(f"Table has no stream to disable: TableName: {t.name}")
        updates = p.get("GlobalSecondaryIndexUpdates") or []
        given = {a["AttributeName"]: a["AttributeType"] for a in p.get("AttributeDefinitions") or []}
        if any(len(u) != 1 for u in updates):
            raise self._invalid(BAD + "One of GlobalSecondaryIndexUpdate.Create, GlobalSecondaryIndexUpdate.Update, "
                                      "GlobalSecondaryIndexUpdate.Delete must be specified, and only one")
        for u in updates:
            (verb, body), = u.items()
            name = body["IndexName"]
            if verb == "Create":
                if not p.get("AttributeDefinitions"):
                    raise self._invalid(BAD + f"AttributeDefinitions is not specified for index: {name}")
                keys = [k["AttributeName"] for k in body["KeySchema"]]
                if any(k not in given for k in keys):
                    raise self._invalid(BAD + "Some index key attributes are not defined in AttributeDefinitions. Keys: "
                                        f"[{', '.join(reversed(keys))}], AttributeDefinitions: [{', '.join(given)}]")
                if name in t.indexes:
                    raise self._invalid("Attempting to create an index which already exists")
            elif name not in t.indexes or not t.indexes[name].is_global:
                raise DynamoError("ResourceNotFoundException", f"Requested resource not found: Index {name} for table {t.name}")
            elif verb == "Update" and t.billing == "PAY_PER_REQUEST" and body.get("ProvisionedThroughput"):
                raise self._invalid(BAD + f"The only Updates for index: {name} when TableThroughputMode is PAY_PER_REQUEST can "
                                          "be to OnDemandThroughput, WarmThroughput")
        names = [body["IndexName"] for u in updates for body in u.values()]
        if len(set(names)) != len(names):
            raise self._invalid(BAD + "Only one global secondary index update per index is allowed simultaneously. Index: "
                                + next(n for n in names if names.count(n) > 1))
        # nothing was refused: apply, and answer with the table as it reads while the change is under way
        before = (t.rcu, t.wcu, t.billing)
        shown_indexes, removed = {}, []
        for u in updates:
            (verb, body), = u.items()
            name = body["IndexName"]
            if verb == "Create":
                for k in body["KeySchema"]:
                    t.attrs[k["AttributeName"]] = given[k["AttributeName"]]
                t.indexes[name] = Index(name, [(k["AttributeName"], k["KeyType"]) for k in body["KeySchema"]],
                                        copy.deepcopy(body["Projection"]), True)
                shown_indexes[name] = "CREATING"
            elif verb == "Delete":
                removed.append(t.indexes.pop(name))
                used = {n for n, _ in t.schema} | {n for ix in t.indexes.values() for n, _ in ix.schema}
                t.attrs = {n: k for n, k in t.attrs.items() if n in used}
        old_index_units = {ix.name: getattr(ix, "throughput", None) for ix in t.indexes.values() if ix.is_global}
        if thr is not None:
            t.warm = (max(getattr(t, "warm", (0, 0))[0], t.rcu), max(getattr(t, "warm", (0, 0))[1], t.wcu))
            if thr["ReadCapacityUnits"] > t.rcu or thr["WriteCapacityUnits"] > t.wcu:
                t.last_increase = now
            elif t.billing == "PROVISIONED":
                t.last_decrease = now
                t.decreases = getattr(t, "decreases", 0) + 1
            t.rcu, t.wcu = thr["ReadCapacityUnits"], thr["WriteCapacityUnits"]
            t.billing = "PROVISIONED"
        elif mode == "PAY_PER_REQUEST" and t.billing != "PAY_PER_REQUEST":
            t.billing, t.rcu, t.wcu, t.ppr_since = "PAY_PER_REQUEST", 0, 0, now
            for ix in t.indexes.values():
                if ix.is_global and getattr(ix, "throughput", None):
                    ix.decreased = now
        if spec is not None:
            if spec.get("StreamEnabled"):
                self._stream_open(t, spec["StreamViewType"])
            else:
                t.stream["enabled"] = False
        d = self._describe(t, "ACTIVE")
        d["TableStatus"] = "UPDATING"
        if before[2] == "PROVISIONED":
            if t.billing == "PROVISIONED":                    # the new throughput shows once the table is ACTIVE again
                d["ProvisionedThroughput"].update(ReadCapacityUnits=before[0], WriteCapacityUnits=before[1])
            else:
                d["BillingModeSummary"] = {"BillingMode": "PAY_PER_REQUEST"}
                d["ProvisionedThroughput"]["LastDecreaseDateTime"] = now
            d["WarmThroughput"] = {"ReadUnitsPerSecond": before[0], "WriteUnitsPerSecond": before[1], "Status": "ACTIVE"}
        for row in d.get("GlobalSecondaryIndexes") or []:
            units = old_index_units.get(row["IndexName"])
            if before[2] == "PROVISIONED" and t.billing == "PAY_PER_REQUEST" and units:
                row["IndexStatus"] = "UPDATING"           # an index changes its billing with the table
                # the switching call does not show the decrease yet; every later answer does (two recordings)
                row["ProvisionedThroughput"] = {"NumberOfDecreasesToday": 0, "ReadCapacityUnits": 0, "WriteCapacityUnits": 0}
                row["WarmThroughput"] = {"ReadUnitsPerSecond": units[0], "WriteUnitsPerSecond": units[1], "Status": "ACTIVE"}
            if shown_indexes.get(row["IndexName"]) == "CREATING":
                row.update(IndexStatus="CREATING", Backfilling=False)
                row.pop("WarmThroughput", None)
        for ix in removed:
            arn = f"{d['TableArn']}/index/{ix.name}"
            d.setdefault("GlobalSecondaryIndexes", []).append({
                "IndexName": ix.name, "IndexStatus": "DELETING", "IndexSizeBytes": 0, "ItemCount": 0, "IndexArn": arn,
                "ProvisionedThroughput": {"NumberOfDecreasesToday": 0, "ReadCapacityUnits": 0, "WriteCapacityUnits": 0}})
        return {"TableDescription": d}

    # ------------------------------------------------------------------------------- streams
    def _stream_open(self, t, view: str):
        now = self.clock()
        label = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}"
        self._sequence = getattr(self, "_sequence", 10 ** 20) + 10 ** 6
        t.stream = {"arn": f"arn:aws:dynamodb:{t.region}:{self.account}:table/{t.name}/stream/{label}", "label": label,
                    "view": view, "enabled": True, "records": [], "created": now, "table": t.name,
                    "schema": list(t.schema), "shard": f"shardId-{int(now.timestamp() * 1000):020d}-{uuid.uuid4().hex[:8]}",
                    "start": str(self._sequence)}
        self.streams[t.stream["arn"]] = t.stream

    def _emit(self, t, old: Optional[dict], new: Optional[dict], identity: Optional[dict] = None):
        """One stream record for a write, if the table has a stream and the write changed the item."""
        s = t.stream
        if s is None or not s["enabled"] or (old is None and new is None):
            return
        if old is not None and new is not None and {k: out(v) for k, v in old.items()} == {k: out(v) for k, v in new.items()}:
            return
        self._sequence = getattr(self, "_sequence", 10 ** 20) + 100
        source = new if new is not None else old
        keys = {n: source[n] for n in t.key_names()}
        body = {"ApproximateCreationDateTime": self.clock().replace(microsecond=0), "Keys": {k: out(v) for k, v in keys.items()}}
        item_bytes = stream_bytes
        size = item_bytes(keys)
        if new is not None and s["view"] in ("NEW_IMAGE", "NEW_AND_OLD_IMAGES"):
            body["NewImage"] = {k: out(v) for k, v in new.items()}
            size += item_bytes(new)
        if old is not None and s["view"] in ("OLD_IMAGE", "NEW_AND_OLD_IMAGES"):
            body["OldImage"] = {k: out(v) for k, v in old.items()}
            size += item_bytes(old)
        body.update(SequenceNumber=str(self._sequence), SizeBytes=size, StreamViewType=s["view"])
        record = {"eventID": uuid.uuid4().hex, "eventName": "INSERT" if old is None else "REMOVE" if new is None else "MODIFY",
                  "eventVersion": "1.1", "eventSource": "aws:dynamodb", "awsRegion": t.region, "dynamodb": body}
        if identity:
            record["userIdentity"] = identity
        s["records"].append(record)

    def _write(self, t, key: tuple, item: Optional[dict], identity: Optional[dict] = None):
        """Store or remove an item, and tell the table's stream."""
        old = t.items.get(key)
        if item is None:
            t.items.pop(key, None)
        else:
            t.items[key] = item
        self._emit(t, old, item, identity)

    def _stream(self, arn: str) -> dict:
        from .engine import DynamoError
        if str(arn).count(":") >= 5 and str(arn).split(":")[3] != getattr(self, "region", str(arn).split(":")[3]):
            raise self._invalid("Invalid StreamArn")         # a stream of another region (recorded)
        s = self.streams.get(arn)
        if s is None:
            raise DynamoError("ResourceNotFoundException", f"Requested resource not found: Stream: {arn} not found")
        return s

    def op_ListStreams(self, p):
        rows = [{"StreamArn": s["arn"], "TableName": s["table"], "StreamLabel": s["label"]}
                for s in self.streams.values()
                if p.get("TableName") in (None, s["table"]) and s["arn"].split(":")[3] == self.region]
        after = p.get("ExclusiveStartStreamArn")
        if after is not None:
            arns = [r["StreamArn"] for r in rows]
            if after not in arns:
                raise self._invalid("Invalid StreamArn")
            rows = rows[arns.index(after) + 1:]
        page = rows[:p.get("Limit", 100)]
        return {"Streams": page, **({"LastEvaluatedStreamArn": page[-1]["StreamArn"]} if page and len(page) < len(rows) else {})}

    def op_DescribeStream(self, p):
        s = self._stream(p["StreamArn"])
        span = {"StartingSequenceNumber": s["start"]}
        if not s["enabled"]:
            span["EndingSequenceNumber"] = str(int(s["records"][-1]["dynamodb"]["SequenceNumber"]) + 1 if s["records"]
                                               else int(s["start"]) + 1)
        return {"StreamDescription": {
            "StreamArn": s["arn"], "StreamLabel": s["label"], "StreamStatus": "ENABLED" if s["enabled"] else "DISABLED",
            "StreamViewType": s["view"], "CreationRequestDateTime": s["created"], "TableName": s["table"],
            "KeySchema": [{"AttributeName": n, "KeyType": k} for n, k in s["schema"]],
            "Shards": [] if s["shard"] == p.get("ExclusiveStartShardId") or p.get("ShardFilter") else
            [{"ShardId": s["shard"], "SequenceNumberRange": span}]}}        # the one shard has no children to filter for

    def op_GetShardIterator(self, p):
        from .engine import DynamoError
        s = self._stream(p["StreamArn"])
        if p["ShardId"] != s["shard"]:
            raise DynamoError("ResourceNotFoundException", "Requested resource not found: Shard does not exist")
        kind = p["ShardIteratorType"]
        numbers = [r["dynamodb"]["SequenceNumber"] for r in s["records"]]
        if kind in ("AT_SEQUENCE_NUMBER", "AFTER_SEQUENCE_NUMBER"):
            if p.get("SequenceNumber") is None:
                raise self._invalid(BAD + "SequenceNumber cannot be null")
            wanted = int(p["SequenceNumber"])
            at = sum(1 for n in numbers if int(n) < wanted + (1 if kind == "AFTER_SEQUENCE_NUMBER" else 0))
        else:
            at = 0 if kind == "TRIM_HORIZON" else len(numbers)
        return {"ShardIterator": self._iterator(s, at)}

    @staticmethod
    def _iterator(s: dict, at: int) -> str:
        raw = f"{s['arn']}|{s['shard']}|{at}|{uuid.uuid4().hex}"
        return s["arn"] + "|1|" + base64.urlsafe_b64encode(raw.encode()).decode()

    def op_GetRecords(self, p):
        try:
            arn, _, blob = p["ShardIterator"].split("|", 2)
            _, shard, at, _ = base64.urlsafe_b64decode(blob.encode()).decode().rsplit("|", 3)
            s = self.streams[arn]
        except (ValueError, KeyError):
            raise self._invalid("Invalid ShardIterator") from None
        limit = p.get("Limit", 1000)
        rows = s["records"][int(at):int(at) + limit]
        result = {"Records": copy.deepcopy(rows)}
        if s["enabled"] or int(at) + len(rows) < len(s["records"]):
            result["NextShardIterator"] = self._iterator(s, int(at) + len(rows))
        return result

    # ------------------------------------------------------------------------------- test hooks
    def expire_items(self, now: Optional[datetime.datetime] = None) -> int:
        """Delete the items whose time-to-live attribute is in the past, as the service does in the background.
        Returns how many were deleted. Their stream records carry the service's userIdentity."""
        now = now or self.clock()
        limit, deleted = now.timestamp(), 0
        for t in [t for tables in self.regions.values() for t in tables.values()]:
            if not t.ttl:
                continue
            for key, item in list(t.items.items()):
                v = item.get(t.ttl)
                if v is None or type_of(v) != "N":
                    continue
                when = float(v["N"])
                if when <= limit and when > limit - 5 * 365 * 86400:     # older than five years is left alone
                    self._write(t, key, None, {"type": "Service", "principalId": "dynamodb.amazonaws.com"})
                    deleted += 1
        return deleted

    # ------------------------------------------------------------------------------- PartiQL
    def _statement(self, text: str, parameters):
        try:
            st = partiql.parse(text, parameters)
        except partiql.Bad as e:
            raise self._invalid(str(e)) from None
        return st

    def _partiql_key(self, t, st) -> tuple:
        """(key tuple, the rest of the WHERE) of a statement that must name one item."""
        found, rest = partiql.key_equalities(st.where, t.key_names())
        if set(found) != set(t.key_names()):
            raise self._invalid("Where clause does not contain a mandatory equality on all key attributes")
        return t.key_of(self._check_key(t, {n: out(v) for n, v in found.items()})), rest

    def _partiql_rows(self, t, st) -> list:
        ix = None
        if st.index is not None:
            if st.index not in t.indexes:
                raise self._invalid("The table does not have the specified index")
            ix = t.indexes[st.index]
        if st.order_by is not None and st.order_by not in [n for n, _ in (ix.schema if ix is not None else t.schema)]:
            raise self._invalid(f"Attribute {st.order_by} in ORDER BY clause must be part of the primary key")
        schema = ix.schema if ix is not None else t.schema
        names = [n for n, _ in schema] + [n for n in t.key_names() if n not in dict(schema)]
        from .engine import order_key
        rows = [r for r in self._candidates(t, ix) if st.where is None or expr.evaluate(st.where, r)]
        rows.sort(key=lambda r: tuple(order_key(r[n]) for n in names))
        hash_name = schema[0][0]
        listed = partiql.key_in(st.where, hash_name)
        if listed and len(listed) > 1 and st.order_by is not None and st.order_by != hash_name:
            raise self._invalid("Must have hash key in ORDER BY clause when more than one hash key condition specified in "
                                "WHERE clause.")
        if listed:                                           # pk IN [...]: one partition after the other, as written
            position = {repr(out(v)): i for i, v in enumerate(listed)}
            rows.sort(key=lambda r: position.get(repr(out(r[hash_name])), len(position)))
        if st.descending:
            rows.reverse()
        if ix is not None:                                   # an index returns what it projects
            rows = [self._shape(t, ix, r, "ALL_PROJECTED_ATTRIBUTES", None) for r in rows]
        return rows

    def _partiql_show(self, item: dict, st) -> dict:
        """The projected attributes; a nested path comes back under its own text, such as "l[0]"."""
        if st.projection is None:
            return self._show(item)
        result = {}
        for path in st.projection:
            value = expr.get_path(item, path)
            if value is None:
                continue
            name = str(path[0]) + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path[1:])
            result[name] = out(value)
        return result

    def _partiql_write(self, st, staged: Optional[list] = None, asked: Optional[dict] = None):
        """Run INSERT, UPDATE or DELETE. With `staged` the change is only planned: (table, key, item) is appended.
        `asked` is the statement's own request: it may want the item back when the condition fails."""
        from .engine import DynamoError
        t = self._table(st.table)
        old = None
        if st.kind == "insert":
            for n in t.key_names():
                if n not in st.item:
                    raise self._invalid(f"Key attribute should be present in the item: Key {n}")
                if type_of(st.item[n]) != t.attrs[n]:
                    raise self._invalid(f"Key attribute's data type should match its data type in table's schema: Key {n}")
            item = self._check_item(t, {k: out(v) for k, v in st.item.items()})
            key = t.key_of(item)
            if key in t.items:
                raise DynamoError("DuplicateItemException", "Duplicate primary key exists in table")
            shown = []
        else:
            key, rest = self._partiql_key(t, st)
            old = t.items.get(key)
            wanted = (asked or {}).get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old is not None
            failed = DynamoError("ConditionalCheckFailedException", "The conditional request failed",
                                 **({"Item": self._show(old)} if wanted else {}))
            if st.kind == "delete":
                if old is not None and rest is not None and not expr.evaluate(rest, old):
                    raise failed
                item = None
                shown = [old] if old is not None and st.returning == ("ALL", "OLD") else []
            else:
                if old is None or (rest is not None and not expr.evaluate(rest, old)):
                    raise failed
                new, touched = self._apply_update(t, old, st.actions)
                item = self._check_item(t, new, updating=True)
                shown = []
                if st.returning:
                    source = old if st.returning[1] == "OLD" else item
                    picked = source if st.returning[0] == "ALL" else self._project(source, touched)
                    shown = [picked] if picked else []
        if staged is not None:
            staged.append((t, key, item))
        else:
            self._write(t, key, item)
        units = float(max(1, -(-item_bytes(item if item is not None else old or {}) // 1024)))
        return t, key, [self._show(x) for x in shown], units

    def op_ExecuteStatement(self, p):
        st = self._statement(p["Statement"], p.get("Parameters"))
        if st.kind == "exists":
            raise self._invalid("EXISTS is supported only in ExecuteTransaction")
        t = self._table(st.table)
        ix = t.indexes.get(st.index) if st.index else None
        if ix is not None and (sum(k == "HASH" for _, k in ix.schema) > 1 or sum(k == "RANGE" for _, k in ix.schema) > 1):
            raise self._invalid("PartiQL statements cannot be executed on tables with multi-attribute HASH keys or "
                                "multi-attribute RANGE keys.")
        if st.kind != "select":
            table, key, shown, units = self._partiql_write(st, asked=p)
            return {"Items": shown, **self._capacity(p, table.name, units)}
        rows = self._partiql_rows(t, st)
        start = 0
        if p.get("NextToken"):
            try:
                start = int(base64.urlsafe_b64decode(p["NextToken"].encode()).decode().split(":")[1])
            except (ValueError, IndexError):
                raise self._invalid("Invalid NextToken") from None
        limit = p.get("Limit")
        page = rows[start:start + limit] if limit else rows[start:]
        result = {"Items": [self._partiql_show(r, st) for r in page]}
        more = bool(limit) and start + len(page) < len(rows)
        # a full page that ends at the last item: real DynamoDB gave a key on a first page and none on a continued one
        at_end = bool(limit) and len(page) == limit and not more and (
            self.page_end_key == "always" or (self.page_end_key == "auto" and start == 0))
        if more or at_end:
            result["LastEvaluatedKey"] = {n: out(page[-1][n]) for n in t.key_names()}
            result["NextToken"] = base64.urlsafe_b64encode(f"next:{start + len(page)}:{uuid.uuid4().hex}".encode()).decode()
        size = sum(item_bytes(r) for r in page)
        result.update(self._capacity(p, t.name, max(0.5, -(-size // 4096) * (1.0 if p.get("ConsistentRead") else 0.5))))
        return result

    def op_BatchExecuteStatement(self, p):
        from .engine import DynamoError
        if len(p["Statements"]) > 25:
            raise self._invalid(PREFIX + "Value at 'statements' failed to satisfy constraint: Member must have length less "
                                         "than or equal to 25")
        parsed = [self._statement(s["Statement"], s.get("Parameters")) for s in p["Statements"]]
        if any(st.kind == "select" for st in parsed) and any(st.kind != "select" for st in parsed) \
                and all(st.table in self.tables for st in parsed):
            raise self._invalid("Read and write requests together in the same batch is not supported.")
        seen = set()
        for st in parsed:
            t = self.tables.get(st.table)
            if t is None:
                continue
            if st.kind == "insert":
                key = repr(sorted((n, repr(out(st.item[n]))) for n in t.key_names() if n in st.item))
            else:
                found, _ = partiql.key_equalities(st.where, t.key_names())
                if set(found) != set(t.key_names()):
                    continue
                key = repr(sorted((n, repr(out(v))) for n, v in found.items()))
            if (st.table, key) in seen:
                raise self._invalid("Provided list of item keys contains duplicates")
            seen.add((st.table, key))
        responses, used = [], {}
        for st, asked in zip(parsed, p["Statements"]):
            row = {"TableName": st.table}
            try:
                if st.kind == "select":
                    t = self._table(st.table)
                    found, rest = partiql.key_equalities(st.where, t.key_names())
                    if set(found) != set(t.key_names()):
                        raise ValidationError("Select statements within BatchExecuteStatement must specify the primary key "
                                              "in the where clause.")
                    key = t.key_of(self._check_key(t, {n: out(v) for n, v in found.items()}))
                    item = t.items.get(key)
                    if item is not None and (rest is None or expr.evaluate(rest, item)):
                        row["Item"] = self._partiql_show(item, st)
                    units = max(1, -(-item_bytes(item or {}) // 4096)) * (1.0 if asked.get("ConsistentRead") else 0.5)
                else:
                    _, _, shown, units = self._partiql_write(st, asked=asked)
                    if shown:
                        row["Item"] = shown[0]
                used[st.table] = used.get(st.table, 0.0) + units
            except DynamoError as e:
                code = e.code.replace("Exception", "") if e.code != "ValidationException" else "ValidationError"
                row = {"Error": {"Code": code, "Message": e.message, **e.extra}}
                if code not in ("ValidationError", "ResourceNotFound"):   # those name no table
                    row["TableName"] = st.table
            except ValidationError as e:
                row = {"Error": {"Code": "ValidationError", "Message": str(e)}}
            responses.append(row)
        return {"Responses": responses, **self._capacities(p, used)}

    def _capacities(self, p: dict, used: dict, kind: Optional[str] = None) -> dict:
        """ConsumedCapacity of a request over several tables; a transaction names its kind of units as well."""
        rows = [self._capacity(p, table, units).get("ConsumedCapacity") for table, units in used.items()]
        for row in rows:
            if row and kind:
                row[kind] = row["CapacityUnits"]
        return {"ConsumedCapacity": rows} if any(rows) else {}

    def op_ExecuteTransaction(self, p):
        from .engine import DynamoError
        token = p.get("ClientRequestToken")
        if token is not None and len(token) > 36:
            raise self._invalid(f"{PREFIX}Value '{token}' at 'clientRequestToken' failed to satisfy constraint: Member must "
                                "have length less than or equal to 36")
        body = repr(p["TransactStatements"])
        if token is not None and token in self.tokens:           # the same request again changes nothing
            if self.tokens[token] != body:
                raise DynamoError("IdempotentParameterMismatchException", "Specified idempotent token was used with "
                                  "different request parameters within the idempotency window")
            return {"Responses": []}
        parsed = [self._statement(s["Statement"], s.get("Parameters")) for s in p["TransactStatements"]]
        for n, st in enumerate(parsed):
            if st.returning is not None:
                raise self._invalid(f"Validation failed in TransactStatements[{n}]: RETURNING clause is not supported in "
                                    "ExecuteTransaction.")
        missing = [st.table not in self.tables for st in parsed]
        if any(missing):
            reasons = ["ResourceNotFound" if m else "None" for m in missing]
            raise DynamoError("TransactionCanceledException", "Transaction cancelled, please refer cancellation reasons for "
                              f"specific reasons [{', '.join(reasons)}]",
                              CancellationReasons=[{"Code": r} | ({"Message": "Requested resource not found"}
                                                                  if r != "None" else {}) for r in reasons])
        if len(parsed) > 100:
            raise self._invalid(PREFIX + "Value at 'transactStatements' failed to satisfy constraint: Member must have "
                                         "length less than or equal to 100")
        reasons, details, staged, answers, used = [], [], [], [], {}
        reading = all(st.kind == "select" for st in parsed)
        if not reading and any(st.kind == "select" for st in parsed):
            raise self._invalid("ExecuteTransaction API does not support both read and write operations in the same request.")
        seen = set()
        for n, st in enumerate(parsed):
            t = self._table(st.table)
            if st.kind == "insert":
                ident = repr(sorted((k, repr(out(st.item[k]))) for k in t.key_names() if k in st.item))
            else:
                found, rest = partiql.key_equalities(st.where, t.key_names())
                if set(found) != set(t.key_names()):
                    if st.kind == "select":
                        raise self._invalid(f"Validation failed in TransactStatements[{n}]: Select statements within "
                                            "ExecuteTransaction must specify the primary key in the where clause.")
                    if st.kind == "exists":
                        raise self._invalid(f"Validation failed in TransactStatements[{n}]: EXISTS() must contain a single "
                                            "item read with additional condition")
                    raise self._invalid("Where clause does not contain a mandatory equality on all key attributes")
                if st.kind == "exists" and rest is None:
                    raise self._invalid(f"Validation failed in TransactStatements[{n}]: EXISTS() must contain a single item "
                                        "read with additional condition")
                ident = repr(sorted((k, repr(out(v))) for k, v in found.items()))
            if (st.table, ident) in seen:
                raise self._invalid("Transaction request cannot include multiple operations on one item")
            seen.add((st.table, ident))
        for st, asked in zip(parsed, p["TransactStatements"]):
            t = self._table(st.table)
            try:
                if st.kind in ("select", "exists"):
                    key, rest = self._partiql_key(t, st)
                    item = t.items.get(key)
                    matched = item is not None and (rest is None or expr.evaluate(rest, item))
                    if st.kind == "exists" and not matched:
                        raise DynamoError("ConditionalCheckFailedException", "The conditional request failed")
                    answers.append({"Item": self._partiql_show(item, st)} if matched else {})
                    units = float(max(1, -(-item_bytes(item or {}) // 4096)))
                else:
                    units = self._partiql_write(st, staged, asked)[3]
                used[st.table] = used.get(st.table, 0.0) + 2 * units           # a transaction costs twice
                reasons.append("None")
                details.append({})
            except DynamoError as e:
                details.append({"Message": e.message, **e.extra})
                if e.code == "ConditionalCheckFailedException":
                    reasons.append("ConditionalCheckFailed")
                elif e.code == "DuplicateItemException":
                    reasons.append("DuplicateItem")
                else:
                    raise
        if any(r != "None" for r in reasons):
            raise DynamoError("TransactionCanceledException", "Transaction cancelled, please refer cancellation reasons for "
                              f"specific reasons [{', '.join(reasons)}]",
                              CancellationReasons=[{"Code": r, **more} for r, more in zip(reasons, details)])
        for t, key, item in staged:
            self._write(t, key, item)
        if token is not None:
            self.tokens[token] = body
        return {"Responses": answers if reading else [],
                **self._capacities(p, used, "ReadCapacityUnits" if reading else "WriteCapacityUnits")}
