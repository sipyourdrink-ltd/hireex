/* MT-327 — Time-zone row on /account.
 *
 * The app schedules calendar-shaped emails ("today's roles", daily
 * shortlist) and sorts by "applied today" — both depend on knowing the
 * user's local TZ. Until now the app simply assumed UTC. This row lets
 * the user pick a TZ; the value persists in `localStorage` (v1) so
 * the surface ships ahead of the backend column. The mailer cron
 * follow-up reads from `users.time_zone` once the column lands. */
"use client";

import * as React from "react";

const STORAGE_KEY = "hireex.user.timezone";

interface Props {
  label: string;
}

/** Read the supported TZ list from the runtime; fall back to a curated
 *  set when `Intl.supportedValuesOf` is unavailable (older browsers). */
function getSupportedTimeZones(): string[] {
  type IntlWithSupport = typeof Intl & {
    supportedValuesOf?: (key: string) => string[];
  };
  const i = Intl as IntlWithSupport;
  if (typeof i.supportedValuesOf === "function") {
    try {
      return i.supportedValuesOf("timeZone");
    } catch {
      // fall through to defaults
    }
  }
  return [
    "Europe/Berlin",
    "Europe/London",
    "Europe/Madrid",
    "Europe/Warsaw",
    "Europe/Moscow",
    "Asia/Jerusalem",
    "America/New_York",
    "America/Los_Angeles",
    "America/Argentina/Buenos_Aires",
    "Asia/Tokyo",
    "UTC",
  ];
}

function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function formatOffset(tz: string): string {
  try {
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      timeZoneName: "shortOffset",
    });
    const parts = formatter.formatToParts(new Date());
    const offset = parts.find((p) => p.type === "timeZoneName")?.value;
    return offset ? `(${offset})` : "";
  } catch {
    return "";
  }
}

export function TimeZoneRow({ label }: Props) {
  const [tz, setTz] = React.useState<string>("");
  const [zones, setZones] = React.useState<string[]>([]);

  React.useEffect(() => {
    setZones(getSupportedTimeZones());
    const stored = window.localStorage.getItem(STORAGE_KEY);
    setTz(stored && stored.length > 0 ? stored : browserTimeZone());
  }, []);

  const onChange = React.useCallback(
    (event: React.ChangeEvent<HTMLSelectElement>) => {
      const next = event.target.value;
      setTz(next);
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // localStorage may be disabled (incognito strict mode); the UI
        // value still updates so the user gets the same-session feel.
      }
    },
    [],
  );

  if (zones.length === 0) {
    return null;
  }

  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <span className="text-sm text-muted-foreground">{label}</span>
      <label className="flex items-center gap-2 text-sm">
        <span className="sr-only">{label}</span>
        <select
          value={tz}
          onChange={onChange}
          className="max-w-[14rem] rounded-md border border-border bg-background px-2 py-1 text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={label}
        >
          {zones.map((z) => (
            <option key={z} value={z}>
              {z} {formatOffset(z)}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
