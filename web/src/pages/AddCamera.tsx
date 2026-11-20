import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, type CameraLogin, type CameraTest, type FoundCamera } from "../api";
import { hasKey, useT } from "../i18n";

// Adding a camera in three small steps, one decision each: where it is (found on the
// network, or typed), how to log in (checked with a live picture before anything is
// saved), and what to call it. The login travels to the server once and is never shown
// or sent back.

type Step = "find" | "login" | "name";

type Props = {
  vendors: { id: string; label: string }[];
  discovery: boolean;
  defaultName: string;
  onClose: (added: boolean) => void;
};

type Scan =
  | { phase: "idle" }
  | { phase: "running" }
  | { phase: "done"; found: FoundCamera[] }
  | { phase: "failed"; error: string };

const ROTATIONS = [0, 90, 180, 270];

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function AddCamera({ vendors, discovery, defaultName, onClose }: Props) {
  const { t } = useT();
  const [step, setStep] = useState<Step>("find");
  const [scan, setScan] = useState<Scan>({ phase: "idle" });
  const [host, setHost] = useState("");
  const [port, setPort] = useState("554");
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [vendor, setVendor] = useState("");
  const [url, setUrl] = useState("");
  const [more, setMore] = useState(false);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<CameraTest | null>(null);
  const [problem, setProblem] = useState<{ text: string; fix: string | null } | null>(null);
  const [name, setName] = useState("");
  const [rotate, setRotate] = useState(0);
  const [battery, setBattery] = useState(false);
  const [saving, setSaving] = useState(false);
  const panel = useRef<HTMLElement>(null);

  useEffect(() => {
    panel.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, []);

  const login = (): CameraLogin => {
    if (url.trim()) return { url: url.trim() };
    return {
      host: host.trim(),
      port: Number(port) || 554,
      username: username.trim(),
      password,
      vendor: vendor || null,
    };
  };

  const runScan = async () => {
    setScan({ phase: "running" });
    try {
      const result = await api.discoverCameras();
      setScan({ phase: "done", found: result.found });
    } catch (err) {
      setScan({ phase: "failed", error: message(err) });
    }
  };

  const pick = (found: FoundCamera) => {
    setHost(found.host);
    setPort(String(found.port ?? 554));
    setVendor(found.vendor ?? "");
    setUrl("");
    setName(found.name ?? "");
    setProblem(null);
    setStep("login");
  };

  const runTest = async (event: FormEvent) => {
    event.preventDefault();
    setTesting(true);
    setProblem(null);
    try {
      const result = await api.testCamera(login());
      if (result.ok) {
        setTest(result);
        setStep("name");
      } else {
        const code = result.code ?? "failed";
        const key = `test.${code}`;
        const fix = `test.${code}.fix`;
        setProblem({
          text: t(hasKey(key) ? key : "test.failed"),
          fix: t(hasKey(fix) ? fix : "test.failed.fix"),
        });
      }
    } catch (err) {
      setProblem({ text: message(err), fix: null });
    } finally {
      setTesting(false);
    }
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setProblem(null);
    try {
      await api.addCamera({
        ...login(),
        path: test?.path ?? null,
        name: name.trim() || defaultName,
        rotate,
        mode: battery ? "wake" : "continuous",
      });
      onClose(true);
    } catch (err) {
      setProblem({ text: message(err), fix: null });
      setSaving(false);
    }
  };

  const stepNumber = step === "find" ? 1 : step === "login" ? 2 : 3;
  const canTest = url.trim().length > 0 || host.trim().length > 0;

  return (
    <section className="card vcam-add" ref={panel} aria-label={t("add.title")}>
      <div className="vcam-add-head">
        <div>
          <p className="vcam-add-step">{t("add.step", { n: stepNumber })}</p>
          <h2 className="vcam-add-title">
            {step === "find" && t("add.find.title")}
            {step === "login" && t("add.login.title")}
            {step === "name" && t("add.name.title")}
          </h2>
        </div>
        <button type="button" className="ghost" onClick={() => onClose(false)}>
          {t("common.close")}
        </button>
      </div>

      {step === "find" && (
        <div className="vcam-add-body">
          {scan.phase === "idle" && (
            <div className="vcam-add-choices">
              {discovery && (
                <button type="button" className="primary" onClick={() => void runScan()}>
                  {t("add.find.scan")}
                </button>
              )}
              <button
                type="button"
                className={discovery ? "ghost vcam-add-wide" : "primary"}
                onClick={() => setStep("login")}
              >
                {t("add.find.manual")}
              </button>
            </div>
          )}
          {scan.phase === "running" && (
            <p className="vcam-add-wait" role="status">
              <span className="vcam-spinner" aria-hidden="true" />
              {t("add.find.scanning")}
            </p>
          )}
          {scan.phase === "failed" && (
            <p className="error" role="alert">
              {t("add.find.failed", { error: scan.error })}
            </p>
          )}
          {scan.phase === "done" && scan.found.length === 0 && (
            <p className="vcam-add-none">{t("add.find.none")}</p>
          )}
          {scan.phase === "done" && scan.found.length > 0 && (
            <ul className="vcam-found">
              {scan.found.map((found) => (
                <li key={found.host}>
                  <button
                    type="button"
                    className="vcam-found-row"
                    disabled={!found.rtsp}
                    onClick={() => pick(found)}
                  >
                    <span className="vcam-found-name">
                      {found.name ?? found.maker ?? t("add.found.camera")}
                      <span className="vcam-found-host">{found.host}</span>
                    </span>
                    <span className={found.rtsp ? "vcam-found-ok" : "vcam-found-off"}>
                      {found.rtsp ? t("add.found.ready") : t("add.found.rtsp_off")}
                    </span>
                  </button>
                  {!found.rtsp && <p className="hint">{t("add.found.rtsp_off.hint")}</p>}
                </li>
              ))}
            </ul>
          )}
          {(scan.phase === "done" || scan.phase === "failed") && (
            <div className="vcam-add-choices">
              <button type="button" className="ghost vcam-add-wide" onClick={() => void runScan()}>
                {t("add.find.again")}
              </button>
              <button type="button" className="ghost vcam-add-wide" onClick={() => setStep("login")}>
                {t("add.find.manual")}
              </button>
            </div>
          )}
          {discovery && <p className="hint">{t("add.find.note")}</p>}
        </div>
      )}

      {step === "login" && (
        <form className="vcam-add-body" onSubmit={(event) => void runTest(event)}>
          <div className="field">
            <label htmlFor="vcam-host">{t("add.login.host")}</label>
            <input
              id="vcam-host"
              value={host}
              inputMode="url"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="10.0.20.20"
              disabled={testing || url.trim().length > 0}
              onChange={(event) => setHost(event.target.value)}
            />
            <p className="hint">{t("add.login.host.hint")}</p>
          </div>
          <div className="vcam-add-pair">
            <div className="field">
              <label htmlFor="vcam-user">{t("add.login.user")}</label>
              <input
                id="vcam-user"
                value={username}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                disabled={testing}
                onChange={(event) => setUsername(event.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="vcam-password">{t("add.login.password")}</label>
              <input
                id="vcam-password"
                type="password"
                value={password}
                autoComplete="new-password"
                disabled={testing}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
          </div>
          <p className="hint vcam-add-hint">{t("add.login.password.hint")}</p>

          <button
            type="button"
            className="vcam-more"
            aria-expanded={more}
            onClick={() => setMore((open) => !open)}
          >
            {more ? "▾" : "▸"} {t("add.login.more")}
          </button>
          {more && (
            <div className="vcam-add-more">
              <div className="vcam-add-pair">
                <div className="field">
                  <label htmlFor="vcam-vendor">{t("add.login.vendor")}</label>
                  <select
                    id="vcam-vendor"
                    value={vendor}
                    disabled={testing}
                    onChange={(event) => setVendor(event.target.value)}
                  >
                    <option value="">{t("add.login.vendor.auto")}</option>
                    {vendors
                      .filter((item) => item.id !== "other")
                      .map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.label}
                        </option>
                      ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="vcam-port">{t("add.login.port")}</label>
                  <input
                    id="vcam-port"
                    value={port}
                    inputMode="numeric"
                    disabled={testing}
                    onChange={(event) => setPort(event.target.value.replace(/\D/g, ""))}
                  />
                </div>
              </div>
              <div className="field">
                <label htmlFor="vcam-url">{t("add.login.url")}</label>
                <input
                  id="vcam-url"
                  value={url}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  placeholder="rtsp://"
                  disabled={testing}
                  onChange={(event) => setUrl(event.target.value)}
                />
              </div>
            </div>
          )}

          {problem && (
            <div className="vcam-add-problem" role="alert">
              <strong>{problem.text}</strong>
              {problem.fix && <span>{problem.fix}</span>}
            </div>
          )}
          {testing && (
            <p className="vcam-add-wait" role="status">
              <span className="vcam-spinner" aria-hidden="true" />
              {t("add.login.testing")}
            </p>
          )}
          <div className="vcam-add-foot">
            <button type="button" className="ghost" disabled={testing} onClick={() => setStep("find")}>
              {t("common.back")}
            </button>
            <button type="submit" className="primary" disabled={testing || !canTest}>
              {t("add.login.test")}
            </button>
          </div>
        </form>
      )}

      {step === "name" && test && (
        <form className="vcam-add-body" onSubmit={(event) => void save(event)}>
          {test.snapshot && (
            <div className="vcam-preview">
              <img
                src={test.snapshot}
                alt=""
                className={`vcam-preview-img vcam-rot-${rotate}`}
              />
            </div>
          )}
          <p className="vcam-add-facts">
            {test.width && test.height
              ? test.fps
                ? t("fact.picture", { w: test.width, h: test.height, fps: Math.round(test.fps) })
                : t("fact.picture_nofps", { w: test.width, h: test.height })
              : ""}
          </p>
          <div className="field">
            <label htmlFor="vcam-name">{t("add.name.name")}</label>
            <input
              id="vcam-name"
              value={name}
              maxLength={60}
              autoFocus
              placeholder={defaultName}
              disabled={saving}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="vcam-rotate" role="group" aria-label={t("add.name.rotate")}>
            <span className="vcam-rotate-label">{t("add.name.rotate")}</span>
            {ROTATIONS.map((degrees) => (
              <button
                key={degrees}
                type="button"
                className={rotate === degrees ? "ghost vcam-rotate-on" : "ghost"}
                aria-pressed={rotate === degrees}
                disabled={saving}
                onClick={() => setRotate(degrees)}
              >
                {degrees}°
              </button>
            ))}
          </div>
          <label className="vcam-check">
            <input
              type="checkbox"
              checked={battery}
              disabled={saving}
              onChange={(event) => setBattery(event.target.checked)}
            />
            {t("add.name.battery")}
          </label>
          {problem && (
            <div className="vcam-add-problem" role="alert">
              <strong>{problem.text}</strong>
            </div>
          )}
          <div className="vcam-add-foot">
            <button type="button" className="ghost" disabled={saving} onClick={() => setStep("login")}>
              {t("common.back")}
            </button>
            <button type="submit" className="primary" disabled={saving}>
              {saving ? t("add.name.saving") : t("add.name.save")}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
