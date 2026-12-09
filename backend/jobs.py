import math
import os
import subprocess
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from fastapi.responses import FileResponse, RedirectResponse
from redis import Redis
from rq import get_current_job

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import package

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")
OUT_DIR = Path(os.environ.get("OUT_DIR", ROOT / "out"))
WORK_DIR = Path(os.environ.get("WORK_DIR", ROOT / "work"))
PACKAGE_TTL_S = int(os.environ.get("PACKAGE_TTL_S", 3600))
MAX_PACKAGES_GB = float(os.environ.get("MAX_PACKAGES_GB", 5))
MAX_RAW_GB = float(os.environ.get("MAX_RAW_GB", 20))
JOB_TIMEOUT_S = int(os.environ.get("JOB_TIMEOUT_S", 7200))
S3_BUCKET = os.environ.get("S3_BUCKET")
S3_ENDPOINT = os.environ.get("S3_ENDPOINT") or None
S3_PUBLIC_ENDPOINT = os.environ.get("S3_PUBLIC_ENDPOINT") or S3_ENDPOINT
S3_TTL_DAYS = max(1, math.ceil(PACKAGE_TTL_S / 86400))
STORED_TTL_S = S3_TTL_DAYS * 86400 if S3_BUCKET else PACKAGE_TTL_S

redis = Redis.from_url(REDIS_URL)
s3 = boto3.client("s3", endpoint_url=S3_ENDPOINT) if S3_BUCKET else None
s3_public = boto3.client("s3", endpoint_url=S3_PUBLIC_ENDPOINT) if S3_BUCKET else None


def prune(directory, pattern, max_gb, ttl_s=None):
    files = sorted((p for p in directory.glob(pattern) if not p.stem.endswith("-part")), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    now = time.time()
    for p in files:
        if (ttl_s is not None and now - p.stat().st_mtime > ttl_s) or total > max_gb * 1e9:
            total -= p.stat().st_size
            p.unlink(missing_ok=True)


def setup_storage():
    if not S3_BUCKET:
        return
    try:
        s3.head_bucket(Bucket=S3_BUCKET)
    except ClientError:
        s3.create_bucket(Bucket=S3_BUCKET)
    s3.put_bucket_lifecycle_configuration(Bucket=S3_BUCKET, LifecycleConfiguration={"Rules": [
        {"ID": "expire-packages", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": S3_TTL_DAYS}}]})


def cleanup_storage():
    if not S3_BUCKET:
        prune(OUT_DIR, "map-*.zip", MAX_PACKAGES_GB, PACKAGE_TTL_S)


def stored_size(key):
    if not S3_BUCKET:
        path = OUT_DIR / key
        return path.stat().st_size if path.exists() else None
    try:
        return s3.head_object(Bucket=S3_BUCKET, Key=key)["ContentLength"]
    except ClientError:
        return None


def touch(key):
    if not S3_BUCKET:
        (OUT_DIR / key).touch()
        return
    s3.copy_object(Bucket=S3_BUCKET, Key=key, CopySource={"Bucket": S3_BUCKET, "Key": key}, MetadataDirective="REPLACE")


def download_response(key):
    touch(key)
    if not S3_BUCKET:
        return FileResponse(OUT_DIR / key, filename=key)
    return RedirectResponse(s3_public.generate_presigned_url("get_object", ExpiresIn=3600, Params={
        "Bucket": S3_BUCKET, "Key": key, "ResponseContentDisposition": f'attachment; filename="{key}"'}))


def build(config):
    job = get_current_job()

    def report(step, progress):
        job.meta.update(step=step, progress=progress)
        job.save_meta()

    try:
        zip_path = package.build_package(config, WORK_DIR / "out" if S3_BUCKET else OUT_DIR, WORK_DIR, report=report,
                                         deadline=time.monotonic() + JOB_TIMEOUT_S)
        if S3_BUCKET:
            s3.upload_file(str(zip_path), S3_BUCKET, zip_path.name)
            zip_path.unlink()
    except Exception as exc:
        timed_out = isinstance(exc, subprocess.TimeoutExpired)
        job.meta["error"] = f"job exceeded the {JOB_TIMEOUT_S} s time limit" if timed_out else str(exc)
        job.save_meta()
        raise
    finally:
        prune(WORK_DIR, "raw-*.pmtiles", MAX_RAW_GB)
        cleanup_storage()
