"""The simulator as code uses it: clients, the resource layer with Python values, paginators, exceptions.

Written as stories (mockkit): Given / When / Then."""
from decimal import Decimal

import boto3
import botocore.exceptions
import pytest
from mockkit.story import feature

from dynamodb_simulator import NotSimulated, Simulator

pytestmark = feature("Using boto3 with the simulator")

KW = dict(region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x")   # the ddb fixture's region
TABLE = dict(TableName="orders", BillingMode="PAY_PER_REQUEST",
             AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "N"}],
             KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])


def order(n, customer="c"):
    return {"pk": {"S": customer}, "sk": {"N": str(n)}}


def test_resource_layer_round_trips_python_values(story, ddb):
    """Code that uses boto3's Table object works with Decimals, sets, lists and dicts."""
    story.given("a table, used through boto3.resource")
    ddb.create_table(**TABLE)
    table = boto3.resource("dynamodb", **KW).Table("orders")
    key = {"pk": "c1", "sk": 1}
    with story.when("an item is written, read, and its amount raised by 1"):
        table.put_item(Item={**key, "amount": Decimal("19.90"), "tags": {"a", "b"}, "lines": [{"sku": "k", "qty": 2}]})
        item = table.get_item(Key=key)["Item"]
        table.update_item(Key=key, UpdateExpression="SET amount = amount + :d", ExpressionAttributeValues={":d": 1})
        after = table.get_item(Key=key)["Item"]
    with story.then("the values come back as Python values"):
        assert item["amount"] == Decimal("19.9") and item["tags"] == {"a", "b"} and item["lines"][0]["qty"] == 2
    with story.then("the amount is 20.9"):
        assert after["amount"] == Decimal("20.9")


def test_paginator_and_waiter(story, ddb):
    """boto3's waiters and paginators work unchanged."""
    story.given("a table that a waiter found ready, with seven orders of one customer")
    ddb.create_table(**TABLE)
    ddb.get_waiter("table_exists").wait(TableName="orders", WaiterConfig={"Delay": 0, "MaxAttempts": 2})
    for i in range(7):
        ddb.put_item(TableName="orders", Item=order(i))
    with story.when("they are queried in pages of three") as pages:
        pages.value = list(ddb.get_paginator("query").paginate(
            TableName="orders", KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": {"S": "c"}},
            PaginationConfig={"PageSize": 3}))
    with story.then("the pages hold 3, 3 and 1"):
        assert [p["Count"] for p in pages.value] == [3, 3, 1]


@pytest.mark.parametrize("name,call", [
    ("ResourceNotFoundException", lambda ddb: ddb.describe_table(TableName="missing")),
    ("ResourceInUseException", lambda ddb: ddb.create_table(**TABLE)),
    ("ConditionalCheckFailedException", lambda ddb: ddb.put_item(TableName="orders", Item=order(1),
                                                                 ConditionExpression="attribute_not_exists(pk)"))])
def test_modeled_exceptions(story, ddb, name, call):
    """`except client.exceptions.X` catches what it catches with real DynamoDB."""
    story.given("a table with one order")
    ddb.create_table(**TABLE)
    ddb.put_item(TableName="orders", Item=order(1))
    with story.when(f"a request that must end in {name} is sent") as sent:
        call(ddb)
    with story.then("exactly that exception class is raised"):
        assert sent.raised(getattr(ddb.exceptions, name))


def test_an_incomplete_key_is_a_validation_error(story, ddb):
    """A mistake in a request gives DynamoDB's error code, not a Python exception."""
    story.given("a table whose key is pk and sk")
    ddb.create_table(**TABLE)
    with story.when("an item without sk is written") as write:
        ddb.put_item(TableName="orders", Item={"pk": {"S": "c"}})
    with story.then("it is a ClientError with the code ValidationException"):
        assert write.raised(botocore.exceptions.ClientError, match="ValidationException")


def test_two_simulators_do_not_share_state(story):
    """Each test starts empty."""
    story.given("a simulator in which a table was made, now stopped")
    client = boto3.client("dynamodb", **KW)
    with Simulator():
        client.create_table(**TABLE)
    with story.when("the same client lists the tables of a second simulator") as listed:
        with Simulator():
            listed.value = client.list_tables()["TableNames"]
    with story.then("there are none"):
        assert listed.value == []


@pytest.mark.parametrize("operation", ["DescribeLimits", "ListBackups"])
def test_outside_the_scope_says_so(story, ddb, operation):
    """An operation that is not simulated is an error that names it, never a made-up answer."""
    story.given("a client")
    call = {"DescribeLimits": ddb.describe_limits, "ListBackups": ddb.list_backups}[operation]
    with story.when(f"{operation} is called") as called:
        call()
    with story.then("NotSimulated is raised with the name of the operation"):
        assert called.raised(NotSimulated, match=operation)


