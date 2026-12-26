import { useState } from "react";
import { Globe, RotateCcw } from "lucide-react";
import {
  WEBSITE_ROUTE,
  WEBSITE_TEAM_ROUTES,
  modelIdentity,
  routeError,
  setWebsitePrimary,
  setWebsiteTeamMember,
  websiteChain,
  websiteTeam,
  type Config,
  type WebsiteTeamMode,
} from "../domain";
import defaultRoutes from "../default-routes.json";
import { WebsiteTimerControls } from "./Timeouts";

type Props = {
  config: Config;
  onChange: (config: Config) => void;
  editable: boolean;
};
const BUNDLED = defaultRoutes as Record<string, string[]>;
const TEAM_MODES: { id: WebsiteTeamMode; label: string; size: number }[] = [
  { id: "2d", label: "2D team", size: 4 },
  { id: "3d", label: "3D team", size: 7 },
];

export default function Website({ config, onChange, editable }: Props) {
  const [issue, setIssue] = useState("");
  const [teamSelectionIssues, setTeamSelectionIssues] = useState<Record<WebsiteTeamMode, string>>({ "2d": "", "3d": "" });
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

  function pickTeamMember(mode: WebsiteTeamMode, index: number, label: string) {
    if (!editable) return;
    const result = setWebsiteTeamMember(config, mode, index, label, BUNDLED);
    if (!result.ok) {
      setTeamSelectionIssues((current) => ({ ...current, [mode]: result.error }));
      return;
    }
    setTeamSelectionIssues((current) => ({ ...current, [mode]: "" }));
    onChange(result.config);
  }

  function resetTeam(mode: WebsiteTeamMode) {
    if (!editable) return;
    const routes = { ...config.routes };
    delete routes[WEBSITE_TEAM_ROUTES[mode]];
    setTeamSelectionIssues((current) => ({ ...current, [mode]: "" }));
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

      {TEAM_MODES.map(({ id: mode, label: teamLabel, size }) => {
        const routeKey = WEBSITE_TEAM_ROUTES[mode];
        const members = websiteTeam(config, BUNDLED, mode);
        const teamIssue = teamSelectionIssues[mode] || routeError(routeKey, members, config);
        const hasOverride = Object.hasOwn(config.routes, routeKey);
        return (
          <section className="card" aria-labelledby={`website-${mode}-team-title`} key={mode}>
            <div className="section-head">
              <h2 id={`website-${mode}-team-title`}>{teamLabel} models</h2>
              <span className="badge">{size} distinct roles</span>
            </div>
            <p className="help">Choose one enabled, unique model for each role. Team rosters are independent of the Website fallback route.</p>
            <div className="timeout-list">
              {members.map((member, index) => {
                const isEnabled = enabled.some((model) => model.label === member);
                const occupied = new Set(members.filter((_, role) => role !== index).flatMap((label) => {
                  const model = config.models.find((candidate) => candidate.label === label);
                  return model ? [modelIdentity(model)] : [];
                }));
                return (
                  <label className="timeout-row" key={`${mode}-${index}`}>
                    <span><strong>{teamLabel} role {index + 1}</strong>{!isEnabled && <small className="warning">{member || "No model selected"} · unavailable</small>}</span>
                    <select
                      aria-label={`Website ${mode} team role ${index + 1} model`}
                      value={member}
                      disabled={!editable || enabled.length === 0}
                      onChange={(event) => pickTeamMember(mode, index, event.target.value)}
                    >
                      {!isEnabled && <option value={member}>{member || "Choose a model"} · unavailable</option>}
                      {enabled.filter((model) => model.label === member || !occupied.has(modelIdentity(model))).map((model) => (
                        <option value={model.label} key={model.label}>
                          {model.provider} · {model.label} · {model.model}
                        </option>
                      ))}
                    </select>
                  </label>
                );
              })}
            </div>
            {teamIssue && <p className="warning" role="alert">{teamIssue}</p>}
            {hasOverride && (
              <button className="text-btn" disabled={!editable} onClick={() => resetTeam(mode)}>
                <RotateCcw size={15} /> Use bundled {mode.toUpperCase()} team
              </button>
            )}
          </section>
        );
      })}
      <WebsiteTimerControls config={config} onChange={onChange} editable={editable} />
    </section>
  );
}
