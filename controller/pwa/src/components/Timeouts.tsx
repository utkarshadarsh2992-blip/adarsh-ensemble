import { useEffect, useState } from "react";
import { RotateCcw, Timer } from "lucide-react";
import { timeoutSecondsValid, websiteTimeoutMaximum, websiteTimeouts, type Config, type Mode, type WebsiteTimeouts } from "../domain";

type Props = {
  config: Config;
  onChange: (config: Config) => void;
  editable: boolean;
};

const MODE_ROWS: { id: Mode; label: string; detail: string }[] = [
  { id: "standard", label: "Standard", detail: "Total answer budget" },
  { id: "verified", label: "Verified", detail: "Maximum wait for each AI stage" },
  { id: "physics", label: "Physics", detail: "Maximum wait for each AI stage" },
  { id: "math", label: "Math", detail: "Maximum wait for each AI stage" },
  { id: "business", label: "Business", detail: "Maximum wait for each AI stage" },
  { id: "coding", label: "Coding", detail: "Maximum wait for each AI stage" },
];

function SecondsInput({
  value,
  label,
  disabled,
  onCommit,
  maxSeconds = 3600,
}: {
  value: number;
  label: string;
  disabled: boolean;
  onCommit: (value: number) => void;
  maxSeconds?: number;
}) {
  const [draft, setDraft] = useState(String(value));
  const [issue, setIssue] = useState("");
  useEffect(() => setDraft(String(value)), [value]);

  function commit() {
    const parsed = Number(draft);
    if (!timeoutSecondsValid(parsed, maxSeconds)) {
      setIssue(`Enter a whole number from 5 to ${maxSeconds}.`);
      return;
    }
    setIssue("");
    if (parsed !== value) onCommit(parsed);
  }

  return (
    <label className="timeout-value">
      <span className="sr-only">{label}</span>
      <input
        type="number"
        min={5}
        max={maxSeconds}
        step={1}
        inputMode="numeric"
        value={draft}
        disabled={disabled}
        aria-label={label}
        aria-invalid={issue ? true : undefined}
        onChange={(event) => {
          setDraft(event.target.value);
          setIssue("");
        }}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
        }}
      />
      <span>sec</span>
      {issue && <small className="timeout-input-error" role="alert">{issue}</small>}
    </label>
  );
}

export function WebsiteTimerControls({ config, onChange, editable }: Props) {
  const values = websiteTimeouts(config);
  const rows: { key: keyof WebsiteTimeouts; label: string; detail: string }[] = [
    { key: "callSeconds", label: "Website model attempt", detail: "Maximum wait per attempt; the model's own timeout also applies" },
    { key: "callBudgetSeconds", label: "Website AI stage", detail: "Total wait across models for one planning, manifest or file call" },
    { key: "generationSeconds", label: "Website build / revision", detail: "Total budget for the manifest and all generated files" },
  ];
  return (
    <section className="card" aria-labelledby="website-timeouts-title">
      <div className="section-head">
        <h2 id="website-timeouts-title"><Timer size={18} /> Website timeouts</h2>
        <span className="badge">AI calls 5–3600 sec · total build 5–7200 sec</span>
      </div>
      <div className="timeout-list">
        {rows.map((row) => (
          <div className="timeout-row" key={row.key}>
            <div><strong>{row.label}</strong><small>{row.detail}</small></div>
            <SecondsInput
              label={`${row.label} timeout in seconds`}
              value={values[row.key]}
              disabled={!editable}
              maxSeconds={websiteTimeoutMaximum(row.key)}
              onCommit={(seconds) => onChange({
                ...config,
                timeouts: { ...config.timeouts, website: { ...values, [row.key]: seconds } },
              })}
            />
          </div>
        ))}
      </div>
    </section>
  );
}

