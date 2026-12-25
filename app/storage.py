import re
from datetime import datetime, timedelta, timezone

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from common import SERIES, SETTINGS, Failure

PREFIX = "odoo-backups/"
STAMP = "%Y%m%d-%H%M%S"
OURS = re.compile(rf"odoo-{re.escape(SERIES)}-(\d{{8}}-\d{{6}})(-before-restore)?\.zip")
ERRORS = (Boto3Error, BotoCoreError, ClientError)


def backup_name(now, before_restore=False):
    suffix = "-before-restore" if before_restore else ""
    return f"odoo-{SERIES}-{now.strftime(STAMP)}{suffix}.zip"


def stamp_of(name):
    return datetime.strptime(OURS.fullmatch(name)[1], STAMP).replace(tzinfo=timezone.utc)


def is_valid_name(name):
    match = OURS.fullmatch(name)
    if not match:
        return False
    try:
        datetime.strptime(match[1], STAMP)
    except ValueError:
        return False
    return True


def expired(names, keep_days, now):
    ours = sorted((name for name in names if is_valid_name(name)), key=stamp_of)
    regular = [name for name in ours if "-before-restore" not in name]
    protected = set(ours[-1:]) | set(regular[-1:])
    limit = now - timedelta(days=keep_days)
    return [name for name in ours if name not in protected and stamp_of(name) < limit]


def latest(names):
    regular = [n for n in names if is_valid_name(n) and "-before-restore" not in n]
    return max(regular, key=stamp_of, default=None)


class Storage:
    def __init__(self):
        self.bucket = SETTINGS["BUCKET"]
        try:
            self.client = boto3.client(
                "s3",
                endpoint_url=SETTINGS["ENDPOINT"],
                region_name=SETTINGS["REGION"],
                aws_access_key_id=SETTINGS["ACCESS_KEY_ID"],
                aws_secret_access_key=SETTINGS["SECRET_ACCESS_KEY"],
                config=Config(
                    connect_timeout=10,
                    read_timeout=60,
                    retries={"max_attempts": 3},
                    s3={"addressing_style": SETTINGS["S3_ADDRESSING_STYLE"]},
                ),
            )
        except (ValueError, BotoCoreError) as error:
            raise Failure(f"the bucket settings are not valid: {error}") from None

    def names(self):
        try:
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=PREFIX
            )
            return [
                item["Key"][len(PREFIX):]
                for page in pages
                for item in page.get("Contents", [])
            ]
        except ERRORS as error:
            raise Failure(f"the bucket could not be listed: {error}") from None

    def upload(self, path, name):
        try:
            self.client.upload_file(str(path), self.bucket, PREFIX + name)
            stored = self.client.head_object(Bucket=self.bucket, Key=PREFIX + name)
        except ERRORS as error:
            raise Failure(f"the upload failed: {error}") from None
        if stored["ContentLength"] != path.stat().st_size:
            raise Failure("the uploaded file does not have the expected size")

    def size(self, name):
        try:
            return self.client.head_object(Bucket=self.bucket, Key=PREFIX + name)["ContentLength"]
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                raise Failure(f"no backup named {name} in the bucket") from None
            raise Failure(f"the bucket refused the request: {error}") from None
        except ERRORS as error:
            raise Failure(f"the bucket could not be reached: {error}") from None

    def download(self, name, path):
        try:
            self.client.download_file(self.bucket, PREFIX + name, str(path))
        except ERRORS as error:
            raise Failure(f"the download failed: {error}") from None

    def delete(self, name):
        try:
            self.client.delete_object(Bucket=self.bucket, Key=PREFIX + name)
        except ERRORS as error:
            raise Failure(f"an old backup could not be deleted: {error}") from None
