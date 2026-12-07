"""Table settings added in 0.3.0, as recorded on real DynamoDB (2026-12-07, features_0_3.json): tags, deletion
protection, table class, point-in-time recovery settings."""
from __future__ import annotations

import datetime

CLASSES = ("STANDARD", "STANDARD_INFREQUENT_ACCESS")


def _err(code: str, message: str):
    from .engine import DynamoError
    return DynamoError(code, message)


def _invalid(message: str):
    return _err("ValidationException", message)


class TableSettings:
    # ------------------------------------------------------------------------------------------------ tags
    def _tagged_table(self, arn: str):
        rest = str(arn).split(":table/", 1)[-1] if ":table/" in str(arn) else ""
        if "/" in rest and not rest.split("/", 1)[1].startswith("stream/"):
            raise _invalid("One or more parameter values were invalid: Invalid resource arn provided, only table or "
                           f"stream is accepted. Provided resource arn: {arn}")
        name = rest.split("/")[0] if rest else None
        region = str(arn).split(":")[3] if str(arn).count(":") >= 5 else None
        if region and region != self.region:
            raise _invalid(f"Invalid TableArn: Invalid ResourceArn provided as input {arn}")
        t = self.regions.get(region, {}).get(name) if name else None
        if t is None:
            raise _err("ResourceNotFoundException", f"Requested resource not found: ResourceArn: {arn} not found")
        return t

    @staticmethod
    def _check_tags(tags: list):
        if not tags:
            raise _invalid("Atleast one Tag needs to be provided as Input.")
        keys = [x["Key"] for x in tags]
        for k in keys:
            if k.lower().startswith("aws:"):
                raise _invalid(f"Tag Key cannot be prefixed with aws:, Key: {k}")
        dup = next((k for i, k in enumerate(keys) if k in keys[:i]), None)
        if dup is not None:
            raise _invalid(f"Duplicate Tag Keys provided as input: Duplicate Tag Key found {dup}")
        import re
        allowed = re.compile(r"[\w .:/=+\-@]*")              # letters, digits, spaces and _ . : / = + - @ (recorded)
        for x in tags:                                         # recorded limits: key 1-128, value 0-256
            if not 1 <= len(x["Key"]) <= 128 or not allowed.fullmatch(x["Key"]):
                raise _invalid(f"The Tag Key provided is invalid, Key: {x['Key']}")
            if len(x.get("Value", "")) > 256 or not allowed.fullmatch(x.get("Value", "")):
                raise _invalid(f"The Tag Value provided is invalid, Value: {x['Value']}")

    @staticmethod
    def _merge_tags(old: list, new: list) -> list:
        """Keys not there before come first, then the earlier keys in their order (as listed by real DynamoDB)."""
        given = {x["Key"]: x["Value"] for x in new}
        fresh = [{"Key": k, "Value": v} for k, v in given.items() if k not in {x["Key"] for x in old}]
        return fresh + [{"Key": x["Key"], "Value": given.get(x["Key"], x["Value"])} for x in old]

    def op_TagResource(self, p):
        t = self._tagged_table(p["ResourceArn"])
        self._check_tags(p.get("Tags") or [])
        merged = self._merge_tags(t.__dict__.get("_tags") or [], p["Tags"])
        if len(merged) > 50:
            raise _invalid("Number of Tags exceed the current limit for the provided ResourceArn")
        t.__dict__["_tags"] = merged
        return {}

    def op_UntagResource(self, p):
        t = self._tagged_table(p["ResourceArn"])
        if not p.get("TagKeys"):
            raise _invalid("Atleast one Tag Key needs to be provided as Input.")
        dup = next((k for i, k in enumerate(p["TagKeys"]) if k in p["TagKeys"][:i]), None)
        if dup is not None:
            raise _invalid(f"Duplicate Tag Keys provided as input: Duplicate Tag Key found, Key: {dup}")
        for k in p["TagKeys"]:
            if k.lower().startswith("aws:"):
                raise _invalid(f"Tag Key cannot be prefixed with aws:, Key: {k}")
        t.__dict__["_tags"] = [x for x in t.__dict__.get("_tags") or [] if x["Key"] not in p["TagKeys"]]
        return {}

    def op_ListTagsOfResource(self, p):
        t = self._tagged_table(p["ResourceArn"])
        return {"Tags": [dict(x) for x in t.__dict__.get("_tags") or []]}        # an empty list too (recorded)

    # -------------------------------------------------------------------------------- point-in-time recovery
    def _backups_table(self, name: str):
        t = self.tables.get(name)
        if t is None:
            raise _err("TableNotFoundException", f"Table not found: {name}")
        return t

    def _backups(self, t) -> dict:
        pitr = t.__dict__.get("_pitr")
        d = {"PointInTimeRecoveryStatus": "DISABLED"}
        if pitr:
            now = self.clock()
            d = {"PointInTimeRecoveryStatus": "ENABLED", "RecoveryPeriodInDays": pitr["days"],
                 "EarliestRestorableDateTime": max(pitr["since"], now - datetime.timedelta(days=pitr["days"])),
                 "LatestRestorableDateTime": max(now - datetime.timedelta(minutes=5), pitr["since"])}
        return {"ContinuousBackupsDescription": {"ContinuousBackupsStatus": "ENABLED",
                                                 "PointInTimeRecoveryDescription": d}}

    def op_DescribeContinuousBackups(self, p):
        return self._backups(self._backups_table(p["TableName"]))

    def op_UpdateContinuousBackups(self, p):
        spec = p["PointInTimeRecoverySpecification"]
        days = spec.get("RecoveryPeriodInDays")
        if days is not None and not spec["PointInTimeRecoveryEnabled"]:
            raise _invalid("Invalid Request: Cannot specify RecoveryPeriodInDays when disabling point-in-time recovery.")
        if days is not None and days > 35:
            raise _invalid(f"1 validation error detected: Value '{days}' at 'pointInTimeRecoverySpecification."
                           "recoveryPeriodInDays' failed to satisfy constraint: Member must have value less than or "
                           "equal to 35")
        t = self._backups_table(p["TableName"])
        if spec["PointInTimeRecoveryEnabled"]:
            old = t.__dict__.get("_pitr") or {"since": self.clock()}
            # without a period, the one set before is kept, also after recovery was turned off (recorded)
            t.__dict__["_pitr"] = {"since": old["since"], "days": days or t.__dict__.get("_pitr_days") or 35}
            t.__dict__["_pitr_days"] = t.__dict__["_pitr"]["days"]
        else:
            t.__dict__["_pitr"] = None
        return self._backups(t)

    # --------------------------------------------------------------------- protection and class, in describe
    def _settings_in(self, t, d: dict):
        cls = t.__dict__.get("_class")
        if cls:
            summary = {"TableClass": cls[0]}
            if cls[1] is not None:
                summary["LastUpdateDateTime"] = cls[1]
            d["TableClassSummary"] = summary
        d["DeletionProtectionEnabled"] = bool(t.__dict__.get("_protect"))
        return d

    def _settle_class(self, t):
        pending = t.__dict__.pop("_class_pending", None)
        if pending is not None:
            t.__dict__["_class"] = (pending, self.clock())

    def _settings_update(self, t, p: dict) -> bool:
        """Apply DeletionProtectionEnabled and TableClass; True when the table reads UPDATING in the answer."""
        cls = p.get("TableClass")
        if cls is not None and cls not in CLASSES:
            raise _invalid("Invalid table-class parameter provided. Please try again with a valid table-class value: "
                           "[STANDARD, STANDARD_INFREQUENT_ACCESS].")
        if p.get("DeletionProtectionEnabled") is not None:
            t.__dict__["_protect"] = bool(p["DeletionProtectionEnabled"])
        if cls is not None:
            now = self.clock()
            recent = [w for w in t.__dict__.get("_class_switches", []) if (now - w).total_seconds() < 30 * 86400]
            if len(recent) >= 2:                          # recorded
                from .engine import DynamoError
                raise DynamoError("LimitExceededException", "Subscriber limit exceeded: Updates to TableClass are "
                                  "limited to 2 times in 30 day(s).")
            t.__dict__["_class_switches"] = recent + [now]
            t.__dict__["_class_pending"] = cls            # the answer still shows the old class, UPDATING
            return True
        return False
