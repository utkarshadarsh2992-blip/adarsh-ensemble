import { useState } from "react";
import { Globe, RotateCcw } from "lucide-react";
import {
  WEBSITE_ROUTE,
  setWebsitePrimary,
  websiteChain,
  type Config,
} from "../domain";
import defaultRoutes from "../default-routes.json";
import { WebsiteTimerControls } from "./Timeouts";

type Props = {
  config: Config;
  onChange: (config: Config) => void;
  editable: boolean;
};
const BUNDLED = defaultRoutes as Record<string, string[]>;

export default function Website({ config, onChange, editable }: Props) {
  const [issue, setIssue] = useState("");
  const chain = websiteChain(config, BUNDLED);
  const enabled = config.models.filter((model) => model.enabled);
  const primary = chain[0] ?? "";
  const currentIsEnabled = enabled.some((model) => model.label === primary);

  function pickModel(label: string) {
    if (!editable) return;
    const result = setWebsitePrimary(config, label, BUNDLED);
    if (!result.ok) {
      setIssue(result.error);
      return;
    }
    setIssue("");
    onChange(result.config);
  }

  function resetModel() {
    if (!editable) return;
    const routes = { ...config.routes };
    delete routes[WEBSITE_ROUTE];
    setIssue("");
    onChange({ ...config, routes });
  }

  return (
    <section className="page-module website-settings-page">
      <div className="toolbar"><h1 className="page-title">Website</h1></div>
      <section className="card" aria-labelledby="website-model-title">
        <div className="section-head">
          <h2 id="website-model-title"><Globe size={18} /> Website model</h2>
          <span className="badge">Independent route</span>
        </div>
        <label className="field">
          Primary model
          <select
            aria-label="Website primary model"
            value={primary}
            disabled={!editable || enabled.length === 0}
            onChange={(event) => pickModel(event.target.value)}
          >
            {!currentIsEnabled && (
              <option value={primary}>{primary ? `${primary} · unavailable` : "Choose an enabled model"}</option>
            )}
            {enabled.map((model) => (
              <option value={model.label} key={model.label}>
                {model.provider} · {model.label} · {model.model}
              </option>
            ))}
          </select>
        </label>
        <p className="help">Used for Website planning, building and revisions. Standard and Coding models stay unchanged.</p>
        <div className="row">
          <span className="badge">Primary → fallback</span>
          <span className="mono std-chain">{chain.join(" → ") || "No enabled route"}</span>
        </div>
        {Object.hasOwn(config.routes, WEBSITE_ROUTE) && (
          <button className="text-btn" disabled={!editable} onClick={resetModel}>
            <RotateCcw size={15} /> Use bundled Website model
          </button>
        )}
        {(issue || !currentIsEnabled) && (
          <p className="warning" role="alert">{issue || "Choose an enabled Website model before saving."}</p>
        )}
      </section>
      <WebsiteTimerControls config={config} onChange={onChange} editable={editable} />
    </section>
  );
}
