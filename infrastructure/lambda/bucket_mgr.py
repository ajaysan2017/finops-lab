"""Creates and removes the stack's S3 bucket, driven by Terraform's aws_lambda_invocation (CRUD scope).

Why this exists: some Learner Lab accounts carry a policy that explicitly denies
s3:GetBucketObjectLockConfiguration. Terraform's aws_s3_bucket resource always reads that setting after
creating a bucket, so it fails there (in every provider version). Creating the bucket with plain
CreateBucket / DeleteBucket calls avoids the read. Event keys: bucket, region, and Terraform's `tf.action`
(create | update | delete).
"""
import boto3
from botocore.exceptions import ClientError


def _create(s3, bucket, region):
    kw = {"Bucket": bucket}
    if region != "us-east-1":
        kw["CreateBucketConfiguration"] = {"LocationConstraint": region}
    try:
        s3.create_bucket(**kw)
        return "created"
    except ClientError as e:
        if e.response["Error"]["Code"] == "BucketAlreadyOwnedByYou":
            return "already exists"  # re-running, or left over from an earlier attempt
        raise


def _delete(s3, bucket):
    removed = 0
    try:
        token = None
        while True:
            kw = {"Bucket": bucket}
            if token:
                kw["ContinuationToken"] = token
            page = s3.list_objects_v2(**kw)
            keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if keys:
                s3.delete_objects(Bucket=bucket, Delete={"Objects": keys, "Quiet": True})
                removed += len(keys)
            token = page.get("NextContinuationToken")
            if not page.get("IsTruncated"):
                break
        s3.delete_bucket(Bucket=bucket)
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchBucket":
            raise
    return f"deleted ({removed} objects removed)"


def handler(event, context):
    bucket = event["bucket"]
    region = event.get("region", "us-east-1")
    action = (event.get("tf") or {}).get("action", "create")
    s3 = boto3.client("s3", region_name=region)
    if action == "delete":
        return {"bucket": bucket, "result": _delete(s3, bucket)}
    return {"bucket": bucket, "result": _create(s3, bucket, region)}
