import React from "react";
import maplibregl from "maplibre-gl";
import type { StyleSpecification } from "maplibre-gl";

import type { Bbox, MapType, PackageConfig } from "./types";

const ZOOM_IN = 5;
const RECENTER_DELAY_MS = 300;
const JSON_POST = { method: "POST", headers: { "content-type": "application/json" } };

const showSample = (map: maplibregl.Map, bbox: Bbox) => {
  const camera = map.cameraForBounds(bbox);
  if (camera)
    map.jumpTo({ center: camera.center, zoom: (camera.zoom ?? 0) + ZOOM_IN });
};

type ThumbnailProps = {
  config: PackageConfig,
  mapType: MapType,
  theme: string,
  lang: string,
};

const Thumbnail = ({ config, mapType, theme, lang }: ThumbnailProps) => {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const mapRef = React.useRef<maplibregl.Map | null>(null);
  const [style, setStyle] = React.useState<StyleSpecification | null>(null);
  const bbox = config.region.bbox;

  React.useEffect(() => {
    const query = new URLSearchParams({ theme, lang, base: window.location.origin });
    fetch(`/api/preview-style?${query}`, { ...JSON_POST, body: JSON.stringify({ ...config, themes: [theme], languages: [lang], layers: mapType.layers }) })
      .then((res) => res.json())
      .then((next: StyleSpecification) => setStyle(next));
  }, [theme, lang, config.zoom.sourceMax, mapType]);

  React.useEffect(() => {
    if (!containerRef.current || !style)
      return;
    if (mapRef.current) {
      mapRef.current.setStyle(style);
      return;
    }
    mapRef.current = new maplibregl.Map({ container: containerRef.current, style, interactive: false, attributionControl: false });
    showSample(mapRef.current, bbox);
  }, [style]);

  React.useEffect(() => () => mapRef.current?.remove(), []);

  React.useEffect(() => {
    const timer = setTimeout(() => mapRef.current && showSample(mapRef.current, bbox), RECENTER_DELAY_MS);
    return () => clearTimeout(timer);
  }, [bbox]);

  return <div ref={containerRef} className="thumbnail" aria-hidden="true" />;
};

type Props = {
  config: PackageConfig,
  mapTypes: MapType[],
  selected: string | undefined,
  theme: string,
  lang: string,
  onSelect: (mapType: MapType) => void,
};

const MapGallery = ({ config, mapTypes, selected, theme, lang, onSelect }: Props) => {
  const current = mapTypes.find((t) => t.id === selected);
  return (
    <>
      <div className="gallery" role="radiogroup" aria-label="Map type">
        {mapTypes.map((t) => (
          <button key={t.id} role="radio" aria-checked={t.id === selected}
            className={t.id === selected ? "gallery-card selected" : "gallery-card"} onClick={() => onSelect(t)}>
            <Thumbnail config={config} mapType={t} theme={theme} lang={lang} />
            <span>{t.title}</span>
          </button>
        ))}
      </div>
      <p className="note">
        {current ? current.description : "Custom: your own layer selection under Advanced. Pick a type to start over from it."}
      </p>
    </>
  );
};

export default MapGallery;
