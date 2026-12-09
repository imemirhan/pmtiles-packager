import json
import math
import os
import re
import subprocess
import tempfile
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Path, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from rq import Queue

from backend import jobs
from backend.jobs import ROOT, WORK_DIR, package

FRONTEND_DIST = ROOT / "frontend" / "dist"
OPTIONS = json.loads(subprocess.run(
    ["node", ROOT / "pipeline" / "style" / "options.mjs"], check=True, capture_output=True).stdout)
PREVIEW_BUILD = package.latest_build()
ASSETS_DIR = package.ensure_assets(WORK_DIR)
ASSETS_MB = 10
SHRINK_AT_ZERO_TOLERANCE = 0.61
SHRINK_PER_PX = 0.12
SHRINK_FLOOR = 0.4
MAX_TILES = int(os.environ.get("MAX_TILES", 1_000_000))
MAX_JOBS_PER_IP = int(os.environ.get("MAX_JOBS_PER_IP", 0))
MAX_MERCATOR_LAT = 85.0511
MAX_PROXY_RANGE = 4 * 1024 * 1024
MAX_ESTIMATE_CACHE = 10_000
planet = httpx.Client(timeout=60)
queue = Queue("packages", connection=jobs.redis)
raw_sizes = {}
jobs.setup_storage()


class Region(BaseModel):
    bbox: tuple[float, float, float, float]


class Zoom(BaseModel):
    min: int = Field(ge=0, le=15)
    max: int = Field(ge=0, le=22)
    sourceMax: int = Field(ge=0, le=15)


class PackageConfig(BaseModel):
    build: str | None = None
    region: Region
    zoom: Zoom
    themes: list[str] = Field(min_length=1)
    languages: list[str] = Field(min_length=1)
    layers: dict[str, Literal["all", "none"] | list[str]] = {}
    tolerancePx: float = Field(default=0.5, ge=0, le=2)


app = FastAPI(title="pmtiles-packager")


def tile_y(lat, z):
    rad = math.radians(max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat)))
    return min(int((1 - math.log(math.tan(rad) + 1 / math.cos(rad)) / math.pi) / 2 * 2 ** z), 2 ** z - 1)


def tile_count(config):
    west, south, east, north = config.region.bbox
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(422, "bbox must be west,south,east,north with west < east and south < north")
    total = 0
    for z in range(config.zoom.min, config.zoom.sourceMax + 1):
        x0 = min(int((west + 180) / 360 * 2 ** z), 2 ** z - 1)
        x1 = min(int((east + 180) / 360 * 2 ** z), 2 ** z - 1)
        total += (x1 - x0 + 1) * (tile_y(south, z) - tile_y(north, z) + 1)
    return total


ACTIVE = ("queued", "deferred", "scheduled", "started")
JOB_ID = Path(pattern=r"^map-[0-9a-f]{16}$")


def job_view(job_id):
    key = f"{job_id}.zip"
    size = jobs.stored_size(key)
    if size is not None:
        return {"id": job_id, "state": "done", "step": None, "progress": 1.0, "error": None, "size": size,
                "expiresInS": jobs.STORED_TTL_S}
    job = queue.fetch_job(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    status = job.get_status()
    state = {"started": "running", "finished": "expired"}.get(status, "queued" if status in ACTIVE else "failed")
    return {"id": job_id, "state": state, "step": job.meta.get("step"), "progress": job.meta.get("progress", 0.0),
            "error": job.meta.get("error", "worker stopped") if state == "failed" else None, "size": None, "expiresInS": None}


@app.get("/api/options")
def options():
    return OPTIONS


@app.get("/api/planet.pmtiles")
def planet_range(request: Request):
    if package.PLANET_URL:
        return FileResponse(package.PLANET_URL, media_type="application/octet-stream")
    requested = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers.get("range", "bytes=0-16383"))
    if not requested or not 0 <= int(requested.group(2)) - int(requested.group(1)) < MAX_PROXY_RANGE:
        raise HTTPException(416, f"only single byte ranges up to {MAX_PROXY_RANGE} bytes are served")
    upstream = planet.get(package.planet_url(PREVIEW_BUILD), headers={"Range": requested.group(0)})
    headers = {k: v for k, v in upstream.headers.items() if k.lower() in ("content-range", "etag", "accept-ranges")}
    return Response(upstream.content, status_code=upstream.status_code, headers=headers, media_type="application/octet-stream")


@app.post("/api/preview-style")
def preview_style(body: PackageConfig, theme: str, lang: str, base: str):
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(body.model_dump(), f)
        f.flush()
        style = subprocess.run(["node", ROOT / "pipeline" / "style" / "build_style.mjs", f.name, theme, lang, "-", base],
                               check=True, capture_output=True).stdout
    style = json.loads(style)
    if package.PLANET_URL and "://" in package.PLANET_URL:
        style["sources"]["protomaps"]["url"] = "pmtiles://" + package.PLANET_URL
    return style


