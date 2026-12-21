"""Temporary public hosting for the Instagram publish step (S3-compatible, free tiers).

Works with any S3-compatible service. Tested configuration (Backblaze B2, 10 GB free, no card):
  S3_ENDPOINT_URL   = https://s3.us-west-004.backblazeb2.com   (shown in your bucket details)
  S3_BUCKET         = my-reels-bucket                           (bucket must be set to PUBLIC)
  S3_ACCESS_KEY_ID  / S3_SECRET_ACCESS_KEY                      (application key)
  S3_PUBLIC_BASE_URL= https://f004.backblazeb2.com/file/my-reels-bucket
Cloudflare R2 and Supabase Storage use the same five variables.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import boto3
from botocore.config import Config

from .utils import env, get_logger

log = get_logger("storage")


class PublicStorage:
    def __init__(self):
        self.bucket = env("S3_BUCKET", required=True)
        self.public_base = env("S3_PUBLIC_BASE_URL", required=True).rstrip("/")
        self.client = boto3.client(
            "s3",
            endpoint_url=env("S3_ENDPOINT_URL", required=True),
            aws_access_key_id=env("S3_ACCESS_KEY_ID", required=True),
            aws_secret_access_key=env("S3_SECRET_ACCESS_KEY", required=True),
            region_name=env("S3_REGION", "auto"),
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    def upload(self, path: Path, prefix: str = "reels") -> str:
        ext = path.suffix.lower() or ".bin"
        ctype = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(ext, "application/octet-stream")
        key = f"{prefix}/{uuid.uuid4().hex}{ext}"
        extra = {"ContentType": ctype}
        try:
            self.client.upload_file(str(path), self.bucket, key, ExtraArgs={**extra, "ACL": "public-read"})
        except Exception:  # noqa: BLE001  (some providers reject ACLs; bucket-level public is enough)
            self.client.upload_file(str(path), self.bucket, key, ExtraArgs=extra)
        return f"{self.public_base}/{key}"

    def delete(self, url: str) -> None:
        key = url.split(f"{self.public_base}/", 1)[-1]
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
            log.info("Deleted temporary object %s", key)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not delete %s: %s", key, e)
