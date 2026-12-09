import argparse
import gzip
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from multiprocessing import Pool

import numpy as np
import shapely
from pmtiles.reader import MmapSource, Reader
from pmtiles.tile import Compression, TileType, deserialize_directory, tileid_to_zxy
from pmtiles.writer import Writer


def read_varint(buf, pos):
    result = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def write_varint(n, out):
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def iter_fields(buf, start=0, end=None):
    pos = start
    end = len(buf) if end is None else end
    while pos < end:
        fstart = pos
        key, pos = read_varint(buf, pos)
        field, wtype = key >> 3, key & 7
        if wtype == 0:
            val, pos = read_varint(buf, pos)
        elif wtype == 2:
            ln, pos = read_varint(buf, pos)
            val = (pos, pos + ln)
            pos += ln
        elif wtype == 1:
            val = (pos, pos + 8)
            pos += 8
        elif wtype == 5:
            val = (pos, pos + 4)
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wtype}")
        yield field, wtype, fstart, pos, val


def put_bytes_field(out, field, payload):
    write_varint((field << 3) | 2, out)
    write_varint(len(payload), out)
    out += payload


def decode_packed(buf, start, end):
    a = np.frombuffer(buf, dtype=np.uint8, count=end - start, offset=start)
    if a.size == 0:
        return np.zeros(0, dtype=np.int64)
    ends = np.flatnonzero(a < 0x80)
    starts = np.empty_like(ends)
    starts[0] = 0
    starts[1:] = ends[:-1] + 1
    group = np.repeat(np.arange(ends.size), ends - starts + 1)
    shift = (np.arange(a.size) - starts[group]) * 7
    vals = (a & 0x7F).astype(np.uint64) << shift.astype(np.uint64)
    return np.add.reduceat(vals, starts).astype(np.int64)


def encode_packed(vals):
    v = np.asarray(vals, dtype=np.uint64)
    if v.size == 0:
        return b""
    nbytes = np.ones(v.size, dtype=np.int64)
    t = v >> np.uint64(7)
    while t.any():
        nbytes += t > 0
        t >>= np.uint64(7)
    total = int(nbytes.sum())
    out = np.empty(total, dtype=np.uint8)
    offs = np.concatenate(([0], np.cumsum(nbytes)[:-1]))
    rem = v.copy()
    for k in range(int(nbytes.max())):
        live = nbytes > k
        idx = offs[live] + k
        chunk = (rem[live] & np.uint64(0x7F)).astype(np.uint8)
        more = nbytes[live] > k + 1
        out[idx] = chunk | (more.astype(np.uint8) << 7)
        rem[live] >>= np.uint64(7)
    return out.tobytes()


def unzig(a):
    return (a >> 1) ^ -(a & 1)


def zig(a):
    return (a << 1) ^ (a >> 63)


MOVE_TO, LINE_TO, CLOSE_PATH = 1, 2, 7
GEOM_POINT, GEOM_LINE, GEOM_POLYGON = 1, 2, 3
TYPE_NAMES = {GEOM_POINT: "Point", GEOM_LINE: "LineString", GEOM_POLYGON: "Polygon"}


def decode_geometry(ints):
    parts = []
    n = ints.size
    i = 0
    cx = cy = 0
    cur = None
    while i < n:
        cmd = int(ints[i]) & 7
        cnt = int(ints[i]) >> 3
        i += 1
        if cmd == CLOSE_PATH:
            cur[1] = True
            continue
        d = unzig(ints[i:i + 2 * cnt]).reshape(-1, 2)
        i += 2 * cnt
        xy = np.cumsum(d, axis=0) + (cx, cy)
        cx, cy = int(xy[-1, 0]), int(xy[-1, 1])
        if cmd == MOVE_TO:
            for row in xy:
                cur = [row.reshape(1, 2), False]
                parts.append(cur)
        elif cmd == LINE_TO:
            cur[0] = np.vstack((cur[0], xy))
        else:
            raise ValueError(f"unknown geometry command {cmd}")
    return parts


