import { useCallback, useEffect, useRef, useState } from "react";
import { api, type CameraHealth, type CamerasState, type CameraState } from "../api";
import { formatAgo, formatBytes, hasKey, useT, type Key, type Translate } from "../i18n";
import { AddCamera } from "./AddCamera";
import "./cameras.css";

// Cameras (docs/cameras-in-the-app.md): how each one is doing, in plain words, and the
// way to add one without a terminal. The server sends facts and problem codes; the
// sentences and the fix for each problem come from i18n.ts.

const REFRESH_MS = 15_000;

const STATE_TONE: Record<CameraState, "ok" | "bad" | "warn" | "idle"> = {
  online: "ok",
  offline: "bad",
  asleep: "idle",
  starting: "warn",
  paused: "idle",
  quiet: "warn",
  unknown: "idle",
};

function problemText(code: string, kind: "problem" | "fix", t: Translate, params: object): string {
  const key = `${kind}.${code}`;
  const fallback: Key = kind === "problem" ? "problem.recorder_failing" : "fix.recorder_failing";
  return t(hasKey(key) ? key : fallback, params as Record<string, string | number>);
}

function Facts({ camera }: { camera: CameraHealth }) {
  const { t, lang } = useT();
  const facts: string[] = [];
  if (camera.last_clip_at !== null) {
    facts.push(t("fact.last_clip", { ago: formatAgo(camera.last_clip_at, t) }));
  } else if (camera.source !== "frigate") {
    facts.push(t("fact.no_clip"));
  }
  if (camera.clips_24h !== null && camera.clips_24h > 0) {
    facts.push(t("fact.clips_24h", { n: camera.clips_24h }));
  }
  if (camera.alerts_24h > 0) facts.push(t("fact.alerts_24h", { n: camera.alerts_24h }));
  if (camera.width && camera.height) {
    facts.push(
      camera.fps
        ? t("fact.picture", { w: camera.width, h: camera.height, fps: Math.round(camera.fps) })
        : t("fact.picture_nofps", { w: camera.width, h: camera.height }),
    );
  }
  if (camera.disk_bytes !== null) {
    facts.push(
      camera.disk_cap_bytes
        ? t("fact.disk", {
            used: formatBytes(camera.disk_bytes, lang),
            cap: formatBytes(camera.disk_cap_bytes, lang),
          })
        : t("fact.disk_nocap", { used: formatBytes(camera.disk_bytes, lang) }),
    );
  }
  if (camera.judge_latency_s !== null) {
    facts.push(t("fact.judge", { s: Math.round(camera.judge_latency_s) }));
  }
  if (camera.recorder_restarts > 2) {
    facts.push(t("fact.restarts", { n: camera.recorder_restarts }));
  }
  return <p className="vcam-facts">{facts.join(" · ")}</p>;
}

type CardProps = {
  camera: CameraHealth;
  onChanged: () => void;
};

function CameraCard({ camera, onChanged }: CardProps) {
  const { t } = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(camera.name);
  const [pictureFailed, setPictureFailed] = useState(false);
  const tone = STATE_TONE[camera.state] ?? "idle";

  useEffect(() => setPictureFailed(false), [camera.snapshot]);

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
      onChanged();
    } catch (err) {
      setError(t("action.failed", { error: err instanceof Error ? err.message : String(err) }));
    } finally {
      setBusy(false);
    }
  };

  const saveName = () => {
    const next = name.trim();
    setRenaming(false);
    if (!next || next === camera.name) {
      setName(camera.name);
      return;
    }
    void run(() => api.changeCamera(camera.id, { name: next }));
  };

  const remove = () => {
    if (!window.confirm(t("action.remove.confirm", { name: camera.name }))) return;
    void run(() => api.removeCamera(camera.id));
  };

  return (
    <li className={`vcam-card vcam-${tone}`}>
      <div className="vcam-thumb">
        {camera.snapshot && !pictureFailed ? (
          <img src={camera.snapshot} alt="" loading="lazy" onError={() => setPictureFailed(true)} />
        ) : (
          <span className="vcam-thumb-empty" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="1.5">
              <rect x="3" y="7" width="12" height="10" rx="2" />
              <path d="M15 10.5l5-3v9l-5-3z" />
            </svg>
          </span>
        )}
      </div>
      <div className="vcam-body">
        <div className="vcam-head">
          {renaming ? (
            <input
              className="vcam-rename"
              value={name}
              autoFocus
              maxLength={60}
              aria-label={t("action.rename")}
              onChange={(event) => setName(event.target.value)}
              onBlur={saveName}
              onKeyDown={(event) => {
                if (event.key === "Enter") saveName();
                if (event.key === "Escape") {
                  setName(camera.name);
                  setRenaming(false);
                }
              }}
            />
          ) : (
            <h3 className="vcam-name">{camera.name}</h3>
          )}
          <span className={`vcam-state vcam-state-${tone}`}>
            <span className="vcam-state-dot" aria-hidden="true" />
            {t(`state.${camera.state}` as Key)}
          </span>
        </div>
        <Facts camera={camera} />
        {camera.problems.length > 0 && (
          <ul className="vcam-problems">
            {camera.problems.map((problem) => (
              <li key={problem.code} className={`vcam-problem vcam-problem-${problem.severity}`}>
                <strong>{problemText(problem.code, "problem", t, problem.params)}</strong>{" "}
                <span>{problemText(problem.code, "fix", t, problem.params)}</span>
              </li>
            ))}
          </ul>
        )}
        {error && <p className="error vcam-error">{error}</p>}
        {camera.managed ? (
          <div className="vcam-actions">
            <button
              type="button"
              className="ghost"
              disabled={busy}
              onClick={() => void run(() => api.changeCamera(camera.id, { enabled: !camera.enabled }))}
            >
              {camera.enabled ? t("action.pause") : t("action.resume")}
            </button>
            <button type="button" className="ghost" disabled={busy} onClick={() => setRenaming(true)}>
              {t("action.rename")}
            </button>
            <button type="button" className="ghost vcam-danger" disabled={busy} onClick={remove}>
              {t("action.remove")}
            </button>
          </div>
        ) : (
          <p className="vcam-origin">
            {camera.source === "frigate" ? t("cameras.from_frigate") : t("cameras.from_config")}
          </p>
        )}
      </div>
    </li>
  );
}

