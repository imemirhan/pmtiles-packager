import type { LayerChoice } from "./types";

const LAYER_LABELS: Record<string, string> = {
  earth: "Land",
  landcover: "Land cover",
  landuse: "Land use",
  roads: "Roads and rail",
  water: "Water",
  buildings: "Buildings",
  boundaries: "Borders",
  pois: "Points of interest",
  places: "Place names",
};

export const humanize = (id: string) => id.charAt(0).toUpperCase() + id.slice(1).replace(/_/g, " ");

const toggle = (list: string[], value: string) =>
  list.includes(value) ? list.filter((v) => v !== value) : [...list, value];

type Props = {
  available: Record<string, string[]>,
  layers: Record<string, LayerChoice>,
  onChange: (layer: string, choice: LayerChoice) => void,
};

const LayerEditor = ({ available, layers, onChange }: Props) => (
  <ul className="layer-list">
    {Object.entries(available).map(([layer, kinds]) => {
      const choice = layers[layer] ?? "all";
      const picked = choice === "all" ? kinds : choice === "none" ? [] : choice;
      return (
        <li key={layer}>
          <label className="check">
            <input type="checkbox" checked={choice !== "none"} onChange={(e) => onChange(layer, e.target.checked ? "all" : "none")} />
            {LAYER_LABELS[layer] ?? humanize(layer)}
            {kinds.length > 0 && choice !== "none" && <span className="count">{picked.length} of {kinds.length}</span>}
          </label>
          {kinds.length > 0 && choice !== "none" && (
            <details>
              <summary>Choose kinds</summary>
              <div className="kind-grid">
                {kinds.map((k) => (
                  <label key={k} className="check small">
                    <input type="checkbox" checked={picked.includes(k)}
                      onChange={() => {
                        const next = toggle(picked, k);
                        onChange(layer, next.length ? next : "none");
                      }} />
                    {humanize(k)}
                  </label>
                ))}
              </div>
            </details>
          )}
        </li>
      );
    })}
  </ul>
);

export default LayerEditor;
