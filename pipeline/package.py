import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILDS_URL = "https://build-metadata.protomaps.dev/builds.json"
BUILD_URL = "https://build.protomaps.com/{}.pmtiles"
ASSETS_REPO = "https://github.com/protomaps/basemaps-assets"
PLANET_URL = os.environ.get("PLANET_URL")

PACKAGE_README = """# Map package

## Files

| File | What it is |
|---|---|
| `map.pmtiles` | Vector tiles for your region and zoom range. Everything the styles below never draw was removed. |
| {style_rows} |
| `fonts/`, `sprites/` | Label glyphs and icons the styles reference. |
| `config.json` | The choices this package was built from (region, zoom, themes, languages, layers, tolerance). A record, not a style; feed it back to the packager to rebuild the same package. |

## Important

`map.pmtiles` only contains what these styles draw. Use one of the `style-*.json` files as your map style.
If your app builds its own style instead (for example with `@protomaps/basemaps` `layers(...)`), it must use
the same theme, language and layer choices as `config.json`. Anything else draws nothing, silently: MapLibre
does not report missing data.

## Use with MapLibre

Serve this folder over HTTP (the server must support range requests; most static servers do), then:

```js
import maplibregl from "maplibre-gl";
import {{ Protocol }} from "pmtiles";

maplibregl.addProtocol("pmtiles", new Protocol().tile);

const BASE = "https://your-host/path-to-this-folder/";
const style = await (await fetch(BASE + "{first_style}")).json();
style.sources.protomaps.url = "pmtiles://" + BASE + "map.pmtiles";
style.glyphs = BASE + style.glyphs;
style.sprite = BASE + style.sprite;

new maplibregl.Map({{ container: "map", style }});
```

The styles use relative URLs (`pmtiles://map.pmtiles`, `fonts/...`, `sprites/...`), which is why the base URL
is prefixed above. More: https://docs.protomaps.com/pmtiles/maplibre

## Licenses and attribution

| Part | License | What it asks of you |
|---|---|---|
| `map.pmtiles` | Map data © OpenStreetMap contributors, [ODbL](https://www.openstreetmap.org/copyright) | Show "© OpenStreetMap" on the map (the styles already do). If you publish a changed version of the data itself, share it under ODbL |
| `style-*.json`, `sprites/` | [Protomaps basemaps](https://github.com/protomaps/basemaps), BSD-3-Clause | Keep the "Protomaps" credit |
| `fonts/` | Noto, [SIL Open Font License](https://openfontlicense.org) | Nothing while bundled as-is |
"""


def remaining(deadline):
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def run(*cmd, deadline=None):
    print("$", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, timeout=remaining(deadline))


def planet_url(build):
    return PLANET_URL or BUILD_URL.format(build)


def latest_build():
    if PLANET_URL:
        return Path(os.path.realpath(PLANET_URL) if "://" not in PLANET_URL else PLANET_URL).stem
    builds = subprocess.run(["curl", "-fsSL", BUILDS_URL], check=True, capture_output=True).stdout
    return json.loads(builds)[-1]["key"].removesuffix(".pmtiles")


def short_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def extract(config, work, deadline):
    bbox = ",".join(str(v) for v in config["region"]["bbox"])
    zoom = config["zoom"]
    raw = work / f"raw-{short_hash([config['build'], bbox, zoom['min'], zoom['sourceMax']])}.pmtiles"
    if raw.exists():
        raw.touch()
    else:
        part = raw.with_suffix(".part")
        try:
            run("pmtiles", "extract", planet_url(config["build"]), part,
                f"--bbox={bbox}", f"--minzoom={int(zoom['min'])}", f"--maxzoom={zoom['sourceMax']}", deadline=deadline)
            part.rename(raw)
        finally:
            part.unlink(missing_ok=True)
    return raw


def build_styles(config, config_path, pkg, deadline):
    styles = []
    for theme in config["themes"]:
        for lang in config["languages"]:
            out = pkg / f"style-{theme}-{lang}.json"
            run("node", ROOT / "style" / "build_style.mjs", config_path, theme, lang, out, deadline=deadline)
            styles.append(json.loads(out.read_text()))
    return styles


