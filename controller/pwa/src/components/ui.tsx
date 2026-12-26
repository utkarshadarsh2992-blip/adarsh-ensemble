import { useEffect, useRef, type ReactNode } from "react";
import { X, ArrowUpRight, ShieldCheck, LockKeyhole } from "lucide-react";
import { installDialogBehavior } from "../dialogBehavior";
export function Badge({
  children,
  tone = "muted",
}: {
  children: ReactNode;
  tone?: string;
}) {
  return (
    <span className={`badge ${tone}`}>
      <span className="dot" />
      {children}
    </span>
  );
}
export function Card({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return <section className={`card ${className}`}>{children}</section>;
}
export function Empty({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <ShieldCheck size={25} />
      </div>
      <h3>{title}</h3>
      <p>{children}</p>
    </div>
  );
}
export function Locked({ onLogin }: { onLogin: () => void }) {
  return (
    <div className="locked-note">
      <LockKeyhole size={16} />
      <span>
        Read-only · owner login karo.
      </span>
      <button className="text-btn" onClick={onLogin}>
        Login <ArrowUpRight size={14} />
      </button>
    </div>
  );
}
export function Dialog({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    return installDialogBehavior(element, closeRef);
  }, []);
  return (
    <div
      className="overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="dialog"
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="dialog-head">
          <h2>{title}</h2>
          <button
            className="icon-btn"
            onClick={onClose}
            aria-label="Close dialog"
          >
            <X size={20} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
export function Toggle({
  label,
  note,
  value,
  onChange,
  disabled,
}: {
  label: string;
  note?: string;
  value: boolean | undefined;
  onChange: (v: boolean | undefined) => void;
  disabled: boolean;
}) {
  return (
    <div className="setting-row">
      <div>
        <h3>{label}</h3>
        {note ? <p>{note}</p> : null}
      </div>
      <select
        aria-label={label}
        disabled={disabled}
        value={value === undefined ? "inherit" : String(value)}
        onChange={(e) =>
          onChange(
            e.target.value === "inherit"
              ? undefined
              : e.target.value === "true",
          )
        }
      >
        <option value="inherit">App default</option>
        <option value="true">On</option>
        <option value="false">Off</option>
      </select>
    </div>
  );
}
