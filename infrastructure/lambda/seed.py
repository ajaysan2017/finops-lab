"""Fills the encyclopedia's database with its articles. Runs once, when the stack is deployed.

Input: {"table": "<name>", "count": 2000, "kb": 12, "categories": 20}
Writes `count` articles of about `kb` KB each and one small category page per category (what search reads).
Writing again overwrites the same items, so a repeat does no harm.
"""
import boto3

from encyclopedia import category_key, make_article, make_category_page


def handler(event, context):
    count = int(event.get("count", 2000))
    kb = float(event.get("kb", 12))
    categories = int(event.get("categories", 20))
    table = boto3.resource("dynamodb").Table(event["table"])
    with table.batch_writer() as batch:
        for i in range(count):
            batch.put_item(Item=make_article(i, kb, categories))
        for c in range(categories):
            batch.put_item(Item=make_category_page(c, count, categories))
    return {"seeded": count, "categories": categories, "first_category_key": category_key(0)}
