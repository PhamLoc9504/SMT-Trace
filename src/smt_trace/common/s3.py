"""S3 client for RustFS. Plain S3 API calls only, so the storage stays replaceable."""

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from smt_trace.common.config import S3Settings


def s3_client(settings: S3Settings):
    return boto3.client(
        "s3",
        endpoint_url=settings.endpoint_url,
        aws_access_key_id=settings.access_key,
        aws_secret_access_key=settings.secret_key,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


def ensure_bucket(s3, bucket: str) -> bool:
    """Create the bucket if it is missing. Returns True when it was created."""
    try:
        s3.head_bucket(Bucket=bucket)
        return False
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
    s3.create_bucket(Bucket=bucket)
    return True
