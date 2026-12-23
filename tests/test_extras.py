"""What only the simulator can do for a test: move the clock, expire items, force failures, read tables directly.

Written as stories (mockkit): Given / When / Then."""
import datetime
import decimal

import boto3
import botocore.config
import botocore.exceptions
import pytest
from mockkit.story import feature

from dynamodb_simulator import Simulator

pytestmark = feature("What only the simulator can do")


@pytest.fixture()
def sim():
    with Simulator() as s:
        yield s


def client(region="us-east-1", service="dynamodb", **kw):
    return boto3.client(service, region_name=region, aws_access_key_id="t", aws_secret_access_key="t", **kw)


def table(ddb, name="users", **extra):
    return ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST",
                            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}], **extra)["TableDescription"]


def user(name, **more):
    return {"id": {"S": name}, **more}


def test_items_reads_plain_values_without_a_call(story, sim):
    """A test can look at a table's content without a request that would show up in what it counts."""
    story.given("a table with two users")
    ddb = client()
    table(ddb)
    ddb.put_item(TableName="users", Item=user("b", n={"N": "2"}, tags={"SS": ["x"]}))
    ddb.put_item(TableName="users", Item=user("a"))
    calls = len(sim.calls)
    with story.when("sim.items() reads the table") as read:
        read.value = sim.items("users")
    with story.then("the items are plain Python values in the order of their keys"):
        assert read.value == [{"id": "a"}, {"id": "b", "n": decimal.Decimal(2), "tags": {"x"}}]
    with story.then("no call was recorded"):
        assert len(sim.calls) == calls


def test_items_of_an_unknown_table(story, sim):
    """A misspelled table name in a test is an error, not an empty list."""
    story.given("a simulator without tables")
    with story.when("the items of a table are read") as read:
        sim.items("nope")
    with story.then("it is a KeyError"):
        assert read.raised(KeyError)


