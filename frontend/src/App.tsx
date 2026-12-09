import React from "react";
import type { StyleSpecification } from "maplibre-gl";

import type { Bbox, Estimate, Job, LayerChoice, MapType, Options, PackageConfig } from "./types";

import LayerEditor, { humanize } from "./LayerEditor";
import MapGallery from "./MapGallery";
import RegionMap from "./RegionMap";

const REGION_PRESETS: { label: string, bbox: Bbox }[] = [
  { label: "Turkey", bbox: [25.5, 35.7, 45.0, 42.3] },
  { label: "Europe", bbox: [-25, 34, 45, 72] },
  { label: "Germany", bbox: [5.9, 47.3, 15.0, 55.0] },
  { label: "Luxembourg", bbox: [5.73, 49.44, 6.53, 50.19] },
];
const BBOX_FIELDS = ["West", "South", "East", "North"];
const SIMPLIFICATION = [
  { value: 0, label: "None" },
  { value: 0.5, label: "Balanced" },
  { value: 1, label: "Strong" },
];
const SIMPLIFICATION_NOTES: Record<string, string> = {
  None: "Only removes data the map never draws.",
  Balanced: "Smaller geometry, no visible change at normal zoom.",
  Strong: "Smallest files. Edges may shift slightly when zoomed far in.",
};
const STEP_LABELS: Record<string, string> = {
  extract: "Cutting your area from the planet",
  styles: "Building styles",
  optimize: "Removing data the map never draws",
  assets: "Adding fonts and icons",
  zip: "Compressing",
};
const TOLERANCE_MAX = 2;
const DATA_MAX_ZOOM = 15;
const ACTIVE_STATES = ["queued", "running"];
const ESTIMATE_DELAY_MS = 600;
const POLL_MS = 2000;
const STANDARD_TYPE = "standard";
const JSON_POST = { method: "POST", headers: { "content-type": "application/json" } };

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

const formatDuration = (seconds: number) =>
  seconds >= 3600 ? `${Math.round(seconds / 3600)} h` : `${Math.round(seconds / 60)} min`;

const formatCoord = (value: number, positive: string, negative: string) => `${Math.abs(value)}° ${value >= 0 ? positive : negative}`;

const languageName = (code: string) => {
  const name = new Intl.DisplayNames([code], { type: "language" }).of(code) ?? code;
  return name.charAt(0).toUpperCase() + name.slice(1);
};

const toggle = (list: string[], value: string) =>
  list.includes(value) ? list.filter((v) => v !== value) : [...list, value];

const normalized = (choice: LayerChoice, kinds: string[]) => choice === "all" && kinds.length ? kinds : choice;

const sameChoice = (a: LayerChoice, b: LayerChoice) =>
  typeof a === "string" || typeof b === "string" ? a === b : a.length === b.length && a.every((k) => b.includes(k));

const matchesType = (options: Options, mapType: MapType, layers: Record<string, LayerChoice>) =>
  Object.entries(options.layers).every(([layer, kinds]) =>
    sameChoice(normalized(mapType.layers[layer] ?? "all", kinds), normalized(layers[layer] ?? "all", kinds)));

