import { UserRound, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import "./profile.css";

const en = {
  title: "Driver profile",
  description: "Changes apply to your next session.",
  profile: "Profile name",
  platform: "Platform",
  device: "Control type",
  model: "Device model (optional)",
  close: "Close",
  loading: "Loading profile…",
  loadError:
    "Could not load the profile. Check the server connection and retry.",
  saveError:
    "Could not save the profile. Check the server connection and retry.",
  invalid: "Enter a profile name and platform.",
  rejected:
    "The server rejected these profile settings. Review the fields and retry.",
  readOnly: "Profile changes are available on the desktop only.",
  retry: "Retry",
  save: "Save profile",
  saving: "Saving…",
  saved: "Profile saved for your next session.",
  devices: {
    wheel: "Wheel",
    gamepad: "Gamepad",
    keyboard: "Keyboard",
    other: "Other",
    unknown: "Unknown",
  },
};

type Device = keyof typeof en.devices;
type Settings = {
  profile: string;
  platform: string;
  device: Device;
  model: string;
};

function isDevice(value: unknown): value is Device {
  return typeof value === "string" && Object.hasOwn(en.devices, value);
}

function isSettings(value: unknown): value is Settings {
  if (!value || typeof value !== "object") return false;
  const fields = value as Record<string, unknown>;
  return (
    typeof fields.profile === "string" &&
    typeof fields.platform === "string" &&
    isDevice(fields.device) &&
    typeof fields.model === "string"
  );
}

export function Profile({ token }: { token: string }) {
  const title = useId();
  const description = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => () => request.current?.abort(), [token]);

  async function loadProfile(update?: Settings) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    setStatus(update ? en.saving : en.loading);
    if (!update) setSettings(null);

    try {
      const headers = { Authorization: "Bearer " + token };
      const response = await fetch("/api/profile", {
        method: update ? "PUT" : "GET",
        headers: update
          ? { ...headers, "Content-Type": "application/json" }
          : headers,
        body: update ? JSON.stringify(update) : undefined,
        signal: controller.signal,
      });
      if (!response.ok) {
        if (controller.signal.aborted) return;
        if (update && response.status === 403) {
          setError(en.readOnly);
          return;
        }
        if (update && (response.status === 400 || response.status === 422)) {
          setError(en.rejected);
          return;
        }
        throw new Error();
      }

      const result: unknown = await response.json();
      if (!isSettings(result)) throw new Error();
      if (controller.signal.aborted) return;
      setSettings(result);
      if (update) setStatus(en.saved);
    } catch {
      if (!controller.signal.aborted)
        setError(update ? en.saveError : en.loadError);
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
        setStatus((message) => (message === en.saved ? message : ""));
      }
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!settings || busy) return;
    const updated = {
      ...settings,
      profile: settings.profile.trim(),
      platform: settings.platform.trim(),
      model: settings.model.trim(),
    };
    if (!updated.profile || !updated.platform) {
      setStatus("");
      setError(en.invalid);
      return;
    }
    void loadProfile(updated);
  }

  function updateField<K extends keyof Settings>(key: K, value: Settings[K]) {
    setSettings((current) => current && { ...current, [key]: value });
    setStatus("");
    setError("");
  }

  return (
    <>
      <button
        type="button"
        className="apex-profile-trigger"
        aria-haspopup="dialog"
        onClick={() => {
          dialog.current?.showModal();
          void loadProfile();
        }}
      >
        <UserRound size={16} aria-hidden="true" />
        {en.title}
      </button>
      <dialog
        className="apex-profile-dialog"
        ref={dialog}
        aria-labelledby={title}
        aria-describedby={description}
        onClose={() => request.current?.abort()}
        onCancel={(event) => {
          if (busy && settings) event.preventDefault();
        }}
      >
        <div className="apex-profile-heading">
          <h2 id={title}>{en.title}</h2>
          <button
            className="apex-profile-close"
            type="button"
            aria-label={en.close}
            onClick={() => dialog.current?.close()}
            disabled={busy && !!settings}
          >
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <p id={description}>{en.description}</p>
        {settings && (
          <form onSubmit={save}>
            <fieldset disabled={busy}>
              <label>
                {en.profile}
                <input
                  required
                  value={settings.profile}
                  onChange={(event) =>
                    updateField("profile", event.target.value)
                  }
                />
              </label>
              <label>
                {en.platform}
                <input
                  required
                  value={settings.platform}
                  onChange={(event) =>
                    updateField("platform", event.target.value)
                  }
                />
              </label>
              <label>
                {en.device}
                <select
                  value={settings.device}
                  onChange={(event) => {
                    const value = event.target.value;
                    if (isDevice(value)) updateField("device", value);
                  }}
                >
                  {Object.entries(en.devices).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {en.model}
                <input
                  value={settings.model}
                  onChange={(event) => updateField("model", event.target.value)}
                />
              </label>
              <button type="submit" className="apex-profile-primary">
                {en.save}
              </button>
            </fieldset>
          </form>
        )}
        <div role="status">{status}</div>
        <div role="alert">{error}</div>
        {!settings && error && (
          <button
            type="button"
            className="apex-profile-primary"
            onClick={() => void loadProfile()}
          >
            {en.retry}
          </button>
        )}
      </dialog>
    </>
  );
}
