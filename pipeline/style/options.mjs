import { layers, namedFlavor } from "@protomaps/basemaps";

const THEMES = ["light", "dark", "white", "grayscale", "black"];
const LANGUAGES = ["en", "tr", "de", "fr", "es", "it", "ru", "ar", "zh-Hans", "ja"];
const KIND_SELECTABLE = ["landuse", "roads", "pois", "places"];

const kindsIn = (filter) => {
  if (!Array.isArray(filter))
    return [];
  const [op, a, ...rest] = filter;
  const own = op === "in" && a === "kind" ? rest
    : op === "==" && a === "kind" ? rest
    : op === "in" && Array.isArray(a) && a[0] === "get" && a[1] === "kind" && rest[0]?.[0] === "literal" ? rest[0][1]
    : op === "==" && Array.isArray(a) && a[0] === "get" && a[1] === "kind" ? rest
    : [];
  return [...own, ...filter.flatMap(kindsIn)];
};

const sourceLayers = layers("protomaps", namedFlavor("light"), { lang: "en" })
  .filter((layer) => layer["source-layer"])
  .reduce((acc, layer) => ({
    ...acc,
    [layer["source-layer"]]: KIND_SELECTABLE.includes(layer["source-layer"])
      ? [...new Set([...(acc[layer["source-layer"]] ?? []), ...kindsIn(layer.filter)])]
      : [],
  }), {});

const onlyThese = (draw) =>
  Object.fromEntries(Object.keys(sourceLayers).map((layer) => [layer, draw[layer] ?? "none"]));

const MAP_TYPES = [
  {
    id: "standard",
    title: "Standard",
    description: "Everything the Protomaps style draws: roads, buildings, places, points of interest.",
    layers: Object.fromEntries(Object.entries(sourceLayers).map(([layer, kinds]) => [layer, kinds.length ? kinds : "all"])),
  },
  {
    id: "borders",
    title: "Borders & places",
    description: "Land, water, borders and settlement names. A light political base.",
    layers: onlyThese({ earth: "all", water: "all", boundaries: "all", places: ["country", "region", "locality"] }),
  },
  {
    id: "roads",
    title: "Road map",
    description: "Main road network with borders and settlement names, no buildings or POIs.",
    layers: onlyThese({ earth: "all", water: "all", boundaries: "all", roads: ["highway", "major_road", "minor_road"], places: ["country", "region", "locality"] }),
  },
  {
    id: "nature",
    title: "Nature",
    description: "Land cover, forests, parks, glaciers, sand and peaks. No roads or buildings.",
    layers: onlyThese({
      earth: "all", water: "all", landcover: "all", boundaries: "all",
      landuse: ["national_park", "park", "protected_area", "nature_reserve", "forest", "wood", "scrub", "grassland", "grass", "glacier", "sand", "beach"],
      pois: ["peak"], places: ["country", "region", "locality"],
    }),
  },
  {
    id: "backdrop",
    title: "Data backdrop",
    description: "Quiet base for heatmaps and overlays: land, water, borders, highways, big place names.",
    layers: onlyThese({ earth: "all", water: "all", boundaries: "all", roads: ["highway"], places: ["country", "region"] }),
  },
];

MAP_TYPES.forEach(({ id, layers: choices }) => Object.entries(choices).forEach(([layer, choice]) => {
  if (Array.isArray(choice) && !choice.every((kind) => sourceLayers[layer].includes(kind)))
    throw new Error(`map type ${id}: unknown kind in ${layer}`);
}));

const themeSwatches = Object.fromEntries(THEMES.map((theme) => {
  const flavor = namedFlavor(theme);
  return [theme, { earth: flavor.earth, water: flavor.water, park: flavor.park_a }];
}));

console.log(JSON.stringify({ themes: THEMES, themeSwatches, languages: LANGUAGES, layers: sourceLayers, mapTypes: MAP_TYPES }));
