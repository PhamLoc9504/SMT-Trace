"""Check that RustFS handles the S3 calls the pipeline needs.

Usage: `uv run --env-file .env python scripts/check_rustfs.py`
"""

import io
import sys
import uuid

import pyarrow as pa
import pyarrow.parquet as pq

from smt_trace.common.config import s3_settings
from smt_trace.common.result import ResultObject
from smt_trace.common.s3 import ensure_bucket, s3_client


def check_rustfs() -> ResultObject:
    steps: list[str] = []
    try:
        settings = s3_settings()
        s3 = s3_client(settings)
        bucket = settings.bucket
        steps.append("bucket created" if ensure_bucket(s3, bucket) else "bucket exists")

        table = pa.table({"event_id": ["a-1", "a-2"], "board_temp_c": [245.5, None]})
        buffer = io.BytesIO()
        pq.write_table(table, buffer)
        body = buffer.getvalue()
        prefix = f"_check/{uuid.uuid4().hex}/"
        key = f"{prefix}dt=2026-01-05/hour=00/check.parquet"

        s3.put_object(Bucket=bucket, Key=key, Body=body)
        steps.append(f"put {len(body)} bytes")
        try:
            listed = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])
            if [item["Key"] for item in listed] != [key]:
                raise RuntimeError(f"list returned {[item['Key'] for item in listed]}")
            steps.append("list matches")

            downloaded = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            if not pq.read_table(pa.BufferReader(downloaded)).equals(table):
                raise RuntimeError("downloaded Parquet table differs from the uploaded one")
            steps.append("get and Parquet round trip match")
        finally:
            s3.delete_object(Bucket=bucket, Key=key)
        steps.append("test object deleted")
        return ResultObject(True, data=steps, message="RustFS S3 check passed")
    except Exception as exc:
        return ResultObject(False, data=steps, message="RustFS S3 check failed", error=repr(exc))


if __name__ == "__main__":
    result = check_rustfs()
    for step in result.data:
        print(f"  ok: {step}")
    print(result.message)
    if result.error:
        print(result.error)
    sys.exit(0 if result.success else 1)