def encode_geometry(gtype, parts):
    chunks = []
    cx = cy = 0
    for xy, closed in parts:
        prev = np.vstack(((cx, cy), xy[:-1]))
        dz = zig(xy - prev).ravel()
        if gtype == GEOM_POINT:
            chunks.append(np.array([(len(xy) << 3) | MOVE_TO], dtype=np.int64))
            chunks.append(dz)
        else:
            chunks.append(np.array([(1 << 3) | MOVE_TO], dtype=np.int64))
            chunks.append(dz[:2])
            if len(xy) > 1:
                chunks.append(np.array([((len(xy) - 1) << 3) | LINE_TO], dtype=np.int64))
                chunks.append(dz[2:])
            if closed:
                chunks.append(np.array([(1 << 3) | CLOSE_PATH], dtype=np.int64))
        cx, cy = int(xy[-1, 0]), int(xy[-1, 1])
    return encode_packed(np.concatenate(chunks))


def ring_area2(xy):
    x, y = xy[:, 0], xy[:, 1]
    return float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


def dedupe_consecutive(xy):
    if len(xy) < 2:
        return xy
    keep = np.ones(len(xy), dtype=bool)
    keep[1:] = np.any(xy[1:] != xy[:-1], axis=1)
    return xy[keep]


class Unknown(Exception):
    pass


LEGACY_CMP = {"==", "!=", "<", "<=", ">", ">="}


def cmp(op, a, b):
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if a is None or b is None:
        return False
    num = (int, float)
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    if isinstance(a, num) != isinstance(b, num):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def legacy_get(key, feat):
    if key == "$type":
        return feat["$type"]
    if key == "$id":
        raise Unknown("$id")
    return feat["props"].get(key)


def ev(e, feat, zoom):
    if not isinstance(e, list):
        return e
    if not e:
        raise Unknown("empty")
    op = e[0]
    props = feat["props"]
    if op in LEGACY_CMP and len(e) == 3 and isinstance(e[1], str) and not isinstance(e[2], list):
        a = legacy_get(e[1], feat)
        if op != "!=" and a is None:
            return False
        return cmp(op, a, e[2])
    if op in LEGACY_CMP:
        return cmp(op, ev(e[1], feat, zoom), ev(e[2], feat, zoom))
    if op == "in" and isinstance(e[1], str) and (len(e) > 3 or not isinstance(e[2], list)):
        return legacy_get(e[1], feat) in e[2:]
    if op == "!in":
        return legacy_get(e[1], feat) not in e[2:]
    if op == "in":
        needle = ev(e[1], feat, zoom)
        hay = ev(e[2], feat, zoom)
        if hay is None:
            return False
        if isinstance(hay, str):
            return isinstance(needle, str) and needle in hay
        return needle in hay
    if op == "has":
        if len(e) != 2 or not isinstance(e[1], str):
            raise Unknown("has object")
        return e[1] in props
    if op == "!has":
        return e[1] not in props
    if op == "all":
        return all(ev(x, feat, zoom) for x in e[1:])
    if op == "any":
        return any(ev(x, feat, zoom) for x in e[1:])
    if op == "none":
        return not any(ev(x, feat, zoom) for x in e[1:])
    if op == "!":
        return not ev(e[1], feat, zoom)
    if op == "get":
        if len(e) != 2:
            raise Unknown("get object")
        return props.get(e[1])
    if op == "literal":
        return e[1]
    if op == "zoom":
        return zoom
    if op == "geometry-type":
        return feat["$type"]
    if op in ("+", "*"):
        vals = [ev(x, feat, zoom) for x in e[1:]]
        if any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in vals):
            raise Unknown("arith on non-number")
        return sum(vals) if op == "+" else math.prod(vals)
    if op == "-":
        vals = [ev(x, feat, zoom) for x in e[1:]]
        return -vals[0] if len(vals) == 1 else vals[0] - vals[1]
    if op == "length":
        v = ev(e[1], feat, zoom)
        if v is None:
            raise Unknown("length of null")
        return len(v)
    if op == "coalesce":
        for x in e[1:]:
            v = ev(x, feat, zoom)
            if v is not None:
                return v
        return None
    if op == "to-number":
        v = ev(e[1], feat, zoom)
        try:
            return float(v)
        except (TypeError, ValueError):
            raise Unknown("to-number")
    if op == "match":
        v = ev(e[1], feat, zoom)
        rest = e[2:]
        for k in range(0, len(rest) - 1, 2):
            labels = rest[k] if isinstance(rest[k], list) else [rest[k]]
            if v in labels:
                return ev(rest[k + 1], feat, zoom)
        return ev(rest[-1], feat, zoom)
    if op == "case":
        rest = e[1:]
        for k in range(0, len(rest) - 1, 2):
            if ev(rest[k], feat, zoom):
                return ev(rest[k + 1], feat, zoom)
        return ev(rest[-1], feat, zoom)
    raise Unknown(op)


