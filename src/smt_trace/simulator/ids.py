import uuid

# Committed constant. Changing it changes every generated id.
SMT_NAMESPACE = uuid.UUID("6f1c2e0a-3b5d-4a7e-9c41-2d8f0b7a9e13")


def row_id(seed: int, table: str, business_code: str) -> uuid.UUID:
    """Deterministic UUIDv5 for an OLTP row. Never use uuid4 for business rows."""
    return uuid.uuid5(SMT_NAMESPACE, f"{seed}|{table}|{business_code}")
