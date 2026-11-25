"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, api } from "../lib/api";
import { devToken, supabase, supabaseConfigured } from "../lib/supabase";

const VIEWS = [
  ["overview", "Overview"],
  ["mastery", "Mastery"],
  ["trend", "Score trend"],
  ["history", "Sessions"],
  ["read-list", "Read list"],
  ["timers", "Upcoming"],
  ["nudges", "Nudges"],
  ["course-log", "Course log"],
  ["settings", "Settings"],
  ["courses", "Past courses"],
];

const FIELDS = [
  ["timezone", "Timezone", "text"],
  ["quiet_hours_start", "Quiet hours start", "time"],
  ["quiet_hours_end", "Quiet hours end", "time"],
  ["checkin_window_start", "Check-in window start", "time"],
  ["checkin_window_end", "Check-in window end", "time"],
  ["checkin_fixed_slot", "Fixed check-in time", "time"],
];

function when(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ------------------------------------------------------------------ sign in

function SignIn() {
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");

  async function send(event) {
    event.preventDefault();
    setError("");
    const { error: failure } = await supabase.auth.signInWithOtp({
      email,
      options: { shouldCreateUser: false },
    });
    if (failure) setError("That email cannot sign in here.");
    else setSent(true);
  }

  async function verify(event) {
    event.preventDefault();
    setError("");
    const { error: failure } = await supabase.auth.verifyOtp({ email, token: code, type: "email" });
    if (failure) setError("That code did not work. Check it, or ask for a new one.");
  }

  return (
    <div className="card">
      <h2>Sign in</h2>
      {!sent ? (
        <form onSubmit={send}>
          <label htmlFor="email">Email</label>
          <input id="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          <p>
            <button className="primary" type="submit">Email me a code</button>
          </p>
        </form>
      ) : (
        <form onSubmit={verify}>
          <p className="muted">A six-digit code is on its way to {email}.</p>
          <label htmlFor="code">Code</label>
          <input id="code" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} required />
          <p>
            <button className="primary" type="submit">Sign in</button>
          </p>
        </form>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

// --------------------------------------------------------------------- link

function LinkTelegram({ onLinked }) {
  const [requested, setRequested] = useState(false);
  const [code, setCode] = useState("");
  const [message, setMessage] = useState("");

  async function request() {
    setMessage("");
    try {
      await api("/link/request", { method: "POST" });
      setRequested(true);
    } catch (e) {
      setMessage(e.status === 429 ? "Linking is locked for a few minutes. Try again shortly." : e.message);
    }
  }

  async function verify(event) {
    event.preventDefault();
    try {
      await api("/link/verify", { method: "POST", body: { code } });
      onLinked();
    } catch (e) {
      const text = {
        400: "That code is not right.",
        410: "That code has expired. Ask for a new one.",
        423: "Too many wrong codes. Linking is locked for a few minutes.",
      };
      setMessage(text[e.status] || e.message);
    }
  }

  return (
    <div className="card">
      <h2>Link your Telegram account</h2>
      <p className="muted">
        Wiser sends a code to your Telegram chat with the bot. Enter it here once, and the
        dashboard shows your course.
      </p>
      <p>
        <button className="primary" onClick={request}>
          {requested ? "Send a new code" : "Send me a code on Telegram"}
        </button>
      </p>
      {requested && (
        <form onSubmit={verify}>
          <label htmlFor="link-code">Code from Telegram</label>
          <input id="link-code" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} />
          <p>
            <button type="submit">Link</button>
          </p>
        </form>
      )}
      {message && <p className="error">{message}</p>}
    </div>
  );
}

// -------------------------------------------------------------------- views

function ago(seconds) {
  if (seconds == null) return "never";
  if (seconds < 90) return "just now";
  if (seconds < 5400) return `${Math.round(seconds / 60)} minutes ago`;
  if (seconds < 129600) return `${Math.round(seconds / 3600)} hours ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

// Dashboard S1. The same reading as the operator's /health view.
function HealthStrip() {
  const [health, setHealth] = useState(null);
  useEffect(() => {
    api("/health").then(setHealth).catch(() => setHealth(null));
  }, []);
  if (!health) return null;
  const inbound = health.inbound.healthy === false
    ? "Messages are not reaching Wiser"
    : health.inbound.transport === "webhook"
      ? health.inbound.healthy ? "Webhook healthy" : "Webhook not checked yet"
      : "Polling for messages";
  return (
    <div className="card strip" role="status">
      <span className={`pill ${health.status === "ok" ? "good" : "bad"}`}>
        {health.status === "ok" ? "Healthy" : "Needs attention"}
      </span>
      <span>Last run {ago(health.last_run_age_s)}</span>
      <span>{inbound}</span>
      {health.scheduler_stalled && <span className="pill bad">Scheduler stalled</span>}
      {health.paused && <span className="pill warn">Paused: {health.paused_reason}</span>}
    </div>
  );
}

function Overview({ data, current }) {
  const { course, topics } = data;
  const label = { done: "good", in_progress: "warn", not_started: "" };
  return (
    <>
      {current && <HealthStrip />}
      <div className="card">
        <h2>{course.concept}</h2>
        <p className="muted">
          {course.start_date} to {course.end_date}, {course.minutes_per_day} minutes a day,{" "}
          {course.active_days} days a week. Status: {course.status}
          {course.paused_reason ? ` (paused: ${course.paused_reason})` : ""}.
        </p>
        <p>
          Completed {course.sessions_completed} of {course.sessions_planned} sessions
          {course.sessions_planned
            ? ` (${Math.round((100 * course.sessions_completed) / course.sessions_planned)}%)`
            : ""}
          .
        </p>
        <p>Next check-in: {course.next_checkin ? when(course.next_checkin) : "none scheduled"}</p>
      </div>
      <div className="card table-wrap">
        <table>
          <thead>
            <tr><th>#</th><th>Topic</th><th>Starts on study day</th><th>Status</th></tr>
          </thead>
          <tbody>
            {topics.map((t) => (
              <tr key={t.position}>
                <td>{t.position}</td>
                <td>{t.title}</td>
                <td>{t.scheduled_day}</td>
                <td><span className={`pill ${label[t.status]}`}>{t.status.replace("_", " ")}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Mastery({ data }) {
  return (
    <div className="card table-wrap">
      <table>
        <thead>
          <tr><th>Topic</th><th>Review box</th><th>Answers</th><th></th></tr>
        </thead>
        <tbody>
          {data.topics.map((t) => (
            <tr key={t.position}>
              <td>{t.title}</td>
              <td>{t.box ?? "not yet"}</td>
              <td>
                {Object.keys(t.bands).length === 0
                  ? "none yet"
                  : Object.entries(t.bands).map(([band, n]) => `${n} ${band}`).join(", ")}
              </td>
              <td>{t.weak && <span className="pill bad">weak</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Trend({ data }) {
  if (data.weeks.length === 0) return <p className="muted">No graded answers yet.</p>;
  return (
    <div className="card table-wrap">
      <table>
        <caption className="muted" style={{ textAlign: "left" }}>
          Average score by study week, from 0 to 1.
        </caption>
        <thead>
          <tr><th>Study week</th><th>Average</th><th style={{ width: "50%" }}></th><th>Answers</th></tr>
        </thead>
        <tbody>
          {data.weeks.map((w) => (
            <tr key={w.study_week}>
              <td>{w.study_week}</td>
              <td>{w.average.toFixed(2)}</td>
              <td><div className="bar" style={{ width: `${Math.round(w.average * 100)}%` }} aria-hidden /></td>
              <td>{w.answers}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function History({ data }) {
  return (
    <div className="card table-wrap">
      <table>
        <thead>
          <tr><th>#</th><th>Planned</th><th>Status</th><th>Closed</th><th>Missed</th><th>Slot</th></tr>
        </thead>
        <tbody>
          {data.sessions.map((s) => (
            <tr key={s.session_index}>
              <td>{s.session_index}</td>
              <td>{s.planned_date}</td>
              <td>{s.status}</td>
              <td>{when(s.closed_at)}</td>
              <td>{s.missed ? "yes" : ""}</td>
              <td>{s.slot_source}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ReadList({ data }) {
  const tone = { worth_reading: "good", mixed: "warn", skip: "bad" };
  return (
    <div className="card table-wrap">
      <table>
        <thead>
          <tr><th>Topic</th><th>Reading</th><th>Verdict</th></tr>
        </thead>
        <tbody>
          {data.items.map((item) => (
            <tr key={item.url}>
              <td>{item.topic_position}</td>
              <td>
                <a href={item.url} target="_blank" rel="noreferrer">{item.title || item.domain}</a>
                {item.not_recommended && <> <span className="pill bad">not recommended</span></>}
              </td>
              <td>
                {item.verdict ? (
                  <>
                    <span className={`pill ${tone[item.verdict]}`}>{item.verdict.replace("_", " ")}</span>
                    <div className="muted">{item.verdict_justification}</div>
                  </>
                ) : (
                  <span className="muted">not verified</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Timers({ data }) {
  if (data.timers.length === 0) return <p className="muted">Nothing scheduled.</p>;
  return (
    <div className="card table-wrap">
      <table>
        <thead><tr><th>When</th><th>What</th></tr></thead>
        <tbody>
          {data.timers.map((t, i) => (
            <tr key={i}><td>{when(t.due_at)}</td><td>{t.kind}{t.purpose ? `: ${t.purpose}` : ""}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Nudges({ data }) {
  if (data.nudges.length === 0) return <p className="muted">No nudges so far.</p>;
  return (
    <div className="card table-wrap">
      <table>
        <thead><tr><th>Session</th><th>Level</th><th>Policy</th><th>Due</th><th>Outcome</th></tr></thead>
        <tbody>
          {data.nudges.map((n, i) => (
            <tr key={i}>
              <td>{n.session_index}</td>
              <td>{n.level}</td>
              <td>{n.policy_id}</td>
              <td>{when(n.due_at)}</td>
              <td>{n.sent_at ? `sent ${when(n.sent_at)}` : n.dropped_reason ? `dropped: ${n.dropped_reason}` : "pending"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Dashboard C1. The course file's append-only part, read-only.
function CourseLog({ data }) {
  if (!data.available) return <p className="muted">The course file is not available.</p>;
  if (data.entries.length === 0) return <p className="muted">Nothing logged yet.</p>;
  const names = { update: "Update", session: "Session", replan: "Re-plan", reported: "Reported", readlist: "Read list change" };
  return (
    <div className="card">
      {data.entries.map((entry, i) => (
        <div key={i} className="log-entry">
          <div className="muted">
            {names[entry.kind] || entry.kind} {entry.key}
            {entry.section ? `, under ${entry.section}` : ""}
          </div>
          <pre>{entry.body}</pre>
        </div>
      ))}
    </div>
  );
}

function Courses({ data, onOpen }) {
  return (
    <div className="card table-wrap">
      <table>
        <thead><tr><th>Course</th><th>Dates</th><th>Status</th><th></th></tr></thead>
        <tbody>
          {data.courses.map((c) => (
            <tr key={c.id}>
              <td>{c.concept}</td>
              <td>{c.start_date} to {c.end_date}</td>
              <td>{c.status}</td>
              <td><button onClick={() => onOpen(c.id)}>Open</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ----------------------------------------------------------------- settings

function Calendar({ state, onChange }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function connect() {
    setBusy(true);
    try {
      const { redirect_url: url } = await api("/calendar/connect", { method: "POST" });
      sessionStorage.setItem("wiser-calendar-pending", "1");
      window.location.assign(url);
    } catch (e) {
      setMessage(e.message);
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    await api("/calendar/disconnect", { method: "POST" }).catch((e) => setMessage(e.message));
    await sleep(2000);
    setBusy(false);
    onChange();
  }

  const text = {
    connected: `Connected. Check-ins avoid busy times in ${
      (state?.busy_calendars || 1) > 1 ? `${state.busy_calendars} of your calendars` : "your calendar"
    }.`,
    pending: "Waiting for the connection to finish.",
    not_connected: "Not connected. Check-ins use your fixed time.",
    needs_reconnecting: "Needs reconnecting. Check-ins use your fixed time until you do.",
    unavailable: "Calendar connection is not set up on this server.",
  };
  return (
    <div className="card">
      <h2>Google Calendar</h2>
      <p>{text[state?.state] || ""}</p>
      {state?.state === "connected" && <BusyCalendars onChange={onChange} />}
      {state?.state === "connected" ? (
        <button onClick={disconnect} disabled={busy}>Disconnect calendar</button>
      ) : state?.state !== "unavailable" ? (
        <button className="primary" onClick={connect} disabled={busy}>Connect calendar</button>
      ) : null}
      {message && <p className="error">{message}</p>}
    </div>
  );
}

// Slot-picker C2. Which calendars count as busy; the primary one by default.
function BusyCalendars({ onChange }) {
  const [calendars, setCalendars] = useState(null);
  const [chosen, setChosen] = useState([]);
  const [message, setMessage] = useState("");

  useEffect(() => {
    api("/calendar/calendars")
      .then(({ calendars: list }) => {
        setCalendars(list);
        setChosen(list.filter((c) => c.selected).map((c) => c.id));
      })
      .catch((e) => setMessage(e.message));
  }, []);

  async function save() {
    setMessage("");
    try {
      await api("/calendar/calendars", { method: "POST", body: { calendar_ids: chosen } });
      setMessage("Saved. Your next check-in is being re-picked.");
      await sleep(2000);
      onChange();
    } catch (e) {
      setMessage(e.status === 422 ? "Choose at least one calendar." : e.message);
    }
  }

  if (!calendars) return message ? <p className="error">{message}</p> : null;
  return (
    <fieldset className="calendars">
      <legend>Calendars that count as busy</legend>
      {calendars.map((c) => (
        <label key={c.id} className="check">
          <input
            type="checkbox"
            checked={chosen.includes(c.id)}
            onChange={(e) =>
              setChosen(e.target.checked ? [...chosen, c.id] : chosen.filter((id) => id !== c.id))
            }
          />
          {c.name}{c.primary ? " (primary)" : ""}
        </label>
      ))}
      <p className="row">
        <button onClick={save} disabled={chosen.length === 0}>Save calendars</button>
        <span>{message}</span>
      </p>
    </fieldset>
  );
}

function Settings({ data, onSaved }) {
  const [values, setValues] = useState(data.values);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);

  // Dashboard S3. The next check-in these values would give, before saving.
  useEffect(() => {
    const changed = Object.fromEntries(
      Object.entries(values).filter(([key, value]) => value !== data.values[key]),
    );
    if (Object.keys(changed).length === 0) {
      setPreview(null);
      return undefined;
    }
    const timer = setTimeout(() => {
      api("/settings/preview", { method: "POST", body: { values: changed } })
        .then((result) => setPreview({ ...result, refusal: null }))
        .catch((e) => setPreview({ refusal: e.detail?.message || e.message }));
    }, 600);
    return () => clearTimeout(timer);
  }, [values, data.values]);

  async function save(event) {
    event.preventDefault();
    setError("");
    const changed = Object.fromEntries(
      Object.entries(values).filter(([key, value]) => value !== data.values[key]),
    );
    if (Object.keys(changed).length === 0) return;
    try {
      const { version } = await api("/settings", { method: "POST", body: { values: changed } });
      setStatus("Saving...");
      for (let i = 0; i < 20; i += 1) {
        await sleep(1000);
        const latest = await api("/settings");
        if (latest.version !== version) {
          setStatus("Saved.");
          onSaved();
          return;
        }
      }
      setStatus("Still saving. Refresh in a moment.");
    } catch (e) {
      setError(e.detail?.message || e.message);
    }
  }

  return (
    <>
      <form className="card" onSubmit={save}>
        <h2>Schedule</h2>
        {FIELDS.map(([key, label, type]) => (
          <div key={key}>
            <label htmlFor={key}>{label}</label>
            <input
              id={key}
              type={type}
              value={values[key] || ""}
              onChange={(e) => setValues({ ...values, [key]: e.target.value })}
            />
          </div>
        ))}
        {data.pending_timezone && (
          <p className="muted">
            Timezone changes to {data.pending_timezone} from {data.pending_timezone_from}.
          </p>
        )}
        <p className="muted">A new timezone applies from your next day.</p>
        {preview && (
          <p className={preview.refusal ? "error" : "preview"} aria-live="polite">
            {preview.refusal
              ? preview.refusal
              : !preview.next_checkin
                ? "No check-in is scheduled, so nothing moves yet."
                : preview.changed
                  ? `With these values, your next check-in moves to ${when(preview.next_checkin)} (was ${when(preview.current)}).`
                  : `Your next check-in stays at ${when(preview.next_checkin)}.`}
            {preview.timezone_from && !preview.refusal
              ? ` The new timezone applies from ${preview.timezone_from}.`
              : ""}
          </p>
        )}
        <p className="row">
          <button className="primary" type="submit">Save</button>
          <span>{status}</span>
        </p>
        {error && <p className="error">{error}</p>}
      </form>
      <Calendar state={data.calendar} onChange={onSaved} />
    </>
  );
}

// --------------------------------------------------------------------- page

const RENDER = {
  overview: Overview,
  mastery: Mastery,
  trend: Trend,
  history: History,
  "read-list": ReadList,
  timers: Timers,
  nudges: Nudges,
  "course-log": CourseLog,
};

function Dashboard({ email }) {
  const [view, setView] = useState("overview");
  const [courseId, setCourseId] = useState(null);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  const load = useCallback(async () => {
    setError("");
    setData(null);
    const path = view === "courses" ? "/courses" : view === "settings" ? "/settings" : `/${view === "overview" ? "course" : view}`;
    const query = courseId && !["settings", "courses"].includes(view) ? `?course_id=${courseId}` : "";
    try {
      setData(await api(path + query));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setError("No course yet. Start one on Telegram.");
      else setError(e.message);
    }
  }, [view, courseId, tick]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    // Back from Composio's consent page: poll until the connection settles.
    if (sessionStorage.getItem("wiser-calendar-pending") !== "1") return;
    sessionStorage.removeItem("wiser-calendar-pending");
    setView("settings");
    (async () => {
      for (let i = 0; i < 40; i += 1) {
        const state = await api("/calendar/status").catch(() => null);
        if (state && state.state !== "pending") break;
        await sleep(3000);
      }
      setTick((t) => t + 1);
    })();
  }, []);

  const View = RENDER[view];
  return (
    <>
      <div className="row">
        <span className="muted">Signed in as {email}</span>
        {!devToken && <button onClick={() => supabase.auth.signOut()}>Sign out</button>}
        {courseId && <button onClick={() => setCourseId(null)}>Back to the current course</button>}
      </div>
      <nav className="tabs" role="tablist">
        {VIEWS.map(([key, label]) => (
          <button key={key} role="tab" aria-selected={view === key} onClick={() => setView(key)}>
            {label}
          </button>
        ))}
      </nav>
      {error && <p className="error">{error}</p>}
      {!error && !data && <p className="muted">Loading...</p>}
      {data && view === "settings" && <Settings data={data} onSaved={() => setTick((t) => t + 1)} />}
      {data && view === "courses" && (
        <Courses data={data} onOpen={(id) => { setCourseId(id); setView("overview"); }} />
      )}
      {data && View && <View data={data} current={!courseId} />}
    </>
  );
}

export default function Page() {
  const [session, setSession] = useState(undefined);
  const [me, setMe] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (devToken) {
      setSession({ dev: true });
      return undefined;
    }
    if (!supabaseConfigured) return undefined;
    supabase.auth.getSession().then(({ data }) => setSession(data.session));
    const { data } = supabase.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, []);

  const loadMe = useCallback(async () => {
    setError("");
    try {
      setMe(await api("/me"));
    } catch (e) {
      setMe(null);
      setError(e.status === 403 ? "This account is not allowed to use this dashboard." : e.message);
    }
  }, []);

  useEffect(() => {
    if (session) loadMe();
    else setMe(null);
  }, [session, loadMe]);

  return (
    <main>
      <h1>Wiser</h1>
      <p className="muted">Your course, in detail.</p>
      {!supabaseConfigured && !devToken && (
        <p className="error">The dashboard is not configured on this server.</p>
      )}
      {devToken && <p className="muted">Local development sign-in.</p>}
      {supabaseConfigured && !devToken && session === null && <SignIn />}
      {error && (
        <div className="card">
          <p className="error">{error}</p>
          <button onClick={() => supabase.auth.signOut()}>Sign out</button>
        </div>
      )}
      {me && !me.linked && <LinkTelegram onLinked={loadMe} />}
      {me && me.linked && <Dashboard email={me.email} />}
    </main>
  );
}
