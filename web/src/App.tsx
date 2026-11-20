import { useCallback, useEffect, useState } from "react";
import { UNAUTHORIZED_EVENT, api, type Me } from "./api";
import { setLang, useT, type Key } from "./i18n";
import { CamerasPage } from "./pages/Cameras";
import { EventsPage } from "./pages/Events";
import { IdentitiesPage } from "./pages/Identities";
import { LoginPage } from "./pages/Login";
import { PeoplePage } from "./pages/People";
import { SetupCard, useSetup } from "./pages/SetupCard";
import { SystemPage } from "./pages/System";

// v0.2 (ADR-0009): live view and the review timeline belonged to the NVR core, frozen at
// tag `nvr-core`; Frigate does those. Cameras that have no recorder are added on the
// Cameras page (docs/cameras-in-the-app.md).
type Route = "events" | "cameras" | "people" | "identities" | "system";

const ROUTES: { route: Route; hash: string; label: Key }[] = [
  { route: "events", hash: "#/events", label: "nav.events" },
  { route: "cameras", hash: "#/cameras", label: "nav.cameras" },
  { route: "people", hash: "#/people", label: "nav.people" },
  { route: "system", hash: "#/system", label: "nav.system" },
];

function parseRoute(hash: string): Route {
  if (hash.startsWith("#/system")) return "system";
  if (hash.startsWith("#/cameras")) return "cameras";
  if (hash.startsWith("#/people")) return "people";
  if (hash.startsWith("#/identities")) return "identities";
  return "events"; // default, including "" and unknown or retired hashes
}

/** `#/identities/12` → 12; anything else → null (the list). */
function parseIdentity(hash: string): number | null {
  const match = /^#\/identities\/(\d+)/.exec(hash);
  return match ? Number(match[1]) : null;
}

function useRoute(): [Route, number | null] {
  const [hash, setHash] = useState<string>(() => window.location.hash);
  useEffect(() => {
    const onHashChange = () => {
      setHash(window.location.hash);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  return [parseRoute(hash), parseIdentity(hash)];
}

type Boot =
  | { phase: "loading" }
  | { phase: "unreachable" }
  | { phase: "wizard" }
  | { phase: "login" }
  | { phase: "authed"; user: Me };

export function App() {
  const [boot, setBoot] = useState<Boot>({ phase: "loading" });
  const [route, identity] = useRoute();
  const { t } = useT();

  const bootstrapFlow = useCallback(async () => {
    setBoot({ phase: "loading" });
    try {
      const status = await api.authStatus();
      if (!status.bootstrapped) {
        setBoot({ phase: "wizard" });
        return;
      }
      const user = await api.me();
      setBoot(user ? { phase: "authed", user } : { phase: "login" });
    } catch {
      setBoot({ phase: "unreachable" });
    }
  }, []);

  useEffect(() => {
    void bootstrapFlow();
  }, [bootstrapFlow]);

  // Any authenticated request answering 401 (session expired, revoked, server restarted)
  // drops the shell back to the login screen.
  useEffect(() => {
    const onUnauthorized = () => {
      setBoot((previous) => (previous.phase === "authed" ? { phase: "login" } : previous));
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  const handleAuthed = useCallback((user: Me) => {
    setBoot({ phase: "authed", user });
  }, []);

  const handleLogout = useCallback(async () => {
    try {
      await api.logout();
    } catch {
      // The session cookie may already be gone; either way the shell locks.
    }
    setBoot({ phase: "login" });
  }, []);

  if (boot.phase === "loading") {
    return (
      <div className="boot-screen">
        <p className="muted">{t("boot.loading")}</p>
      </div>
    );
  }

  if (boot.phase === "unreachable") {
    return (
      <div className="boot-screen">
        <div className="card">
          <h2>{t("boot.unreachable.title")}</h2>
          <p className="error">{t("boot.unreachable.text")}</p>
          <button type="button" className="primary" onClick={() => void bootstrapFlow()}>
            {t("common.retry")}
          </button>
        </div>
      </div>
    );
  }

  if (boot.phase === "wizard" || boot.phase === "login") {
    return <LoginPage mode={boot.phase} onAuthed={handleAuthed} />;
  }

  return <Shell route={route} identity={identity} user={boot.user} onLogout={handleLogout} />;
}

type ShellProps = {
  route: Route;
  identity: number | null;
  user: Me;
  onLogout: () => Promise<void>;
};

/** The signed-in app: header, tabs and the page. Loads the setup state once per visit of
 * a page, so the checklist and the language follow what was just changed. */
function Shell({ route, identity, user, onLogout }: ShellProps) {
  const { t, lang } = useT();
  const { setup, reload } = useSetup();
  const tabRoute: Route = route === "identities" ? "people" : route;
  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route]);

  return (
    <div className="app">
      <header className="app-header">
        <a className="wordmark wordmark-small" href="#/events">
          VIDE<span className="accent">TT</span>E
        </a>
        <nav className="tabs" aria-label="Primary">
          {ROUTES.map(({ route: tab, hash, label }) => (
            <a
              key={tab}
              href={hash}
              className={tabRoute === tab ? "tab active" : "tab"}
              aria-current={tabRoute === tab ? "page" : undefined}
            >
              {t(label)}
            </a>
          ))}
        </nav>
        <div className="session">
          <button
            type="button"
            className="lang-switch"
            title="Language / Язык"
            onClick={() => setLang(lang === "ru" ? "en" : "ru")}
          >
            {lang === "ru" ? "EN" : "RU"}
          </button>
          <span className="session-user" title={`role: ${user.role}`}>
            {user.username}
          </span>
          <button type="button" className="ghost" onClick={() => void onLogout()}>
            {t("nav.logout")}
          </button>
        </div>
      </header>
      <main className="app-main">
        {route === "events" && (
          <div className="setup-above">
            <SetupCard setup={setup} dismissible />
          </div>
        )}
        {route === "events" && <EventsPage />}
        {route === "cameras" && <CamerasPage />}
        {route === "people" && <PeoplePage />}
        {route === "identities" && <IdentitiesPage id={identity} />}
        {route === "system" && <SystemPage setup={setup} />}
      </main>
    </div>
  );
}
