import { useRef, useState } from "react";
const en = {
  import: "Import file",
  session: "Export session",
  lap: "Export lap",
  busy: "Working…",
  error: "Transfer failed. Check the recording and connection.",
  duplicate: "This recording has already been imported.",
  done: "Imported session #",
  limit: "Recording exceeds 64 MiB.",
};
type Props = {
  token: string;
  refresh?: () => void;
  session?: number;
  lap?: number;
};
export function Exchange({ token, refresh, session, lap }: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [status, set] = useState("");
  async function transfer(file?: File) {
    if (file && file.size > 64 * 1024 * 1024) {
      set(en.limit);
      return;
    }
    set(en.busy);
    try {
      const name = "session-" + session + (lap == null ? "" : "-lap-" + lap);
      const path =
        "/api/sessions/" +
        session +
        (lap == null ? "" : "/laps/" + lap) +
        "/export";
      const response = await fetch(file ? "/api/import" : path, {
        method: file ? "POST" : "GET",
        headers: { Authorization: "Bearer " + token },
        body: file,
      });
      if (response.status === 409) {
        set(en.duplicate);
        return;
      }
      if (!response.ok) throw Error();
      if (file) {
        set(en.done + (await response.json()).session_id);
        refresh?.();
        return;
      }
      const a = document.createElement("a");
      a.download = name + ".apex";
      a.href = URL.createObjectURL(await response.blob());
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
      set("");
    } catch {
      set(en.error);
    }
  }
  return (
    <div className="exchange">
      {refresh && (
        <input
          hidden
          ref={input}
          type="file"
          accept=".apex"
          onChange={(ev) => {
            const f = ev.target.files?.[0];
            ev.target.value = "";
            if (f) void transfer(f);
          }}
        />
      )}
      <button
        disabled={status === en.busy}
        onClick={() => (refresh ? input.current?.click() : void transfer())}
      >
        {refresh ? en.import : lap == null ? en.session : en.lap}
      </button>
      {status && <small role="status">{status}</small>}
    </div>
  );
}