def optimize(config, raw, combined_style, out, on_fraction, deadline):
    zoom = config["zoom"]
    tol = config["tolerancePx"]
    cmd = [sys.executable, "-I", ROOT / "optimize.py", raw, out, "--style", combined_style,
           "--view-min-zoom", zoom["min"], "--view-max-zoom", zoom["max"], "--quality-zoom", zoom["sourceMax"] + 2,
           "--tolerance-px", tol, "--grid-px", tol, "--min-length-px", tol, "--min-area-px", (2 * tol) ** 2]
    with subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, text=True) as proc:
        timer = threading.Timer(remaining(deadline), proc.kill) if deadline is not None else None
        if timer:
            timer.start()
        for line in proc.stdout:
            match = re.match(r"\s+(\d+)/(\d+) tiles", line)
            if match:
                on_fraction(int(match.group(1)) / int(match.group(2)))
    if timer:
        timer.cancel()
    if proc.returncode and remaining(deadline) == 0:
        raise subprocess.TimeoutExpired("optimize.py", 0)
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, "optimize.py")
    run("pmtiles", "verify", out, deadline=deadline)


def ensure_assets(work):
    assets = Path(work) / "basemaps-assets"
    if not assets.exists():
        run("git", "clone", "--depth", "1", "--quiet", ASSETS_REPO, assets)
    return assets


def copy_assets(config, styles, work, pkg):
    assets = ensure_assets(work)
    text = json.dumps([layer.get("layout", {}) for style in styles for layer in style["layers"]])
    for font in sorted((assets / "fonts").iterdir()):
        if f'"{font.name}"' in text:
            shutil.copytree(font, pkg / "fonts" / font.name)
    (pkg / "sprites").mkdir()
    for theme in config["themes"]:
        for sprite in (assets / "sprites" / "v4").glob(f"{theme}*"):
            shutil.copy(sprite, pkg / "sprites" / sprite.name)


def resolve(config):
    return {**config, "build": latest_build() if PLANET_URL else config.get("build") or latest_build()}


def package_path(config, out_dir):
    return Path(out_dir) / f"map-{short_hash(config)}.zip"


def build_package(config, out_dir, work, report=lambda step, progress: print(f"[{progress:4.0%}] {step}"), deadline=None):
    out_dir, work = Path(out_dir), Path(work)
    out_dir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    zip_path = package_path(config, out_dir)
    if zip_path.exists():
        return zip_path

    pkg = work / zip_path.stem
    combined = work / f"{zip_path.stem}-combined-style.json"
    shutil.rmtree(pkg, ignore_errors=True)
    pkg.mkdir()
    try:
        config_path = pkg / "config.json"
        config_path.write_text(json.dumps(config, indent=2))

        report("extract", 0.0)
        raw = extract(config, work, deadline)
        report("styles", 0.35)
        styles = build_styles(config, config_path, pkg, deadline)
        combined.write_text(json.dumps([layer for style in styles for layer in style["layers"]]))
        report("optimize", 0.4)
        optimize(config, raw, combined, pkg / "map.pmtiles", lambda f: report("optimize", 0.4 + 0.5 * f), deadline)
        report("assets", 0.9)
        copy_assets(config, styles, work, pkg)
        style_names = sorted(p.name for p in pkg.glob("style-*.json"))
        (pkg / "README.md").write_text(PACKAGE_README.format(
            style_rows=" |\n| ".join(f"`{name}` | MapLibre style ({name[6:-5].replace('-', ' theme, ', 1)} labels)" for name in style_names),
            first_style=style_names[0]))

        report("zip", 0.95)
        part = zip_path.with_name(zip_path.stem + "-part")
        shutil.make_archive(str(part), "zip", pkg)
        part.with_suffix(".zip").rename(zip_path)
    finally:
        shutil.rmtree(pkg, ignore_errors=True)
        combined.unlink(missing_ok=True)
    return zip_path


def main():
    ap = argparse.ArgumentParser(description="Build a style-matched, shrunk PMTiles map package.")
    ap.add_argument("config")
    ap.add_argument("--out", default="out")
    ap.add_argument("--work", default="work")
    args = ap.parse_args()

    zip_path = build_package(resolve(json.loads(Path(args.config).read_text())), args.out, args.work)
    print(f"\npackage {zip_path.stat().st_size / 1e6:.1f} MB: {zip_path}")


if __name__ == "__main__":
    main()
