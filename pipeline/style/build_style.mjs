import fs from "fs";
import { layers, namedFlavor } from "@protomaps/basemaps";
import { expression } from "@maplibre/maplibre-gl-style-spec";

const [configPath, theme, lang, outPath, previewBase] = process.argv.slice(2);
const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
const SOURCE = "protomaps";

const kindFilter = (filter, kinds) => {
  if (!filter)
    return ["in", ["get", "kind"], ["literal", kinds]];
  if (expression.isExpressionFilter(filter))
    return ["all", filter, ["in", ["get", "kind"], ["literal", kinds]]];
  return ["all", filter, ["in", "kind", ...kinds]];
};

const selectLayer = (layer) => {
  const choice = config.layers[layer["source-layer"]] ?? "all";
  if (!layer["source-layer"] || choice === "all")
    return layer;
  if (choice === "none")
    return null;
  return { ...layer, filter: kindFilter(layer.filter, choice) };
};

const style = {
  version: 8,
  glyphs: previewBase ? `${previewBase}/basemap-assets/fonts/{fontstack}/{range}.pbf` : "fonts/{fontstack}/{range}.pbf",
  sprite: previewBase ? `${previewBase}/basemap-assets/sprites/v4/${theme}` : "sprites/" + theme,
  sources: {
    [SOURCE]: {
      type: "vector",
      url: previewBase ? `pmtiles://${previewBase}/api/planet.pmtiles` : "pmtiles://map.pmtiles",
      maxzoom: config.zoom.sourceMax,
      attribution: '<a href="https://protomaps.com">Protomaps</a> © <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>',
    },
  },
  layers: layers(SOURCE, namedFlavor(theme), { lang }).map(selectLayer).filter(Boolean),
};

if (outPath === "-")
  process.stdout.write(JSON.stringify(style));
else
  fs.writeFileSync(outPath, JSON.stringify(style));
