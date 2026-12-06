"""The bucket manager replaces Terraform's aws_s3_bucket (which labs with a strict policy cannot read back)."""
import boto3
import pytest
from moto import mock_aws

import bucket_mgr


def event(action, region="us-east-1", bucket="finops-lab-data-123456789012"):
    return {"bucket": bucket, "region": region, "tf": {"action": action, "prev_input": None}}


@mock_aws
def test_create_is_idempotent_and_leftovers_are_adopted():
    assert bucket_mgr.handler(event("create"), None)["result"] == "created"
    # a second apply, or a bucket left by an earlier failed attempt, must not fail
    assert bucket_mgr.handler(event("create"), None)["result"] in ("already exists", "created")
    names = [b["Name"] for b in boto3.client("s3", region_name="us-east-1").list_buckets()["Buckets"]]
    assert names == ["finops-lab-data-123456789012"]


@mock_aws
def test_other_regions_get_a_location_constraint():
    assert bucket_mgr.handler(event("create", "us-west-2"), None)["result"] == "created"
    s3 = boto3.client("s3", region_name="us-west-2")
    assert s3.get_bucket_location(Bucket="finops-lab-data-123456789012")["LocationConstraint"] == "us-west-2"


@mock_aws
def test_delete_empties_a_full_bucket_then_removes_it_and_is_repeatable():
    bucket_mgr.handler(event("create"), None)
    s3 = boto3.client("s3", region_name="us-east-1")
    for i in range(1500):  # more than one page of keys
        s3.put_object(Bucket="finops-lab-data-123456789012", Key=f"receipts/{i}.json", Body=b"x")
    out = bucket_mgr.handler(event("delete"), None)
    assert out["result"] == "deleted (1500 objects removed)"
    assert s3.list_buckets()["Buckets"] == []
    assert bucket_mgr.handler(event("delete"), None)["result"].startswith("deleted")  # already gone: no error


@mock_aws
def test_update_behaves_like_create():
    bucket_mgr.handler(event("create"), None)
    # us-east-1 answers "success" for a bucket you already own; other regions answer BucketAlreadyOwnedByYou
    assert bucket_mgr.handler(event("update"), None)["result"] in ("created", "already exists")
    assert len(boto3.client("s3", region_name="us-east-1").list_buckets()["Buckets"]) == 1
