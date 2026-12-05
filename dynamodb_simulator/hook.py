"""Answer boto3 DynamoDB calls from the in-memory engine.

botocore emits `before-call` after it has validated and serialized a request; a handler that returns
(http response, parsed response) is used instead of sending the request. Everything else in botocore still runs:
parameter validation, the resource layer that converts Python values, modeled exceptions.
"""
from __future__ import annotations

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
        self.calls: list = []
        self._clients: list = []
        self._original = None

    # -- life cycle
    def start(self) -> "Simulator":
        if self._original is not None:
            return self
        original = botocore.client.BaseClient._make_api_call
        sim = self

        def make_api_call(client, operation_name, api_params):
            if client.meta.service_model.service_name == "dynamodb":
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
                client.meta.events.unregister("before-parameter-build.dynamodb", unique_id=_ID + "-params")
                client.meta.events.unregister("before-call.dynamodb", unique_id=_ID + "-call")
                client.__dict__.pop("_dynamodb_simulator", None)
        self._clients = []

    __enter__ = start

    def __exit__(self, *exc):
        self.stop()

    def _attach(self, client):
        if client.__dict__.get("_dynamodb_simulator") is self:
            return
        client.__dict__["_dynamodb_simulator"] = self
        client.meta.events.register_last("before-parameter-build.dynamodb", self._keep_params, unique_id=_ID + "-params")
        client.meta.events.register_first("before-call.dynamodb", self._answer, unique_id=_ID + "-call")
        self._clients.append(weakref.ref(client))

    # -- handlers
    @staticmethod
    def _keep_params(params, context, **kwargs):
        context["dynamodb_simulator_params"] = params

    def _answer(self, model, params, context, **kwargs):
        api = dict(context.get("dynamodb_simulator_params") or {})
        self.calls.append((model.name, api))
        request_id = uuid.uuid4().hex.upper()
        status = 200
        try:
            parsed = self.engine.call(model.name, api, {"region": context.get("client_region") or "us-east-1"})
        except DynamoError as e:
            status, parsed = e.status, {"Error": {"Code": e.code, "Message": e.message}, "message": e.message, **e.extra}
        parsed["ResponseMetadata"] = {"RequestId": request_id, "HTTPStatusCode": status, "HTTPHeaders": {},
                                      "RetryAttempts": 0}
        http = botocore.awsrequest.AWSResponse(params.get("url", ""), status, {"x-amzn-requestid": request_id}, None)
        return http, parsed
