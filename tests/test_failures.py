"""What a failed write tells: the reason of each action, and the stored item when the request asked for it.

Written as stories (mockkit): Given / When / Then."""
import boto3
import pytest
from botocore.exceptions import ClientError
from mockkit.story import feature

from dynamodb_simulator import NotSimulated, Simulator

pytestmark = feature("What a failed write tells")

ASK = {"ReturnValuesOnConditionCheckFailure": "ALL_OLD"}
STORED = {"pk": {"S": "a"}, "sk": {"S": "1"}, "n": {"N": "5"}}
WHERE = "WHERE pk='a' AND sk='1' AND n=9"


@pytest.fixture()
def ddb():
    """A table `t` with a local index and the item STORED."""
    with Simulator():
        client = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="t", aws_secret_access_key="t")
        client.create_table(
            TableName="t", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": t} for n, t in (("pk", "S"), ("sk", "S"), ("n", "N"))],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            LocalSecondaryIndexes=[{"IndexName": "by-n", "Projection": {"ProjectionType": "ALL"},
                                    "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"},
                                                  {"AttributeName": "n", "KeyType": "RANGE"}]}])
        client.put_item(TableName="t", Item=STORED)
        yield client


def put(sk, **more):
    return {"Put": {"TableName": "t", "Item": {"pk": {"S": "a"}, "sk": {"S": sk}}, **more}}


@pytest.mark.parametrize("ask, item", [(ASK, {"Item": STORED}), ({}, {})], ids=["asked", "not-asked"])
def test_a_cancelled_transaction_names_the_reason_of_each_action(story, ddb, ask, item):
    """The caller can see which action failed, why, and against which item."""
    story.given("a transaction whose second action puts an item that must not exist, but does")
    actions = [put("2"), put("1", ConditionExpression="attribute_not_exists(pk)", **ask)]
    with story.when("it is written"):
        with pytest.raises(ddb.exceptions.TransactionCanceledException) as e:
            ddb.transact_write_items(TransactItems=actions)
    with story.then("the first action has no reason, the second its message" + (" and the stored item" if ask else "")):
        assert e.value.response["CancellationReasons"] == [
            {"Code": "None"}, {"Code": "ConditionalCheckFailed", "Message": "The conditional request failed", **item}]


def test_an_action_that_does_not_fit_says_why(story, ddb):
    """A ValidationError reason carries its explanation."""
    story.given("a transaction that adds a number to a text attribute")
    ddb.put_item(TableName="t", Item={"pk": {"S": "a"}, "sk": {"S": "2"}, "note": {"S": "x"}})
    update = {"TableName": "t", "Key": {"pk": {"S": "a"}, "sk": {"S": "2"}}, "UpdateExpression": "ADD note :one",
              "ExpressionAttributeValues": {":one": {"N": "1"}}}
    with story.when("it is written"):
        with pytest.raises(ddb.exceptions.TransactionCanceledException) as e:
            ddb.transact_write_items(TransactItems=[{"Update": update}])
    with story.then("the reason is ValidationError with a message"):
        (reason,) = e.value.response["CancellationReasons"]
        assert reason["Code"] == "ValidationError" and reason["Message"]


def test_a_failed_partiql_statement_returns_the_item(story, ddb):
    """PartiQL statements can ask for the stored item as well, alone, in a batch and in a transaction."""
    statement = f"UPDATE t SET note='x' {WHERE}"
    story.given("an UPDATE statement whose condition does not hold")
    with story.when("it runs alone"):
        with pytest.raises(ddb.exceptions.ConditionalCheckFailedException) as alone:
            ddb.execute_statement(Statement=statement, **ASK)
    with story.then("the error carries the item"):
        assert alone.value.response["Item"] == STORED
    with story.when("it runs in a batch") as batch:
        batch.value = ddb.batch_execute_statement(Statements=[{"Statement": statement, **ASK}])
    with story.then("its entry carries the item"):
        assert batch.value["Responses"][0]["Error"]["Item"] == STORED
    with story.when("it runs in a transaction"):
        with pytest.raises(ddb.exceptions.TransactionCanceledException) as together:
            ddb.execute_transaction(TransactStatements=[{"Statement": statement, **ASK}])
    with story.then("its reason carries the item"):
        assert together.value.response["CancellationReasons"][0]["Item"] == STORED
    with story.when("it runs alone without asking for the item"):
        with pytest.raises(ClientError) as plain:
            ddb.execute_statement(Statement=statement)
    with story.then("the error has none"):
        assert "Item" not in plain.value.response


def test_item_collection_metrics_of_batches_and_transactions(story, ddb):
    """The size of the item collections that were written is reported on request."""
    story.given("a table with a local index")
    with story.when("a batch writes two items of one collection and deletes one of another") as batch:
        batch.value = ddb.batch_write_item(ReturnItemCollectionMetrics="SIZE", RequestItems={"t": [
            {"PutRequest": {"Item": {"pk": {"S": "a"}, "sk": {"S": "2"}}}},
            {"PutRequest": {"Item": {"pk": {"S": "a"}, "sk": {"S": "3"}}}},
            {"DeleteRequest": {"Key": {"pk": {"S": "b"}, "sk": {"S": "1"}}}}]})
    with story.then("each collection is listed once"):
        assert [r["ItemCollectionKey"]["pk"]["S"] for r in batch.value["ItemCollectionMetrics"]["t"]] == ["a", "b"]
    with story.when("a transaction writes one item") as transaction:
        transaction.value = ddb.transact_write_items(ReturnItemCollectionMetrics="SIZE", TransactItems=[put("4")])
    with story.then("its collection is listed"):
        assert len(transaction.value["ItemCollectionMetrics"]["t"]) == 1
    with story.when("a transaction does not ask for metrics") as plain:
        plain.value = ddb.transact_write_items(TransactItems=[put("5")])
    with story.then("it gets none"):
        assert "ItemCollectionMetrics" not in plain.value


def test_an_option_of_update_table_that_is_not_simulated(story, ddb):
    """An option without effect here is refused, not ignored."""
    story.given("a table")
    with story.when("UpdateTable sets DisassociationProtectionEnabled") as call:
        ddb.update_table(TableName="t", DisassociationProtectionEnabled=True)
    with story.then("NotSimulated is raised"):
        assert call.raised(NotSimulated)