@pytest.mark.parametrize("operation,extra", [
    ("create_table", {"ResourcePolicy": "{}"}),
    ("update_table", {"ReplicaUpdates": [{"Create": {"RegionName": "eu-west-1"}}]}),
    ("update_table", {"OnDemandThroughput": {"MaxReadRequestUnits": 5}})], ids=["resource policy", "replicas", "on-demand limits"])
def test_an_option_outside_the_scope_says_so(story, ddb, operation, extra):
    """An option with an effect the simulator does not have is refused, not ignored."""
    story.given("a table")
    ddb.create_table(**TABLE)
    base = {**TABLE, "TableName": "more"} if operation == "create_table" else {"TableName": "orders"}
    with story.when(f"{operation} is called with {next(iter(extra))}") as called:
        getattr(ddb, operation)(**base, **extra)
    with story.then("NotSimulated is raised with the name of the option"):
        assert called.raised(NotSimulated, match=next(iter(extra)))


@pytest.mark.parametrize("where,call", [
    ("returnConsumedCapacity", lambda ddb: ddb.scan(TableName="orders", ReturnConsumedCapacity="Total")),
    ("select", lambda ddb: ddb.scan(TableName="orders", Select="Count")),
    ("billingMode", lambda ddb: ddb.create_table(**{**TABLE, "TableName": "t2", "BillingMode": "ON_DEMAND"})),
    ("attributeUpdates.n.member.action", lambda ddb: ddb.update_item(
        TableName="orders", Key=order(1), AttributeUpdates={"n": {"Action": "SET", "Value": {"N": "1"}}}))])
def test_a_misspelled_option_is_refused(story, ddb, where, call):
    """A value outside an option's list is an error in the test already, not first on AWS."""
    story.given("a table")
    ddb.create_table(**TABLE)
    with story.when(f"a request has a wrong value for {where}") as sent:
        call(ddb)
    with story.then("a ValidationException names the option and lists what it may be"):
        assert sent.raised(botocore.exceptions.ClientError, match=f"ValidationException.*at '{where}' failed to satisfy "
                                                                  "constraint: Member must satisfy enum value set")


@pytest.mark.parametrize("call", [
    lambda ddb: ddb.put_item(TableName="orders", Item=order(1), ConditionExpression="attribute_not_exists()"),
    lambda ddb: ddb.query(TableName="orders", KeyConditionExpression="pk = :p AND sk = other",
                          ExpressionAttributeValues={":p": {"S": "c"}}),
    lambda ddb: ddb.create_table(TableName="t2", BillingMode="PAY_PER_REQUEST"),
    lambda ddb: ddb.update_table(TableName="orders", GlobalSecondaryIndexUpdates=[{}]),
    lambda ddb: ddb.execute_statement(Statement="DELETE FROM \"orders\" WHERE pk = 'a' AND sk = 1 AND attribute_exists()")],
    ids=["function without operand", "key compared with an attribute", "table without key schema", "empty index update",
         "PartiQL function without operand"])
def test_a_malformed_request_is_a_validation_error(story, ddb, call):
    """Requests botocore lets through but DynamoDB cannot run end in ValidationException, never in a Python error."""
    story.given("a table")
    ddb.create_table(**TABLE)
    with story.when("a malformed request is sent") as sent:
        call(ddb)
    with story.then("it is a ValidationException"):
        assert sent.raised(botocore.exceptions.ClientError, match="ValidationException")


def test_every_kind_of_request_reports_its_capacity(story, ddb):
    """Code that adds up ConsumedCapacity finds it in PartiQL and transaction answers too."""
    story.given("a table with one small order")
    ddb.create_table(**TABLE)
    ddb.put_item(TableName="orders", Item=order(1))
    statement = "SELECT * FROM \"orders\" WHERE pk = 'c' AND sk = 1"
    total = {"ReturnConsumedCapacity": "TOTAL"}
    with story.when("it is read by PartiQL, in a batch, and in both kinds of transaction"):
        one = ddb.execute_statement(Statement=statement, **total)["ConsumedCapacity"]
        batch = ddb.batch_execute_statement(Statements=[{"Statement": statement}], **total)["ConsumedCapacity"]
        in_transaction = [
            ddb.transact_get_items(TransactItems=[{"Get": {"TableName": "orders", "Key": order(1)}}], **total),
            ddb.execute_transaction(TransactStatements=[{"Statement": statement}], **total)]
    with story.then("a plain read costs 0.5 units"):
        assert one["CapacityUnits"] == 0.5 and [c["CapacityUnits"] for c in batch] == [0.5]
    with story.then("a read in a transaction costs 2"):
        assert [a["ConsumedCapacity"][0]["ReadCapacityUnits"] for a in in_transaction] == [2.0, 2.0]