const App = () => {
  const [options, setOptions] = React.useState<Options | null>(null);
  const [config, setConfig] = React.useState<PackageConfig>({
    region: { bbox: REGION_PRESETS[0].bbox },
    zoom: { min: 5, max: 13, sourceMax: 9 },
    themes: ["light"],
    languages: ["en"],
    layers: {},
    tolerancePx: 0.5,
  });
  const [fitKey, setFitKey] = React.useState<number>(0);
  const [preview, setPreview] = React.useState<{ theme: string, lang: string }>({ theme: "light", lang: "en" });
  const [previewStyle, setPreviewStyle] = React.useState<StyleSpecification | null>(null);
  const [estimate, setEstimate] = React.useState<Estimate | null>(null);
  const [estimating, setEstimating] = React.useState<boolean>(true);
  const [job, setJob] = React.useState<{ body: string, state: Job } | null>(null);
  const [error, setError] = React.useState<string>("");

  const previewTheme = config.themes.includes(preview.theme) ? preview.theme : config.themes[0];
  const previewLang = config.languages.includes(preview.lang) ? preview.lang : config.languages[0];
  const requestBody = JSON.stringify(config);
  const styleKey = JSON.stringify([previewTheme, previewLang, config.layers, config.zoom.sourceMax]);

  React.useEffect(() => {
    fetch("/api/options")
      .then((res) => res.json())
      .then((data: Options) => {
        setOptions(data);
        setConfig((c) => ({ ...c, layers: data.mapTypes.find((t) => t.id === STANDARD_TYPE)?.layers ?? {} }));
      })
      .catch(() => setError("Could not reach the packager API."));
  }, []);

  React.useEffect(() => {
    if (!job || !ACTIVE_STATES.includes(job.state.state))
      return;
    const timer = setTimeout(() => {
      fetch(`/api/jobs/${job.state.id}`)
        .then((res) => res.ok ? res.json() : Promise.reject(res))
        .then((next: Job) => setJob({ body: job.body, state: next }))
        .catch(() => {
          setJob(null);
          setError("Lost track of the package build. Please generate again.");
        });
    }, POLL_MS);
    return () => clearTimeout(timer);
  }, [job]);

  React.useEffect(() => {
    if (!options || !previewTheme || !previewLang)
      return;
    const query = new URLSearchParams({ theme: previewTheme, lang: previewLang, base: window.location.origin });
    fetch(`/api/preview-style?${query}`, { ...JSON_POST, body: requestBody })
      .then((res) => res.json())
      .then((style: StyleSpecification) => setPreviewStyle(style));
  }, [options, styleKey]);

  React.useEffect(() => {
    setEstimating(true);
    const timer = setTimeout(() => {
      fetch("/api/estimate", { ...JSON_POST, body: requestBody })
        .then((res) => res.ok ? res.json() : null)
        .then((data: Estimate | null) => {
          setEstimate(data);
          setEstimating(false);
        });
    }, ESTIMATE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [config.region.bbox, config.zoom.min, config.zoom.sourceMax, config.tolerancePx]);

  const setRegion = React.useCallback((bbox: Bbox) => setConfig((c) => ({ ...c, region: { bbox } })), []);

  if (!options)
    return <div className="loading">{error || "Loading…"}</div>;

  const bbox = config.region.bbox;
  const zoom = config.zoom;
  const preset = REGION_PRESETS.find((r) => r.bbox.every((v, i) => v === bbox[i]));
  const selectedType = options.mapTypes.find((t) => matchesType(options, t, config.layers))?.id;
  const presetTolerance = SIMPLIFICATION.find((s) => s.value === config.tolerancePx);
  const overLimit = estimate !== null && estimate.tiles > estimate.maxTiles;
  const current = job && job.body === requestBody ? job.state : null;
  const busy = current !== null && ACTIVE_STATES.includes(current.state);
  const blocker = !config.themes.length ? "Choose at least one theme."
    : !config.languages.length ? "Choose at least one label language."
    : overLimit && estimate ? `Too large: ${estimate.tiles.toLocaleString()} tiles, the limit is ${estimate.maxTiles.toLocaleString()}. Shrink the area or lower the stored detail.`
    : "";

  const setBbox = (index: number, value: number) =>
    setRegion([index === 0 ? value : bbox[0], index === 1 ? value : bbox[1], index === 2 ? value : bbox[2], index === 3 ? value : bbox[3]]);

  const setZoom = (patch: Partial<PackageConfig["zoom"]>) => setConfig((c) => {
    const next = { ...c.zoom, ...patch };
    const min = clamp(next.min, 0, DATA_MAX_ZOOM);
    const max = clamp(next.max, min, 22);
    return { ...c, zoom: { min, max, sourceMax: clamp(next.sourceMax, min, Math.min(max, DATA_MAX_ZOOM)) } };
  });

  const setLayer = (layer: string, choice: LayerChoice) =>
    setConfig((c) => ({ ...c, layers: { ...c.layers, [layer]: choice } }));

  const generate = () => {
    setError("");
    const body = requestBody;
    fetch("/api/jobs", { ...JSON_POST, body })
      .then((res) => res.json().then((data) => ({ ok: res.ok, data })))
      .then(({ ok, data }) => ok ? setJob({ body, state: data }) : setError(typeof data.detail === "string" ? data.detail : "The packager rejected these settings."))
      .catch(() => setError("Could not reach the packager API."));
  };

  return (
    <div className="app">
      <aside className="panel">
        <header className="brand">
          <h1>PMTiles Packager</h1>
          <p>Offline vector maps, cut to your area and stripped of everything they never draw.</p>
        </header>

        <div className="steps">
          <section className="step">
            <h2><span className="step-no">1</span>Area</h2>
            <div className="area-row">
              <select aria-label="Jump to a preset area" value={preset?.label ?? ""} onChange={(e) => {
                const next = REGION_PRESETS.find((r) => r.label === e.target.value);
                if (next) {
                  setRegion(next.bbox);
                  setFitKey((k) => k + 1);
                }
              }}>
                <option value="" disabled>Custom area</option>
                {REGION_PRESETS.map((r) => <option key={r.label} value={r.label}>{r.label}</option>)}
              </select>
              <span className="note">or use <b>Draw area</b> on the map</span>
            </div>
            <p className="coords">
              {formatCoord(bbox[1], "N", "S")} to {formatCoord(bbox[3], "N", "S")}, {formatCoord(bbox[0], "E", "W")} to {formatCoord(bbox[2], "E", "W")}
            </p>
            <details>
              <summary>Edit coordinates</summary>
              <div className="bbox-grid">
                {BBOX_FIELDS.map((label, i) => (
                  <label key={label} className="field">
                    {label}
                    <input type="number" step="0.01" value={bbox[i]} onChange={(e) => setBbox(i, Number(e.target.value))} />
                  </label>
                ))}
              </div>
            </details>
          </section>

          <section className="step">
            <h2><span className="step-no">2</span>Map type</h2>
            <MapGallery config={config} mapTypes={options.mapTypes} selected={selectedType}
              theme={previewTheme} lang={previewLang} onSelect={(t) => setConfig((c) => ({ ...c, layers: t.layers }))} />
          </section>

          <section className="step">
            <h2><span className="step-no">3</span>Look</h2>
            <p className="label">Themes to include</p>
            <div className="toggles">
              {options.themes.map((t) => {
                const swatch = options.themeSwatches[t];
                return (
                  <button key={t} className="toggle" aria-pressed={config.themes.includes(t)} onClick={() => {
                    setConfig((c) => ({ ...c, themes: toggle(c.themes, t) }));
                    if (!config.themes.includes(t))
                      setPreview((p) => ({ ...p, theme: t }));
                  }}>
                    <span className="swatch" style={{ background: `linear-gradient(135deg, ${swatch.earth} 55%, ${swatch.water} 55%)` }} />
                    {humanize(t)}
                  </button>
                );
              })}
            </div>
            <p className="label">Label languages</p>
            <div className="toggles">
              {options.languages.map((l) => (
                <button key={l} className="toggle" aria-pressed={config.languages.includes(l)} onClick={() => {
                  setConfig((c) => ({ ...c, languages: toggle(c.languages, l) }));
                  if (!config.languages.includes(l))
                    setPreview((p) => ({ ...p, lang: l }));
                }}>
                  {languageName(l)}
                </button>
              ))}
            </div>
            <p className="note">Each theme × language pair becomes one style file in the package.</p>
          </section>

          <section className="step">
            <h2><span className="step-no">4</span>Detail</h2>
            <div className="zoom-row">
              <label className="field">
                Zoom from
                <input type="number" min={0} max={DATA_MAX_ZOOM} value={zoom.min} onChange={(e) => setZoom({ min: Number(e.target.value) })} />
              </label>
              <label className="field">
                to
                <input type="number" min={zoom.min} max={22} value={zoom.max} onChange={(e) => setZoom({ max: Number(e.target.value) })} />
              </label>
            </div>
            <label className="field">
              <span className="field-head">Stored detail <output>z{zoom.sourceMax}</output></span>
              <input type="range" min={zoom.min} max={Math.min(zoom.max, DATA_MAX_ZOOM)} value={zoom.sourceMax}
                onChange={(e) => setZoom({ sourceMax: Number(e.target.value) })} />
            </label>
            <p className="note">
              The biggest size lever: each step roughly quadruples the data. Zooms above z{zoom.sourceMax} enlarge z{zoom.sourceMax} data.
            </p>
            <p className="label">Simplification</p>
            <div className="segmented" role="radiogroup" aria-label="Simplification">
              {SIMPLIFICATION.map((s) => (
                <button key={s.label} role="radio" aria-checked={presetTolerance === s}
                  onClick={() => setConfig((c) => ({ ...c, tolerancePx: s.value }))}>
                  {s.label}
                </button>
              ))}
            </div>
            <p className="note">{presetTolerance ? SIMPLIFICATION_NOTES[presetTolerance.label] : `Custom tolerance of ${config.tolerancePx} px, set under Advanced.`}</p>
          </section>

          <details className="step advanced">
            <summary><h2>Advanced</h2></summary>
            <p className="label">Layers</p>
            <LayerEditor available={options.layers} layers={config.layers} onChange={setLayer} />
            <label className="field narrow">
              Simplification tolerance, px (0–{TOLERANCE_MAX})
              <input type="number" min={0} max={TOLERANCE_MAX} step={0.05} value={config.tolerancePx}
                onChange={(e) => setConfig((c) => ({ ...c, tolerancePx: clamp(Number(e.target.value), 0, TOLERANCE_MAX) }))} />
            </label>
            <p className="note">How far a simplified edge may move on screen, two zoom levels past the stored detail.</p>
          </details>
        </div>

        <footer className="action">
          <div className={estimating ? "estimate stale" : "estimate"} aria-live="polite">
            {estimate && estimate.mapMb === null ? (
              <span>Too large to estimate · {estimate.tiles.toLocaleString()} tiles</span>
            ) : estimate && estimate.mapMb !== null ? (
              <>
                <strong>≈ {Math.round(estimate.mapMb + estimate.assetsMb)} MB</strong>
                <span>map {estimate.mapMb} MB · fonts and icons {estimate.assetsMb} MB · {estimate.tiles.toLocaleString()} tiles</span>
              </>
            ) : <span>{estimating ? "Estimating size…" : "Size estimate unavailable"}</span>}
          </div>

          {busy && current && (
            <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(current.progress * 100)}>
              <div className="progress-track"><div className="progress-bar" style={{ width: `${Math.round(current.progress * 100)}%` }} /></div>
              <span>{current.state === "queued" ? "Waiting for a free worker…" : STEP_LABELS[current.step ?? ""] ?? "Working…"} {Math.round(current.progress * 100)}%</span>
            </div>
          )}

          {current?.state === "done" ? (
            <>
              <a className="button primary" href={`/api/jobs/${current.id}/download`}>
                Download package · {((current.size ?? 0) / 1e6).toFixed(1)} MB
              </a>
              <p className="note">Kept for {formatDuration(current.expiresInS ?? 0)} after the last download. Change any setting to build a different package.</p>
            </>
          ) : !busy && (
            <button className="button primary" disabled={!!blocker} onClick={generate}>
              {current?.state === "failed" ? "Try again" : "Generate package"}
            </button>
          )}

          {current?.state === "expired" && <p className="error">This package expired. Generate it again.</p>}
          {current?.state === "failed" && <p className="error">Build failed: {current.error}</p>}
          {blocker && <p className="error">{blocker}</p>}
          {error && <p className="error">{error}</p>}
        </footer>
      </aside>

      <main className="stage">
        <RegionMap bbox={bbox} fitKey={fitKey} style={previewStyle} onChange={setRegion}>
          <label>
            Preview
            <select value={previewTheme} onChange={(e) => setPreview((p) => ({ ...p, theme: e.target.value }))}>
              {config.themes.map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
            </select>
          </label>
          <select aria-label="Preview language" value={previewLang} onChange={(e) => setPreview((p) => ({ ...p, lang: e.target.value }))}>
            {config.languages.map((l) => <option key={l} value={l}>{languageName(l)}</option>)}
          </select>
        </RegionMap>
      </main>
    </div>
  );
};

export default App;