def filter_passes(flt, feat, zoom):
    if flt is None:
        return True
    try:
        return bool(ev(flt, feat, zoom))
    except Unknown:
        return True
    except (TypeError, IndexError, KeyError):
        return True


def collect_keys(node, into, in_filter=False):
    if isinstance(node, dict):
        for v in node.values():
            collect_keys(v, into, in_filter)
        return
    if isinstance(node, str):
        if "{" in node:
            for part in node.split("{")[1:]:
                if "}" in part:
                    into.add(part.split("}")[0])
        return
    if not isinstance(node, list) or not node:
        return
    op = node[0]
    if op in ("get", "has", "!has") and len(node) >= 2 and isinstance(node[1], str):
        into.add(node[1])
    elif in_filter and isinstance(op, str) and len(node) >= 2 and isinstance(node[1], str) and (
            op in LEGACY_CMP or op in ("in", "!in")):
        into.add(node[1])
    for x in node[1:]:
        collect_keys(x, into, in_filter)


def load_style(path, source):
    with open(path) as f:
        style = json.load(f)
    layers = style["layers"] if isinstance(style, dict) else style
    by_source_layer = defaultdict(list)
    for l in layers:
        if l.get("source") != source or "source-layer" not in l:
            continue
        if (l.get("layout") or {}).get("visibility") == "none":
            continue
        filter_keys = set()
        collect_keys(l.get("filter"), filter_keys, in_filter=True)
        draw_keys = set()
        collect_keys(l.get("layout"), draw_keys)
        collect_keys(l.get("paint"), draw_keys)
        by_source_layer[l["source-layer"]].append({
            "id": l["id"],
            "filter": l.get("filter"),
            "minzoom": l.get("minzoom", 0),
            "maxzoom": l.get("maxzoom", 24),
            "filter_keys": filter_keys,
            "draw_keys": draw_keys,
        })
    out = {}
    for name, ls in by_source_layer.items():
        always = set().union(*(l["filter_keys"] for l in ls))
        out[name] = {"layers": ls, "always_keys": always}
    return out


def decode_value(buf, s, e):
    for f, w, _, _, v in iter_fields(buf, s, e):
        if f == 1:
            return buf[v[0]:v[1]].decode("utf-8", "replace")
        if f == 2:
            return float(np.frombuffer(buf, dtype="<f4", count=1, offset=v[0])[0])
        if f == 3:
            return float(np.frombuffer(buf, dtype="<f8", count=1, offset=v[0])[0])
        if f == 4:
            return v - (1 << 64) if v >= (1 << 63) else v
        if f == 5:
            return v
        if f == 6:
            return (v >> 1) ^ -(v & 1)
        if f == 7:
            return bool(v)
    return None


CFG = {}
STATS_KEYS = ("bytes_in", "bytes_out", "feat_in", "feat_out", "vert_in", "vert_out")


def init_worker(cfg):
    CFG.update(cfg)
    CFG["style"] = load_style(cfg["style_path"], cfg["source"])


def display_range(z):
    if z >= CFG["source_max_zoom"]:
        return max(z, CFG["view_min_zoom"]), max(CFG["view_max_zoom"], z)
    return z, z + 1


def sample_zooms(lo, hi):
    if hi <= lo:
        return []
    zs = {lo, hi - 1e-3}
    k = math.floor(lo * 2) / 2
    while k < hi:
        if k >= lo:
            zs.add(k)
        k += 0.5
    return sorted(zs)


def feature_layers(style_layers, feat, zlo, zhi):
    hits = []
    for l in style_layers:
        lo = max(zlo, l["minzoom"])
        hi = min(zhi, l["maxzoom"])
        if hi <= lo:
            continue
        for zz in sample_zooms(lo, hi):
            if filter_passes(l["filter"], feat, zz):
                hits.append(l)
                break
    return hits


