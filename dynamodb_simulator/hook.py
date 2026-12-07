"""Answer boto3 DynamoDB calls from the in-memory engine.

botocore emits `before-call` after it has validated and serialized a request; a handler that returns
(http response, parsed response) is used instead of sending the request. Everything else in botocore still runs:
parameter validation, the resource layer that converts Python values, modeled exceptions.
"""
from __future__ import annotations

import threading
import uuid
import weakref

import botocore.awsrequest
import botocore.client

from .engine import DynamoError, Engine

_ID = "aws-dynamodb-simulator"


class Simulator:
    """In-memory DynamoDB for every boto3 / botocore DynamoDB client in the process.

        with Simulator() as sim:
            boto3.client("dynamodb").list_tables()
    """

    def __init__(self, clock=None, page_end_key: str = "auto"):
        if page_end_key not in ("auto", "always", "never"):
            raise ValueError("page_end_key must be 'auto', 'always' or 'never'")
        self.engine = Engine(clock=clock)
        self.engine.page_end_key = page_end_key
        self.clock = self.engine.clock       # a Clock (advance(seconds)), or the function you gave
        self.calls: list = []
        self._faults: list = []
        self._clients: list = []
        self._original = None

    # -- life cycle
    def start(self) -> "Simulator":
        if self._original is not None:
            return self
        original = botocore.client.BaseClient._make_api_call
        sim = self

        def make_api_call(client, operation_name, api_params):
            if client.meta.service_model.service_name in ("dynamodb", "dynamodbstreams"):
                sim._attach(client)
            return original(client, operation_name, api_params)

        self._original = original
        botocore.client.BaseClient._make_api_call = make_api_call
        return self

    def stop(self):
        if self._original is None:
            return
        botocore.client.BaseClient._make_api_call = self._original
        self._original = None
        for ref in self._clients:
            client = ref()
            if client is not None:
                service = client.meta.service_model.service_id.hyphenize()
                client.meta.events.unregister(f"before-parameter-build.{service}", unique_id=_ID + "-params")
                client.meta.events.unregister(f"before-call.{service}", unique_id=_ID + "-call")
                client.__dict__.pop("_dynamodb_simulator", None)
        self._clients = []

    # -- what a test can make happen
    def fail_next(self, operation: str = "*", code: str = "ProvisionedThroughputExceededException",
                  message: str = "The level of configured provisioned throughput for the table was exceeded. Consider "
                                 "increasing your provisioning level with the UpdateTable API.", status: int = 400,
                  times: int = 1):
        """Make the next call (of this operation, or any with "*") fail with this error, to test retries."""
        self._faults += [(operation, DynamoError(code, message, status))] * times

    def unprocessed_next(self, count: int, operation: str = "BatchWriteItem"):
        """Leave the last `count` requests of the next BatchWriteItem in UnprocessedItems, or with
        operation="BatchGetItem" the last `count` keys of the next BatchGetItem in UnprocessedKeys."""
        if operation == "BatchGetItem":
            self.engine.unprocessed_get = count
        elif operation == "BatchWriteItem":
            self.engine.unprocessed = count
        else:
            raise ValueError("operation must be 'BatchWriteItem' or 'BatchGetItem'")

    def reset(self):
        """Drop every table, item, stream and recorded call; keep the clock and page_end_key."""
        keep = self.engine.page_end_key
        self.engine = Engine(clock=self.engine.clock)
        self.engine.page_end_key = keep
        self.calls.clear()
        self._faults.clear()

    def items(self, table: str, region: "str | None" = None) -> list:
        """The items of a table as plain Python values (str, Decimal, bytes, set, list, dict), in key order, read
        without a call (no capacity, nothing recorded). KeyError if there is no such table."""
        from boto3.dynamodb.types import TypeDeserializer
        found = self.engine.regions.get(region, {}).get(table) if region else next(
            (ts[table] for ts in self.engine.regions.values() if table in ts), None)
        if found is None:
            raise KeyError(f"no table named {table!r}" + (f" in {region}" if region else ""))
        d = TypeDeserializer()
        return [{k: d.deserialize(v) for k, v in self.engine._show(item).items()}
                for _, item in sorted(found.items.items(), key=lambda kv: kv[0])]

    def expire_items(self, now=None) -> int:
        """Delete items whose time-to-live attribute has passed, as the service does in the background. With a stream,
        each deletion is a REMOVE record with the service's userIdentity. Returns the number of items deleted."""
        return self.engine.expire_items(now)

    __enter__ = start

    def __exit__(self, *exc):
        self.stop()

    def _attach(self, client):
        if client.__dict__.get("_dynamodb_simulator") is self:
            return
        client.__dict__["_dynamodb_simulator"] = self
        service = client.meta.service_model.service_id.hyphenize()
        client.meta.events.register_last(f"before-parameter-build.{service}", self._keep_params, unique_id=_ID + "-params")
        client.meta.events.register_first(f"before-call.{service}", self._answer, unique_id=_ID + "-call")
        self._clients.append(weakref.ref(client))

    # -- handlers
    @staticmethod
    def _keep_params(params, context, **kwargs):
        context["dynamodb_simulator_params"] = params

    def _answer(self, model, params, context, **kwargs):
        lock = self.__dict__.setdefault("_lock", threading.RLock())     # one call at a time: the engine keeps the region
        with lock:
            return self._answer_locked(model, params, context)

    def _answer_locked(self, model, params, context):
        api = dict(context.get("dynamodb_simulator_params") or {})
        self.calls.append((model.name, api))
        request_id = uuid.uuid4().hex.upper()
        status = 200
        try:
            for n, (operation, error) in enumerate(self._faults):
                if operation in (model.name, "*"):
                    del self._faults[n]
                    raise error
            parsed = self.engine.call(model.name, api, {"region": context.get("client_region") or "us-east-1"})
        except DynamoError as e:
            status, parsed = e.status, {"Error": {"Code": e.code, "Message": e.message}, "message": e.message, **e.extra}
        parsed["ResponseMetadata"] = {"RequestId": request_id, "HTTPStatusCode": status, "HTTPHeaders": {},
                                      "RetryAttempts": 0}
        http = botocore.awsrequest.AWSResponse(params.get("url", ""), status, {"x-amzn-requestid": request_id}, None)
        return http, parsed
