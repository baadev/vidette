import { useEffect, useState } from "react";
import { api, type SetupState, type SetupStep } from "../api";
import { setInstallLang, useT, type Key } from "../i18n";
import "./cameras.css";

// The first-run checklist and the plain-language "who gets the alerts" summary, both
// from GET /api/v1/setup. A step the app can do links to its page; a step that still
// lives in the config file says so and links to the page of the docs that shows how.

const DOCS = "https://github.com/baadev/vidette/blob/v0.2/";
const HIDE_KEY = "vidette.setup.hidden";

export function useSetup(): { setup: SetupState | null; failed: boolean; reload: () => void } {
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [failed, setFailed] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    api
      .setup()
      .then((next) => {
        if (cancelled) return;
        setSetup(next);
        setFailed(false);
        setInstallLang(next.language);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [tick]);
  return { setup, failed, reload: () => setTick((n) => n + 1) };
}

function stepTitle(step: SetupStep, t: ReturnType<typeof useT>["t"]): string {
  if (!step.done) return t(`setup.${step.id}` as Key);
  const n =
    step.id === "camera"
      ? step.facts.cameras
      : step.id === "rules"
        ? step.facts.policies
        : step.id === "people"
          ? step.facts.people
          : 0;
  return t(`setup.${step.id}.done` as Key, { n: Number(n ?? 0) });
}

type Props = {
  setup: SetupState | null;
  /** On the Events page the card can be put away; on System it always shows. */
  dismissible?: boolean;
};

export function SetupCard({ setup, dismissible = false }: Props) {
  const { t } = useT();
  const [hidden, setHidden] = useState(() => {
    try {
      return window.localStorage.getItem(HIDE_KEY) === "1";
    } catch {
      return false;
    }
  });
  if (setup === null) return null;
  if (dismissible && (setup.complete || hidden)) return null;

  const hide = () => {
    setHidden(true);
    try {
      window.localStorage.setItem(HIDE_KEY, "1");
    } catch {
      // private mode: it comes back on reload, which is fine
    }
  };

  const total = setup.steps.filter((step) => !step.optional).length;
  return (
    <section className="card checklist" aria-label={t("setup.title")}>
      <div className="checklist-head">
        <h2>{t("setup.title")}</h2>
        <span className={setup.complete ? "checklist-count checklist-count-done" : "checklist-count"}>
          {setup.complete ? t("setup.done") : t("setup.left", { n: setup.todo })}
        </span>
        {dismissible && (
          <button type="button" className="ghost" onClick={hide}>
            {t("setup.hide")}
          </button>
        )}
      </div>
      <div
        className="checklist-bar"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={total - setup.todo}
      >
        <span style={{ width: `${((total - setup.todo) / Math.max(1, total)) * 100}%` }} />
      </div>
      <ol className="checklist-steps">
        {setup.steps.map((step) => (
          <li key={step.id} className={step.done ? "checklist-step checklist-step-done" : "checklist-step"}>
            <span className="checklist-mark" aria-hidden="true">
              {step.done ? "✓" : ""}
            </span>
            <div className="checklist-text">
              <strong>
                {stepTitle(step, t)}
                {step.optional && !step.done && (
                  <span className="checklist-optional"> · {t("setup.optional")}</span>
                )}
              </strong>
              {!step.done && <span>{t(`setup.${step.id}.text` as Key)}</span>}
              {!step.done && step.where === "config" && (
                <span className="checklist-config">{t("setup.in_config")}</span>
              )}
            </div>
            {!step.done && step.where === "app" && step.link && (
              <a className="checklist-go" href={step.link}>
                {t("setup.open")}
              </a>
            )}
            {!step.done && step.where === "config" && step.docs && (
              <a className="checklist-go" href={DOCS + step.docs} target="_blank" rel="noreferrer">
                {t("setup.how")}
              </a>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function RecipientsCard({ setup }: { setup: SetupState | null }) {
  const { t } = useT();
  if (setup === null) return null;
  const { telegram, web_push: pushes, channels } = setup.notifications;
  const nobody = telegram.recipients === 0 && pushes === 0 && channels.length === 0;
  return (
    <section className="card recipients" aria-label={t("notify.title")}>
      <h2>{t("notify.title")}</h2>
      {nobody && <p className="vcam-banner vcam-banner-warn">{t("notify.nobody")}</p>}
      <ul className="recipients-list">
        <li>
          <span className={telegram.recipients > 0 && telegram.running ? "dot ok" : "dot idle"} />
          {telegram.recipients > 0
            ? telegram.running
              ? t("notify.telegram.on", { n: telegram.recipients })
              : t("notify.telegram.stopped")
            : t("notify.telegram.off")}
        </li>
        {telegram.recipients > 0 && telegram.digest_at && (
          <li className="recipients-sub">{t("notify.telegram.digest", { time: telegram.digest_at })}</li>
        )}
        {telegram.last_error && <li className="recipients-sub">{t("notify.telegram.trouble")}</li>}
        <li>
          <span className={pushes > 0 ? "dot ok" : "dot idle"} />
          {pushes > 0 ? t("notify.push", { n: pushes }) : t("notify.push.none")}
        </li>
        {channels.length > 0 && (
          <li>
            <span className="dot ok" />
            {t("notify.other", { names: channels.join(", ") })}
          </li>
        )}
      </ul>
      <p className="muted">{t("notify.change")}</p>
    </section>
  );
}