def process_geometry(gtype, parts, scale, tol, min_area, min_len):
    if gtype == GEOM_POINT:
        out = []
        for xy, closed in parts:
            out.append((np.rint(xy * scale).astype(np.int64) if scale != 1 else xy, closed))
        return out

    jobs = []
    for xy, closed in parts:
        q = np.rint(xy * scale).astype(np.int64) if scale != 1 else xy
        q = dedupe_consecutive(q)
        if gtype == GEOM_POLYGON:
            if len(q) > 1 and np.array_equal(q[0], q[-1]):
                q = q[:-1]
            sign = ring_area2(xy)
            jobs.append([q, closed, sign])
        else:
            jobs.append([q, closed, 0.0])

    if tol > 0:
        idx_line = [k for k, j in enumerate(jobs) if len(j[0]) >= 3]
        if idx_line:
            coords = []
            for k in idx_line:
                q = jobs[k][0]
                coords.append(np.vstack((q, q[:1])) if gtype == GEOM_POLYGON else q)
            lengths = np.fromiter((len(c) for c in coords), dtype=np.int64, count=len(coords))
            flat = np.vstack(coords).astype(np.float64)
            ids = np.repeat(np.arange(len(coords)), lengths)
            simp = shapely.simplify(shapely.linestrings(flat, indices=ids), tol, preserve_topology=False)
            out_xy, out_idx = shapely.get_coordinates(simp, return_index=True)
            splits = np.searchsorted(out_idx, np.arange(1, len(coords)))
            for k, new in zip(idx_line, np.split(out_xy, splits)):
                new = new.astype(np.int64)
                if gtype == GEOM_POLYGON:
                    new = new[:-1]
                jobs[k][0] = new

    out = []
    if gtype == GEOM_LINE:
        for q, closed, _ in jobs:
            if len(q) < 2:
                continue
            seg = np.diff(q, axis=0).astype(np.float64)
            if np.hypot(seg[:, 0], seg[:, 1]).sum() < min_len:
                continue
            out.append((q, closed))
        return out

    keep_outer = False
    for q, closed, sign in jobs:
        is_outer = sign > 0
        if len(q) < 3:
            if is_outer:
                keep_outer = False
            continue
        a = ring_area2(q)
        ok = a != 0 and (a > 0) == is_outer and abs(a) / 2 >= min_area
        if is_outer:
            keep_outer = ok
            if ok:
                out.append((q, True))
        elif keep_outer and ok:
            out.append((q, True))
    return out