@app.post("/api/estimate")
def estimate(body: PackageConfig):
    tiles = tile_count(body)
    if tiles > MAX_TILES:
        return {"rawMb": None, "mapMb": None, "assetsMb": ASSETS_MB, "tiles": tiles, "maxTiles": MAX_TILES}
    zoom = body.zoom
    key = (PREVIEW_BUILD, body.region.bbox, zoom.min, zoom.sourceMax)
    if len(raw_sizes) > MAX_ESTIMATE_CACHE:
        raw_sizes.clear()
    if key not in raw_sizes:
        result = subprocess.run(
            ["pmtiles", "extract", package.planet_url(PREVIEW_BUILD), str(WORK_DIR / "dry-run.pmtiles"),
             f"--bbox={','.join(str(v) for v in body.region.bbox)}", f"--minzoom={zoom.min}", f"--maxzoom={zoom.sourceMax}", "--dry-run"],
            capture_output=True, text=True)
        match = re.search(r"archive size of ([\d.]+) (\w+)", result.stderr + result.stdout)
        if not match:
            raise HTTPException(502, "size estimate failed")
        raw_sizes[key] = float(match.group(1)) * {"B": 1e-6, "kB": 1e-3, "KB": 1e-3, "MB": 1, "GB": 1e3}.get(match.group(2), 1)
    shrink = max(SHRINK_FLOOR, SHRINK_AT_ZERO_TOLERANCE - SHRINK_PER_PX * body.tolerancePx)
    return {"rawMb": round(raw_sizes[key], 1), "mapMb": round(raw_sizes[key] * shrink, 1), "assetsMb": ASSETS_MB,
            "tiles": tiles, "maxTiles": MAX_TILES}


def claim_job_slot(ip, job_id):
    key = f"ip-jobs:{ip}"
    running = [i.decode() for i in jobs.redis.smembers(key)
               if (job := queue.fetch_job(i.decode())) is not None and job.get_status() in ACTIVE]
    if len(running) >= MAX_JOBS_PER_IP:
        raise HTTPException(429, f"you already have {len(running)} package(s) being built, wait until they finish")
    jobs.redis.delete(key)
    jobs.redis.sadd(key, *running, job_id)
    jobs.redis.expire(key, 2 * jobs.JOB_TIMEOUT_S)


@app.post("/api/jobs")
def create_job(body: PackageConfig, request: Request):
    tiles = tile_count(body)
    if tiles > MAX_TILES:
        raise HTTPException(422, f"region × zoom range is {tiles:,} tiles, limit is {MAX_TILES:,}: shrink the area or lower the source max zoom")
    config = package.resolve(body.model_dump())
    zoom = config["zoom"]
    if not zoom["min"] <= zoom["max"] or zoom["sourceMax"] > zoom["max"]:
        raise HTTPException(422, "zoom must satisfy min <= max and sourceMax <= max")
    if not set(config["themes"]) <= set(OPTIONS["themes"]) or not set(config["languages"]) <= set(OPTIONS["languages"]):
        raise HTTPException(422, "unknown theme or language")
    for layer, choice in config["layers"].items():
        if layer not in OPTIONS["layers"] or (isinstance(choice, list) and not set(choice) <= set(OPTIONS["layers"][layer])):
            raise HTTPException(422, f"unknown layer or kind in {layer}")
    jobs.cleanup_storage()
    job_id = package.package_path(config, jobs.OUT_DIR).stem
    if jobs.stored_size(f"{job_id}.zip") is not None:
        jobs.touch(f"{job_id}.zip")
        return job_view(job_id)
    job = queue.fetch_job(job_id)
    if job is None or job.get_status() not in ACTIVE:
        if MAX_JOBS_PER_IP:
            claim_job_slot(request.client.host, job_id)
        if job is not None:
            job.delete()
        queue.enqueue(jobs.build, config, job_id=job_id, job_timeout=jobs.JOB_TIMEOUT_S + 60,
                      result_ttl=jobs.STORED_TTL_S, failure_ttl=jobs.STORED_TTL_S)
    return job_view(job_id)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str = JOB_ID):
    return job_view(job_id)


@app.get("/api/jobs/{job_id}/download")
def download(job_id: str = JOB_ID):
    if jobs.stored_size(f"{job_id}.zip") is None:
        raise HTTPException(404, "package not ready or expired")
    return jobs.download_response(f"{job_id}.zip")


app.mount("/basemap-assets", StaticFiles(directory=ASSETS_DIR), name="basemap-assets")
if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
