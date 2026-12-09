#!/bin/sh
set -e
cd "$(dirname "$0")"
mkdir -p planet
BUILD=$(curl -fsSL https://build-metadata.protomaps.dev/builds.json | sed 's/.*"key": *"\([0-9]*\)\.pmtiles".*/\1/')
if [ -f "planet/$BUILD.pmtiles" ]; then
  echo "planet/$BUILD.pmtiles is already the latest build"
  exit 0
fi
curl -fL -C - -o "planet/$BUILD.part" "https://build.protomaps.com/$BUILD.pmtiles"
mv "planet/$BUILD.part" "planet/$BUILD.pmtiles"
ln -sfn "$BUILD.pmtiles" planet/planet.pmtiles
find planet -name '*.pmtiles' ! -name "$BUILD.pmtiles" ! -name planet.pmtiles -delete
echo "planet/$BUILD.pmtiles ready. With PLANET_URL=/data/planet/planet.pmtiles in .env, run: docker compose up -d && docker compose restart api"
