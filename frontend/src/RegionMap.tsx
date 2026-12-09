import React from "react";
import maplibregl from "maplibre-gl";
import type { LayerSpecification, StyleSpecification } from "maplibre-gl";
import { Protocol } from "pmtiles";
import "maplibre-gl/dist/maplibre-gl.css";

import type { Bbox } from "./types";

const BASE_STYLE = "https://demotiles.maplibre.org/style.json";
const SOURCE_ID = "region";
const REGION_COLOR = "#e8590c";
const FIT_PADDING = 48;

const REGION_LAYERS: LayerSpecification[] = [
  { id: "region-mask", type: "fill", source: SOURCE_ID, filter: ["==", ["get", "part"], "mask"], paint: { "fill-color": "#0b0d12", "fill-opacity": 0.35 } },
  { id: "region-line", type: "line", source: SOURCE_ID, filter: ["==", ["get", "part"], "outline"], paint: { "line-color": REGION_COLOR, "line-width": 2 } },
];

maplibregl.addProtocol("pmtiles", new Protocol().tile);

const ring = ([w, s, e, n]: Bbox) => [[w, s], [e, s], [e, n], [w, n], [w, s]];

const regionData = (bbox: Bbox): GeoJSON.FeatureCollection => ({
  type: "FeatureCollection",
  features: [
    { type: "Feature", properties: { part: "mask" }, geometry: { type: "Polygon", coordinates: [ring([-180, -85, 180, 85]), ring(bbox).reverse()] } },
    { type: "Feature", properties: { part: "outline" }, geometry: { type: "LineString", coordinates: ring(bbox) } },
  ],
});

const round = (v: number) => Math.round(v * 100) / 100;

type Props = {
  bbox: Bbox,
  fitKey: number,
  style: StyleSpecification | null,
  onChange: (bbox: Bbox) => void,
  children: React.ReactNode,
};

const RegionMap = ({ bbox, fitKey, style, onChange, children }: Props) => {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const mapRef = React.useRef<maplibregl.Map | null>(null);
  const bboxRef = React.useRef(bbox);
  const [drawing, setDrawing] = React.useState<boolean>(false);

  React.useEffect(() => {
    if (!containerRef.current)
      return;
    const map = new maplibregl.Map({ container: containerRef.current, style: BASE_STYLE, bounds: bboxRef.current, fitBoundsOptions: { padding: FIT_PADDING } });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    map.on("style.load", () => {
      if (map.getSource(SOURCE_ID))
        return;
      map.addSource(SOURCE_ID, { type: "geojson", data: regionData(bboxRef.current) });
      REGION_LAYERS.forEach((layer) => map.addLayer(layer));
    });
    mapRef.current = map;
    return () => map.remove();
  }, []);

  React.useEffect(() => {
    if (style)
      mapRef.current?.setStyle({
        ...style,
        sources: { ...style.sources, [SOURCE_ID]: { type: "geojson", data: regionData(bboxRef.current) } },
        layers: [...style.layers, ...REGION_LAYERS],
      });
  }, [style]);

  React.useEffect(() => {
    bboxRef.current = bbox;
    const source = mapRef.current?.getSource(SOURCE_ID);
    if (source instanceof maplibregl.GeoJSONSource)
      source.setData(regionData(bbox));
  }, [bbox]);

  React.useEffect(() => {
    if (fitKey > 0)
      mapRef.current?.fitBounds(bboxRef.current, { padding: FIT_PADDING });
  }, [fitKey]);

  React.useEffect(() => {
    const map = mapRef.current;
    if (!map || !drawing)
      return;
    const canvas = map.getCanvasContainer();
    const state: { start: maplibregl.LngLat | null } = { start: null };
    const toBbox = (a: maplibregl.LngLat, b: maplibregl.LngLat): Bbox =>
      [round(Math.min(a.lng, b.lng)), round(Math.min(a.lat, b.lat)), round(Math.max(a.lng, b.lng)), round(Math.max(a.lat, b.lat))];
    const down = (e: maplibregl.MapMouseEvent) => {
      state.start = e.lngLat;
    };
    const move = (e: maplibregl.MapMouseEvent) => {
      if (state.start)
        onChange(toBbox(state.start, e.lngLat));
    };
    const up = (e: maplibregl.MapMouseEvent) => {
      if (state.start && (state.start.lng !== e.lngLat.lng || state.start.lat !== e.lngLat.lat))
        onChange(toBbox(state.start, e.lngLat));
      setDrawing(false);
    };
    const cancel = (e: KeyboardEvent) => {
      if (e.key === "Escape")
        setDrawing(false);
    };
    map.dragPan.disable();
    canvas.style.cursor = "crosshair";
    map.on("mousedown", down);
    map.on("mousemove", move);
    map.on("mouseup", up);
    window.addEventListener("keydown", cancel);
    return () => {
      map.dragPan.enable();
      canvas.style.cursor = "";
      map.off("mousedown", down);
      map.off("mousemove", move);
      map.off("mouseup", up);
      window.removeEventListener("keydown", cancel);
    };
  }, [drawing, onChange]);

  return (
    <div className="map-wrap">
      <div ref={containerRef} className="map" />
      <div className="map-toolbar">
        <button className={drawing ? "map-button active" : "map-button"} aria-pressed={drawing} onClick={() => setDrawing((d) => !d)}>
          {drawing ? "Cancel drawing" : "Draw area"}
        </button>
        {drawing && <span className="map-tip">Drag a rectangle on the map. Esc cancels.</span>}
      </div>
      <div className="map-preview">{children}</div>
    </div>
  );
};

export default RegionMap;