def process_tile(task):
    z, data = task
    st = dict.fromkeys(STATS_KEYS, 0)
    st["bytes_in"] = len(data)
    raw = gzip.decompress(data) if CFG["compression"] == Compression.GZIP else data
    zlo, zhi = display_range(z)
    style = CFG["style"]
    out = bytearray()
    per_layer = defaultdict(lambda: [0, 0])

    for field, wtype, fs, fe, val in iter_fields(raw):
        if field != 3 or wtype != 2:
            out += raw[fs:fe]
            continue
        ls, le = val
        name, extent, version = None, 4096, 2
        keys, values, feats = [], [], []
        for f2, w2, s2, e2, v2 in iter_fields(raw, ls, le):
            if f2 == 1:
                name = raw[v2[0]:v2[1]].decode("utf-8", "replace")
            elif f2 == 5:
                extent = v2
            elif f2 == 15:
                version = v2
            elif f2 == 3:
                keys.append(raw[v2[0]:v2[1]].decode("utf-8", "replace"))
            elif f2 == 4:
                values.append(raw[v2[0]:v2[1]])
            elif f2 == 2:
                feats.append(v2)
        st["feat_in"] += len(feats)
        sty = style.get(name)
        if sty is None:
            per_layer[name][0] += len(feats)
            continue

        cache_vals = {}
        tile_px = 512 * 2 ** (min(zhi, CFG["quality_zoom"]) - z)
        unit_px = tile_px / extent
        new_extent = extent
        if CFG["grid_px"] > 0:
            while new_extent > 256 and (extent / (new_extent / 2)) * unit_px <= CFG["grid_px"] + 1e-9:
                new_extent //= 2
        scale = new_extent / extent
        new_unit_px = tile_px / new_extent
        tol = CFG["tolerance_px"] / new_unit_px
        min_area = CFG["min_area_px"] / new_unit_px ** 2
        min_len = CFG["min_length_px"] / new_unit_px

        out_keys, out_key_idx = [], {}
        out_vals, out_val_idx = [], {}
        layer_feats = []
        for fs3, fe3 in feats:
            fid = None
            tags = None
            gtype = 0
            geom = None
            for f3, w3, s3, e3, v3 in iter_fields(raw, fs3, fe3):
                if f3 == 1:
                    fid = v3
                elif f3 == 2:
                    tags = v3
                elif f3 == 3:
                    gtype = v3
                elif f3 == 4:
                    geom = v3
            props = {}
            tag_pairs = []
            if tags is not None:
                t = decode_packed(raw, tags[0], tags[1])
                for i in range(0, len(t) - 1, 2):
                    k, vi = keys[int(t[i])], int(t[i + 1])
                    if vi not in cache_vals:
                        vb = values[vi]
                        cache_vals[vi] = decode_value(vb, 0, len(vb))
                    props[k] = cache_vals[vi]
                    tag_pairs.append((k, vi))
            feat = {"props": props, "$type": TYPE_NAMES.get(gtype)}
            hits = feature_layers(sty["layers"], feat, zlo, zhi)
            if not hits or geom is None:
                continue
            keep_keys = set(sty["always_keys"])
            for l in hits:
                keep_keys |= l["draw_keys"]

            ints = decode_packed(raw, geom[0], geom[1])
            parts = decode_geometry(ints)
            st["vert_in"] += sum(len(p[0]) for p in parts)
            parts = process_geometry(gtype, parts, scale, tol, min_area, min_len)
            if not parts:
                continue
            st["vert_out"] += sum(len(p[0]) for p in parts)

            ftags = []
            for k, vi in tag_pairs:
                if k not in keep_keys:
                    continue
                if k not in out_key_idx:
                    out_key_idx[k] = len(out_keys)
                    out_keys.append(k)
                vb = values[vi]
                if vb not in out_val_idx:
                    out_val_idx[vb] = len(out_vals)
                    out_vals.append(vb)
                ftags += [out_key_idx[k], out_val_idx[vb]]

            fb = bytearray()
            if CFG["keep_ids"] and fid is not None:
                write_varint(1 << 3, fb)
                write_varint(fid, fb)
            if ftags:
                put_bytes_field(fb, 2, encode_packed(ftags))
            write_varint(3 << 3, fb)
            write_varint(gtype, fb)
            put_bytes_field(fb, 4, encode_geometry(gtype, parts))
            layer_feats.append(bytes(fb))

        st["feat_out"] += len(layer_feats)
        per_layer[name][0] += len(feats)
        per_layer[name][1] += len(layer_feats)
        if not layer_feats:
            continue
        lb = bytearray()
        write_varint((15 << 3), lb)
        write_varint(version, lb)
        put_bytes_field(lb, 1, name.encode())
        for fb in layer_feats:
            put_bytes_field(lb, 2, fb)
        for k in out_keys:
            put_bytes_field(lb, 3, k.encode())
        for vb in out_vals:
            put_bytes_field(lb, 4, vb)
        write_varint((5 << 3), lb)
        write_varint(new_extent, lb)
        put_bytes_field(out, 3, bytes(lb))

    if not out:
        return z, None, st, dict(per_layer)
    new = bytes(out)
    if CFG["compression"] == Compression.GZIP:
        new = gzip.compress(new, compresslevel=9, mtime=0)
    st["bytes_out"] = len(new)
    return z, new, st, dict(per_layer)


def collect_entries(get_bytes, header):
    out = []

    def walk(off, ln):
        for e in deserialize_directory(get_bytes(off, ln)):
            if e.run_length > 0:
                out.append((e.tile_id, e.offset, e.length, e.run_length))
            else:
                walk(header["leaf_directory_offset"] + e.offset, e.length)

    walk(header["root_offset"], header["root_length"])
    out.sort()
    return out


def mb(n):
    return f"{n / 1e6:.1f} MB"