export default function Timeouts({ config, onChange, editable }: Props) {
  const [query, setQuery] = useState("");
  const timeouts = config.timeouts;
  const filteredModels = config.models.filter((model) =>
    `${model.label} ${model.model}`.toLowerCase().includes(query.trim().toLowerCase()),
  );

  function setMode(mode: Mode, seconds: number) {
    onChange({
      ...config,
      timeouts: {
        ...timeouts,
        modes: { ...timeouts.modes, [mode]: seconds },
      },
    });
  }

  function setModel(label: string, seconds: number | null) {
    const models = { ...timeouts.models };
    if (seconds === null) delete models[label];
    else models[label] = seconds;
    onChange({ ...config, timeouts: { ...timeouts, models } });
  }

  function setModelDefault(seconds: number) {
    onChange({
      ...config,
      timeouts: { ...timeouts, modelDefaultSeconds: seconds },
    });
  }

  return (
    <section className="page-module timeouts-page">
      <div className="toolbar">
        <div>
          <h1 className="page-title">Timeouts</h1>
          <p>Set response budgets for each mode and the maximum wait for individual model calls.</p>
        </div>
      </div>

      <section className="card">
        <div className="section-head">
          <h2><Timer size={18} /> Mode timeouts</h2>
          <span className="badge">5–3600 sec</span>
        </div>
        <p className="help timeout-explainer">
          Standard uses this as its total answer budget. Other modes apply it as the per-stage timeout for their AI calls.
        </p>
        <div className="timeout-list">
          {MODE_ROWS.map((mode) => (
            <div className="timeout-row" key={mode.id}>
              <div>
                <strong>{mode.label}</strong>
                <small>{mode.detail}</small>
              </div>
              <SecondsInput
                label={`${mode.label} timeout in seconds`}
                value={timeouts.modes[mode.id]}
                disabled={!editable}
                onCommit={(seconds) => setMode(mode.id, seconds)}
              />
            </div>
          ))}
        </div>
      </section>

      <WebsiteTimerControls config={config} onChange={onChange} editable={editable} />

      <section className="card">
        <div className="section-head">
          <h2>Model call timeouts</h2>
          <span className="badge">5–3600 sec</span>
        </div>
        <p className="help timeout-explainer">
          The default applies to every model. A model-specific value overrides it; remove that override to inherit the default.
        </p>
        <div className="timeout-default">
          <div>
            <strong>Default model timeout</strong>
            <small>Used unless a model below has its own value</small>
          </div>
          <SecondsInput
            label="Default model timeout in seconds"
            value={timeouts.modelDefaultSeconds}
            disabled={!editable}
            onCommit={setModelDefault}
          />
        </div>
        <label className="field timeout-search">
          Find model
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Model label or provider ID"
          />
        </label>
        <div className="timeout-list timeout-model-list">
          {filteredModels.map((model) => {
            const override = timeouts.models[model.label];
            return (
              <div className="timeout-row" key={model.label}>
                <div className="timeout-model-name">
                  <strong>{model.label}</strong>
                  <small>{model.model}{!model.enabled ? " · disabled" : ""}</small>
                </div>
                <div className="timeout-model-controls">
                  <SecondsInput
                    label={`${model.label} timeout in seconds`}
                    value={override ?? timeouts.modelDefaultSeconds}
                    disabled={!editable}
                    onCommit={(seconds) => setModel(model.label, seconds)}
                  />
                  <span className={`badge ${override === undefined ? "muted" : "orange"}`}>
                    {override === undefined ? "Default" : "Override"}
                  </span>
                  {override !== undefined && (
                    <button
                      className="icon-btn"
                      type="button"
                      disabled={!editable}
                      aria-label={`Reset ${model.label} timeout to default`}
                      title="Use default"
                      onClick={() => setModel(model.label, null)}
                    >
                      <RotateCcw size={15} />
                    </button>
                  )}
                </div>
              </div>
            );
          })}
          {filteredModels.length === 0 && (
            <div className="empty"><h3>No matching model</h3></div>
          )}
        </div>
      </section>
    </section>
  );
}
