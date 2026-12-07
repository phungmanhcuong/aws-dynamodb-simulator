"""aws-dynamodb-simulator: Amazon DynamoDB in memory for boto3, with the responses and errors real DynamoDB gives.

    import boto3
    from dynamodb_simulator import Simulator

    with Simulator():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName="t", BillingMode="PAY_PER_REQUEST", ...)
"""
from .engine import Clock, DynamoError, Engine, NotSimulated
from .hook import Simulator

__version__ = "0.3.0"
__all__ = ["Simulator", "Clock", "Engine", "DynamoError", "NotSimulated"]
