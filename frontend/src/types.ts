export type LayerChoice = "all" | "none" | string[];

export type Bbox = [number, number, number, number];

export type PackageConfig = {
  region: { bbox: Bbox },
  zoom: { min: number, max: number, sourceMax: number },
  themes: string[],
  languages: string[],
  layers: Record<string, LayerChoice>,
  tolerancePx: number,
};

export type MapType = {
  id: string,
  title: string,
  description: string,
  layers: Record<string, LayerChoice>,
};

export type ThemeSwatch = {
  earth: string,
  water: string,
  park: string,
};

export type Options = {
  themes: string[],
  themeSwatches: Record<string, ThemeSwatch>,
  languages: string[],
  layers: Record<string, string[]>,
  mapTypes: MapType[],
};

export type Estimate = {
  rawMb: number | null,
  mapMb: number | null,
  assetsMb: number,
  tiles: number,
  maxTiles: number,
};

export type Job = {
  id: string,
  state: "queued" | "running" | "done" | "failed" | "expired",
  step: string | null,
  progress: number,
  error: string | null,
  size: number | null,
  expiresInS: number | null,
};