def main():
    ap = argparse.ArgumentParser(description="Style-aware PMTiles (MVT) shrinker.")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--style", required=True, help="style JSON (full style or layers array)")
    ap.add_argument("--source", default="protomaps", help="style source id that reads this file")
    ap.add_argument("--view-min-zoom", type=float, default=0)
    ap.add_argument("--view-max-zoom", type=float, default=24,
                    help="highest map zoom the app allows; bounds what overzoomed max-zoom tiles must contain")
    ap.add_argument("--quality-zoom", type=float, default=24,
                    help="pixel budgets below are measured at min(this, highest zoom the tile is drawn)")
    ap.add_argument("--tolerance-px", type=float, default=0.5, help="Douglas-Peucker tolerance in screen px")
    ap.add_argument("--grid-px", type=float, default=0.5, help="max coordinate grid step in screen px (0 = keep extent)")
    ap.add_argument("--min-area-px", type=float, default=1.0, help="drop polygon parts/holes below this many px^2")
    ap.add_argument("--min-length-px", type=float, default=0.5, help="drop line parts shorter than this many px")
    ap.add_argument("--keep-ids", action="store_true")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    args = ap.parse_args()

    if os.path.abspath(args.input) == os.path.abspath(args.output):
        sys.exit("input and output must differ")

    t0 = time.time()
    tmp_out = args.output + ".part"
    with open(args.input, "rb") as fin:
        get_bytes = MmapSource(fin)
        reader = Reader(get_bytes)
        header = reader.header()
        metadata = reader.metadata()
        if header["tile_type"] != TileType.MVT:
            sys.exit(f"not an MVT archive: tile_type={header['tile_type']}")
        if header["tile_compression"] not in (Compression.GZIP, Compression.NONE):
            sys.exit(f"unsupported tile compression {header['tile_compression']}")

        entries = collect_entries(get_bytes, header)
        uses = Counter(e[1] for e in entries)
        firsts, seen = [], set()
        for tid, off, ln, _ in entries:
            if off not in seen:
                seen.add(off)
                firsts.append((tid, off, ln))
        print(f"{len(entries)} entries, {len(firsts)} unique tiles, z{header['min_zoom']}-{header['max_zoom']}", flush=True)

        cfg = {
            "style_path": args.style,
            "source": args.source,
            "compression": header["tile_compression"],
            "source_max_zoom": header["max_zoom"],
            "view_min_zoom": args.view_min_zoom,
            "view_max_zoom": args.view_max_zoom,
            "quality_zoom": args.quality_zoom,
            "tolerance_px": args.tolerance_px,
            "grid_px": args.grid_px,
            "min_area_px": args.min_area_px,
            "min_length_px": args.min_length_px,
            "keep_ids": args.keep_ids,
        }
        style = load_style(args.style, args.source)
        print("style source-layers:", ", ".join(sorted(style)))

        def tasks():
            base = header["tile_data_offset"]
            for tid, off, ln in firsts:
                yield tileid_to_zxy(tid)[0], get_bytes(base + off, ln)

        per_zoom = defaultdict(lambda: dict.fromkeys(STATS_KEYS, 0))
        per_layer = defaultdict(lambda: [0, 0])
        cache = {}
        done = 0
        with open(tmp_out, "wb") as fout, Pool(args.workers, initializer=init_worker, initargs=(cfg,)) as pool:
            writer = Writer(fout)
            results = pool.imap(process_tile, tasks(), chunksize=4)
            for tid, off, ln, run in entries:
                if off in cache:
                    new = cache[off]
                else:
                    z, new, st, pl = next(results)
                    for k, v in st.items():
                        per_zoom[z][k] += v
                    for k, (a, b) in pl.items():
                        per_layer[k][0] += a
                        per_layer[k][1] += b
                    if uses[off] > 1:
                        cache[off] = new
                    done += 1
                    if done % max(1, len(firsts) // 50) == 0:
                        print(f"  {done}/{len(firsts)} tiles ({time.time() - t0:.0f}s)", flush=True)
                if new is None:
                    continue
                for k in range(run):
                    writer.write_tile(tid + k, new)
            meta = dict(metadata)
            meta["description"] = (metadata.get("description", "") + " (optimized for style)").strip()
            for vl in meta.get("vector_layers", []):
                if vl.get("id") in style:
                    allowed = set(style[vl["id"]]["always_keys"]).union(
                        *(l["draw_keys"] for l in style[vl["id"]]["layers"]))
                    vl["fields"] = {k: v for k, v in vl.get("fields", {}).items() if k in allowed}
            meta["vector_layers"] = [vl for vl in meta.get("vector_layers", []) if vl.get("id") in style]
            writer.finalize(dict(header), meta)
    os.replace(tmp_out, args.output)

    print()
    print(f"{'zoom':>4} {'before':>10} {'after':>10} {'saved':>7} {'features':>21} {'vertices':>25}")
    for z in sorted(per_zoom):
        s = per_zoom[z]
        gain = (1 - s["bytes_out"] / s["bytes_in"]) * 100 if s["bytes_in"] else 0
        print(f"{z:>4} {mb(s['bytes_in']):>10} {mb(s['bytes_out']):>10} {gain:>6.1f}% "
              f"{s['feat_in']:>10,}>{s['feat_out']:<10,} {s['vert_in']:>12,}>{s['vert_out']:<12,}")
    print()
    for k, (a, b) in sorted(per_layer.items(), key=lambda kv: -kv[1][0]):
        print(f"  {k:12} features {a:>10,} -> {b:>10,}")
    i, o = os.path.getsize(args.input), os.path.getsize(args.output)
    print(f"\n{mb(i)} -> {mb(o)} ({(1 - o / i) * 100:.1f}% smaller) in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
