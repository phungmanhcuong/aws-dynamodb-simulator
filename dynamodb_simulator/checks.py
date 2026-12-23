"""What a request may say, checked before it runs: options with a fixed list of values, and options that are not simulated.

The wording of the first follows three recordings of real DynamoDB (`Value 'BOOL' at 'attributeDefinitions.1.member.
attributeType' failed to satisfy constraint: Member must satisfy enum value set: [B, N, S]`)."""
from __future__ import annotations

SHOW = ("INDEXES", "TOTAL", "NONE")
ENUMS = {
    "ReturnConsumedCapacity": SHOW, "ReturnItemCollectionMetrics": ("SIZE", "NONE"),
    "ReturnValuesOnConditionCheckFailure": ("ALL_OLD", "NONE"), "ConditionalOperator": ("AND", "OR"),
    "Select": ("ALL_ATTRIBUTES", "ALL_PROJECTED_ATTRIBUTES", "SPECIFIC_ATTRIBUTES", "COUNT"),
    "BillingMode": ("PROVISIONED", "PAY_PER_REQUEST"), "KeyType": ("HASH", "RANGE"), "AttributeType": ("B", "N", "S"),
    "ProjectionType": ("ALL", "KEYS_ONLY", "INCLUDE"),
    "StreamViewType": ("NEW_IMAGE", "OLD_IMAGE", "NEW_AND_OLD_IMAGES", "KEYS_ONLY"),
    "ShardIteratorType": ("TRIM_HORIZON", "LATEST", "AT_SEQUENCE_NUMBER", "AFTER_SEQUENCE_NUMBER"),
    "Action": ("ADD", "PUT", "DELETE"),
}
# where such options can stand below the top level; items and keys are left alone, their attributes may have these names
CONTAINERS = ("KeySchema", "AttributeDefinitions", "GlobalSecondaryIndexes", "LocalSecondaryIndexes", "Projection",
              "StreamSpecification", "GlobalSecondaryIndexUpdates", "Create", "Statements", "TransactStatements")

NOT_SIMULATED = {
    "CreateTable": ("ResourcePolicy", "GlobalTableSourceArn", "GlobalTableSettingsReplicationMode", "VectorIndexes"),
    "UpdateTable": ("SSESpecification", "ReplicaUpdates", "MultiRegionConsistency", "GlobalTableWitnessUpdates",
                    "GlobalTableSettingsReplicationMode", "OnDemandThroughput", "WarmThroughput", "VectorIndexUpdates",
                    "DisassociationProtectionEnabled"),
}


def _wire(name: str) -> str:
    return name[0].lower() + name[1:]


def bad_enums(params: dict, path: str = "") -> list:
    """The complaints of the service about values outside an option's list, in the order of the request."""
    found = []
    for name, value in params.items():
        where = path + _wire(name)
        if name in ENUMS and isinstance(value, str) and value not in ENUMS[name]:
            found.append(f"Value '{value}' at '{where}' failed to satisfy constraint: Member must satisfy enum value set: "
                         f"[{', '.join(ENUMS[name])}]")
        elif name in CONTAINERS and isinstance(value, dict):
            found += bad_enums(value, where + ".")
        elif name in CONTAINERS and isinstance(value, list):
            for n, entry in enumerate(value, 1):
                found += bad_enums(entry, f"{where}.{n}.member.")
        elif name == "AttributeUpdates" and isinstance(value, dict):
            for attribute, update in value.items():
                found += bad_enums({k: v for k, v in update.items() if k == "Action"}, f"{where}.{attribute}.member.")
    return found


def not_simulated(operation: str, params: dict) -> list:
    return [name for name in NOT_SIMULATED.get(operation, ()) if params.get(name) is not None]