export function CamerasPage() {
  const { t, lang } = useT();
  const [state, setState] = useState<CamerasState | null>(null);
  const [failed, setFailed] = useState(false);
  const [adding, setAdding] = useState(() => window.location.hash.includes("add"));
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const next = await api.cameras();
      if (!alive.current) return;
      setState(next);
      setFailed(false);
    } catch {
      if (alive.current) setFailed(true);
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, [load]);

  const closeAdd = (added: boolean) => {
    setAdding(false);
    if (window.location.hash !== "#/cameras") window.history.replaceState(null, "", "#/cameras");
    if (added) void load();
  };

  if (state === null) {
    return (
      <div className="page vcam-page">
        <div className="page-header">
          <h1 className="page-title">{t("cameras.title")}</h1>
        </div>
        {failed ? (
          <div className="empty-state" role="alert">
            <p>{t("cameras.error")}</p>
            <button type="button" className="primary" onClick={() => void load()}>
              {t("common.retry")}
            </button>
          </div>
        ) : (
          <ul className="vcam-list" aria-busy="true" aria-label={t("common.loading")}>
            {[0, 1].map((n) => (
              <li key={n} className="vcam-card vcam-skeleton">
                <div className="vcam-thumb" />
                <div className="vcam-body">
                  <span className="vcam-bone vcam-bone-title" />
                  <span className="vcam-bone" />
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  const disk = state.disk;
  const diskLow = disk !== null && disk.free_bytes < disk.min_free_bytes * 1.2;
  const taken = state.cameras.length;

  return (
    <div className="page vcam-page">
      <div className="page-header vcam-header">
        <h1 className="page-title">{t("cameras.title")}</h1>
        {state.cameras.length > 0 && state.can_add && !adding && (
          <button type="button" className="primary" onClick={() => setAdding(true)}>
            {t("cameras.add")}
          </button>
        )}
      </div>

      {failed && (
        <p className="vcam-banner vcam-banner-warn" role="status">
          {t("common.offline")}
        </p>
      )}
      {disk !== null && diskLow && (
        <p className="vcam-banner vcam-banner-bad" role="alert">
          {t("cameras.disk_low", {
            free: formatBytes(disk.free_bytes, lang),
            floor: formatBytes(disk.min_free_bytes, lang),
          })}
        </p>
      )}
      {!state.judge_on && state.cameras.length > 0 && (
        <p className="vcam-banner vcam-banner-warn">
          {t("cameras.judge_off")}{" "}
          <a href="#/system">{t("nav.system")}</a>
        </p>
      )}

      {adding && (
        <AddCamera
          vendors={state.vendors}
          discovery={state.discovery}
          defaultName={t("add.default_name", { n: taken + 1 })}
          onClose={closeAdd}
        />
      )}

      {state.cameras.length === 0 && !adding && (
        <div className="empty-state vcam-empty">
          <h2>{t("cameras.empty.title")}</h2>
          <p>{t("cameras.empty.text")}</p>
          {state.can_add ? (
            <button type="button" className="primary" onClick={() => setAdding(true)}>
              {t("cameras.add")}
            </button>
          ) : (
            <p className="error">{t("cameras.cannot_add")}</p>
          )}
        </div>
      )}

      {state.cameras.length > 0 && (
        <ul className="vcam-list">
          {state.cameras.map((camera) => (
            <CameraCard key={`${camera.source}:${camera.id}`} camera={camera} onChanged={() => void load()} />
          ))}
        </ul>
      )}

      {disk !== null && !diskLow && state.cameras.length > 0 && (
        <p className="muted vcam-disk">
          {t("cameras.disk", {
            free: formatBytes(disk.free_bytes, lang),
            total: formatBytes(disk.total_bytes, lang),
          })}
        </p>
      )}
    </div>
  );
}
