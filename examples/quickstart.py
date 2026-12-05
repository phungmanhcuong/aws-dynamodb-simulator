import boto3

from dynamodb_simulator import Simulator

with Simulator():                                  # every boto3 DynamoDB client in the process now talks to memory
    ddb = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    ddb.create_table(
        TableName="orders", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "customer", "AttributeType": "S"},
                              {"AttributeName": "placed", "AttributeType": "N"}],
        KeySchema=[{"AttributeName": "customer", "KeyType": "HASH"}, {"AttributeName": "placed", "KeyType": "RANGE"}])
    for day, amount in ((1, "19.90"), (2, "5.00"), (3, "42.10")):
        ddb.put_item(TableName="orders", Item={"customer": {"S": "ann"}, "placed": {"N": str(day)},
                                               "amount": {"N": amount}})
    ddb.update_item(TableName="orders", Key={"customer": {"S": "ann"}, "placed": {"N": "2"}},
                    UpdateExpression="SET amount = amount + :tip", ExpressionAttributeValues={":tip": {"N": "1.5"}})

    page = ddb.query(TableName="orders", KeyConditionExpression="customer = :c AND placed >= :d",
                     FilterExpression="amount > :min", ScanIndexForward=False,
                     ExpressionAttributeValues={":c": {"S": "ann"}, ":d": {"N": "2"}, ":min": {"N": "6"}})
    print("matched", page["Count"], "of", page["ScannedCount"], "read:", [i["amount"]["N"] for i in page["Items"]])
    try:
        ddb.put_item(TableName="orders", Item={"customer": {"S": "ann"}, "placed": {"N": "1"}},
                     ConditionExpression="attribute_not_exists(customer)")
    except ddb.exceptions.ConditionalCheckFailedException as e:
        print("put:", e.response["Error"]["Code"])
    try:
        ddb.query(TableName="orders", KeyConditionExpression="placed = :d", ExpressionAttributeValues={":d": {"N": "1"}})
    except ddb.exceptions.ClientError as e:
        print("query:", e.response["Error"]["Message"])