def test_items_expire_when_the_test_says_so(story):
    """Time to live can be tested without waiting for days, down to the stream record of the deletion."""
    story.given("a table with time to live and a stream, an item that expired a minute ago and one that has a minute left")
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    with Simulator(clock=lambda: now) as sim:
        ddb, streams = client(), client(service="dynamodbstreams")
        arn = table(ddb, StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_AND_OLD_IMAGES"})["LatestStreamArn"]
        ddb.update_time_to_live(TableName="users", TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"})
        for name, seconds in (("old", -60), ("new", 60)):
            ddb.put_item(TableName="users", Item=user(name, expires={"N": str(int(now.timestamp()) + seconds)}))
        with story.when("sim.expire_items() is called") as expired:
            expired.value = sim.expire_items()
        left = sim.items("users")
        shard = streams.describe_stream(StreamArn=arn)["StreamDescription"]["Shards"][0]["ShardId"]
        it = streams.get_shard_iterator(StreamArn=arn, ShardId=shard, ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
        records = streams.get_records(ShardIterator=it)["Records"]
    with story.then("only the expired item is gone"):
        assert expired.value == 1 and [i["id"] for i in left] == ["new"]
    with story.then("the stream shows its removal as done by the service"):
        assert [r["eventName"] for r in records] == ["INSERT", "INSERT", "REMOVE"]
        assert records[2]["userIdentity"] == {"type": "Service", "principalId": "dynamodb.amazonaws.com"}
        assert "userIdentity" not in records[0]


def test_items_expire_in_every_region(story, sim):
    """Expiry reaches all tables, also those of a region the last call did not go to."""
    story.given("an expired item in eu-west-1, and a last call to us-east-1")
    west = client("eu-west-1")
    table(west)
    west.update_time_to_live(TableName="users", TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires"})
    past = int(datetime.datetime.now().timestamp()) - 60
    west.put_item(TableName="users", Item=user("old", expires={"N": str(past)}))
    client().list_tables()
    with story.when("sim.expire_items() is called") as expired:
        expired.value = sim.expire_items()
    with story.then("the item is gone"):
        assert expired.value == 1 and sim.items("users", region="eu-west-1") == []


def test_a_call_can_be_made_to_fail(story, sim):
    """Retry code can be tested: the next call fails as asked, the one after works."""
    story.given("a stored user and a client that does not retry")
    ddb = client(config=botocore.config.Config(retries={"max_attempts": 1}))
    table(ddb)
    ddb.put_item(TableName="users", Item=user("a"))
    sim.fail_next("GetItem", times=1)
    with story.when("the user is read") as read:
        ddb.get_item(TableName="users", Key=user("a"))
    with story.then("the call is throttled"):
        assert read.raised(botocore.exceptions.ClientError, match="ProvisionedThroughputExceededException")
    with story.then("the next one gets the user"):
        assert "Item" in ddb.get_item(TableName="users", Key=user("a"))


def test_a_batch_write_can_leave_requests_unprocessed(story, sim):
    """Code that must send UnprocessedItems again can be tested."""
    story.given("a simulator told to leave one request of the next batch")
    ddb = client()
    table(ddb)
    sim.unprocessed_next(1)
    puts = [{"PutRequest": {"Item": user(name)}} for name in "ab"]
    with story.when("two users are written in a batch, then what was left"):
        left = ddb.batch_write_item(RequestItems={"users": puts})["UnprocessedItems"]
        rest = ddb.batch_write_item(RequestItems=left)["UnprocessedItems"]
    with story.then("the second was left at first and nothing in the end"):
        assert left == {"users": puts[1:]} and rest == {}


def test_a_batch_read_can_leave_keys_unprocessed(story, sim):
    """Code that must ask again for UnprocessedKeys can be tested."""
    story.given("three users and a simulator told to leave two keys of the next batch")
    ddb = client()
    table(ddb)
    for k in "abc":
        ddb.put_item(TableName="users", Item=user(k))
    sim.unprocessed_next(2, "BatchGetItem")
    keys = [user(k) for k in "abc"]
    with story.when("the three are read in a batch, then what was left"):
        got = ddb.batch_get_item(RequestItems={"users": {"Keys": keys, "ConsistentRead": True}})
        again = ddb.batch_get_item(RequestItems=got["UnprocessedKeys"])
    with story.then("the first answer has one user and the two keys, with the options of the request"):
        assert [i["id"]["S"] for i in got["Responses"]["users"]] == ["a"]
        assert got["UnprocessedKeys"]["users"] == {"ConsistentRead": True, "Keys": keys[1:]}
    with story.then("the second has the other two"):
        assert sorted(i["id"]["S"] for i in again["Responses"]["users"]) == ["b", "c"] and again["UnprocessedKeys"] == {}


def test_only_batches_can_leave_requests(story, sim):
    """Asking for leftovers of a call that has none is an error in the test."""
    story.given("a simulator")
    with story.when("leftovers are asked for on Query") as asked:
        sim.unprocessed_next(1, "Query")
    with story.then("it is a ValueError"):
        assert asked.raised(ValueError)


def test_ttl_change_window_moves_with_the_clock(story, sim):
    """DynamoDB allows one time-to-live change an hour; the test moves the clock instead of waiting."""
    story.given("a table whose time to live was just switched on")
    ddb = client()
    table(ddb)
    change = lambda on: ddb.update_time_to_live(
        TableName="users", TimeToLiveSpecification={"Enabled": on, "AttributeName": "exp"})
    change(True)
    with story.when("it is switched off at once") as early:
        change(False)
    with story.then("it is refused"):
        assert early.raised(ddb.exceptions.ClientError)
    with story.then("an hour later it is accepted"):
        sim.clock.advance(3600)
        assert change(False)["TimeToLiveSpecification"]["Enabled"] is False


def test_each_region_has_its_own_tables(story, sim):
    """A client for the wrong region does not find the table, as on AWS."""
    story.given("a table in us-east-1")
    east, west = client("us-east-1"), client("eu-west-1")
    table(east)
    with story.when("a client for eu-west-1 describes it") as described:
        west.describe_table(TableName="users")
    with story.then("it is not found"):
        assert described.raised(west.exceptions.ResourceNotFoundException)
    with story.then("a table of the same name there has its own items"):
        table(west)
        west.put_item(TableName="users", Item=user("w"))
        assert sim.items("users", region="us-east-1") == [] and sim.items("users", region="eu-west-1") == [{"id": "w"}]


def test_streams_are_listed_page_by_page_and_by_region(story, sim):
    """ListStreams with a Limit says where to go on, and shows the streams of its own region only."""
    story.given("two tables with streams in us-east-1 and one in eu-west-1")
    spec = {"StreamSpecification": {"StreamEnabled": True, "StreamViewType": "KEYS_ONLY"}}
    for region, names in (("us-east-1", "ab"), ("eu-west-1", "c")):
        for name in names:
            table(client(region), "table-" + name, **spec)
    streams = client(service="dynamodbstreams")
    with story.when("the streams of us-east-1 are listed one at a time"):
        first = streams.list_streams(Limit=1)
        second = streams.list_streams(Limit=1, ExclusiveStartStreamArn=first["LastEvaluatedStreamArn"])
    with story.then("both are found, and the last page says that it is the last"):
        assert [s["TableName"] for page in (first, second) for s in page["Streams"]] == ["table-a", "table-b"]
        assert "LastEvaluatedStreamArn" not in second


def test_reset(story, sim):
    """One simulator can serve several tests: reset() empties it."""
    story.given("a simulator with a table")
    ddb = client()
    table(ddb)
    with story.when("it is reset"):
        sim.reset()
    with story.then("there are no calls and no tables"):
        assert sim.calls == [] and ddb.list_tables()["TableNames"] == []


@pytest.mark.parametrize("mode,expected", [("always", True), ("never", False)])
def test_page_end_key_can_be_forced(story, mode, expected):
    """Real DynamoDB sometimes returns a key after the last item; a test can ask for either case."""
    story.given(f"a simulator with page_end_key={mode!r} and a table with one item")
    with Simulator(page_end_key=mode):
        ddb = client()
        table(ddb)
        ddb.put_item(TableName="users", Item=user("a"))
        with story.when("the item is queried with Limit=1") as page:
            page.value = ddb.query(TableName="users", KeyConditionExpression="id = :p",
                                   ExpressionAttributeValues={":p": {"S": "a"}}, Limit=1)
    with story.then("the answer has a LastEvaluatedKey" if expected else "the answer has no LastEvaluatedKey"):
        assert ("LastEvaluatedKey" in page.value) is expected


def test_fixtures(story, dynamodb_client, dynamodb_simulator):
    """The pytest fixtures also set credentials and a region, so application code can make its own client."""
    story.given("the fixtures dynamodb_client and dynamodb_simulator, and a table")
    table(dynamodb_client)
    with story.when("application code writes with boto3.client('dynamodb') and no settings"):
        boto3.client("dynamodb").put_item(TableName="users", Item=user("x"))
    with story.then("the simulator has the item"):
        assert dynamodb_simulator.items("users") == [{"id": "x"}]
