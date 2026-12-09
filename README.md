# pmtiles-packager

Builds a small, style-matched map package from the Protomaps planet build: pick a region, zoom range,
themes, languages and which layers/kinds to draw, and get a `.zip` with a shrunk `map.pmtiles`
plus the MapLibre styles, fonts and sprites that go with it.

Data the chosen styles never draw is removed from the tiles, so the package only works with its own styles.

## Run with Docker

```bash
docker compose up -d
```

Open http://localhost:8765. This starts the web app, one worker and Redis. Map data is read from
build.protomaps.com on demand, which is fine for occasional use.

For regular use, keep your own planet copy (~140 GB; updating needs room for two copies while the new one downloads):

```bash
./download-planet.sh
echo "PLANET_URL=/data/planet/planet.pmtiles" >> .env
docker compose up -d
```

Run the script again to update; then `docker compose restart api`.

Settings go in `.env` next to `compose.yaml`:

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8765` | Port of the web app |
| `WORKERS` | `1` | Packages built in parallel |
| `PLANET_URL` | Protomaps latest build | Planet file: a path inside the container (`/data/planet/...`) or an `https://` URL. A URL must allow CORS and range requests: the live preview reads it from the browser |
| `MAX_TILES` | `1000000` | Largest extract per package, counted over the region and `zoom.min`…`sourceMax` |
| `JOB_TIMEOUT_S` | `7200` | A package that takes longer fails |
| `MAX_JOBS_PER_IP` | `0` (no limit) | Packages one client IP may have queued or building at once. Set it on a public instance |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Behind a reverse proxy, the proxy's IP (or `*` if only the proxy can reach the app), so the client IP is read from `X-Forwarded-For` |
| `PACKAGE_TTL_S` | `3600` | Finished packages are kept this long after last use |
| `MAX_PACKAGES_GB` | `5` | Local package storage cap, oldest removed first |
| `MAX_RAW_GB` | `20` | Raw extract cache per worker |
| `S3_BUCKET` | empty | Store packages in an S3-compatible bucket (S3, Cloudflare R2…) instead of a local volume. Downloads redirect to presigned URLs; the bucket gets an expiry rule of `PACKAGE_TTL_S` rounded up to whole days |
| `S3_ENDPOINT`, `S3_PUBLIC_ENDPOINT` | AWS | Endpoint the app uses, and the one put into download links if browsers reach the bucket elsewhere |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` | | Bucket credentials |

## Development

Requires Python 3.11+, Node 20+, `git`, `curl`, Docker (for Redis) and the [`pmtiles` CLI](https://docs.protomaps.com/pmtiles/cli).

```bash
python3 -m venv .venv && .venv/bin/pip install -r pipeline/requirements.txt -r backend/requirements.txt
(cd pipeline/style && npm install)
(cd frontend && npm install && npm run build)
docker create --name pmp-redis -p 16379:6379 redis:7-alpine
./dev.sh
```

`dev.sh` starts Redis, a worker and the API on http://localhost:8765. For frontend work run `npm run dev` in
`frontend/` (hot reload on http://localhost:5173, proxies `/api` to 8765).

Command line, no server needed:

```bash
.venv/bin/python pipeline/package.py pipeline/examples/luxembourg.json
```

Output: `out/map-<hash>.zip`. The same config (and build) is served from `out/` without rebuilding.
Raw extracts and `basemaps-assets` are cached in `work/`.

## Config

```json
{
  "build": "20261201",
  "region": { "bbox": [5.73, 49.44, 6.53, 50.19] },
  "zoom": { "min": 5, "max": 13, "sourceMax": 10 },
  "themes": ["light", "dark"],
  "languages": ["en"],
  "layers": { "landuse": ["forest", "wood"], "pois": "none" },
  "tolerancePx": 0.5
}
```

| Field | Meaning |
|---|---|
| `build` | Protomaps build date. Omit for the latest |
| `region.bbox` | `[minLon, minLat, maxLon, maxLat]` |
| `zoom.min` / `zoom.max` | Zoom range the app allows |
| `zoom.sourceMax` | Highest zoom stored in the file; MapLibre overzooms above it. Biggest size lever |
| `themes` | `light`, `dark`, `white`, `grayscale`, `black` |
| `languages` | Label languages, e.g. `en`, `tr`. One style per theme × language |
| `layers` | Per source-layer: `"all"` (default), `"none"`, or a list of `kind` values to draw |
| `tolerancePx` | 0–2. Max on-screen shift of simplified edges at `sourceMax + 2`. 0 = only drop undrawn data, 0.5 = balanced, 1 = aggressive |

Source-layers and `kind` values: https://docs.protomaps.com/basemaps/layers

## License

Code: MIT, see `LICENSE`. Generated packages carry their own data and asset licenses (ODbL, BSD-3-Clause, OFL); see the README inside each package.
