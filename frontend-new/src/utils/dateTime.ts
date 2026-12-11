/**
 * Centralized Date & Time resolution and formatting utilities.
 *
 * Architecture:
 * 1. Database & backend timestamps are stored in UTC (ISO 8601).
 * 2. Timezone resolution priority:
 *      a) Explicit timezone override / user preference (if valid IANA identifier)
 *      b) Browser-detected timezone via Intl.DateTimeFormat().resolvedOptions().timeZone
 *      c) 'UTC' fallback
 * 3. Naive historical ISO timestamps without offset/Z are normalized as UTC
 *    in accordance with backend database provenance.
 * 4. DST transitions are handled automatically via IANA rules in Intl.DateTimeFormat.
 */

export const IST_TIMEZONE = 'Asia/Kolkata';
export const FALLBACK_TIMEZONE = 'UTC';
export const USER_TIMEZONE_STORAGE_KEY = 'voicebot_timezone';

/**
 * Validates whether a given string is a valid IANA timezone identifier.
 */
export const isValidTimezone = (tz: string | null | undefined): tz is string => {
  if (!tz || typeof tz !== 'string') return false;
  const trimmed = tz.trim();
  if (!trimmed) return false;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: trimmed });
    return true;
  } catch {
    return false;
  }
};

/**
 * Reads an explicit user timezone preference from localStorage if configured and valid.
 */
export const getStoredUserTimezonePreference = (): string | null => {
  if (typeof window === 'undefined') return null;
  try {
    const stored = window.localStorage?.getItem(USER_TIMEZONE_STORAGE_KEY);
    return isValidTimezone(stored) ? stored.trim() : null;
  } catch {
    return null;
  }
};

/**
 * Resolves the effective display IANA timezone:
 * 1. Explicit preferredTimezone argument (if valid)
 * 2. Stored user timezone preference (if valid)
 * 3. Browser-detected timezone via Intl.DateTimeFormat().resolvedOptions().timeZone
 * 4. 'UTC' fallback
 */
export const getUserTimezone = (preferredTimezone?: string | null): string => {
  if (isValidTimezone(preferredTimezone)) {
    return preferredTimezone.trim();
  }

  const storedPref = getStoredUserTimezonePreference();
  if (storedPref) {
    return storedPref;
  }

  try {
    const detected = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (isValidTimezone(detected)) {
      return detected.trim();
    }
  } catch {
    // Ignore Intl errors and fall back to UTC
  }

  return FALLBACK_TIMEZONE;
};

/**
 * Safely parses any date-like input into a valid Date object.
 * If given a naive ISO string like "2026-10-21T10:00:00" without timezone offset,
 * treats it as UTC ("2026-10-21T10:00:00Z") in line with server database storage.
 */
export const parseTimestamp = (value: string | number | Date | null | undefined): Date | null => {
  if (value === null || value === undefined || value === '') {
    return null;
  }

  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }

  if (typeof value === 'number') {
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  let str = String(value).trim();
  if (!str) return null;

  // Normalize SQLite / space-separated timestamps: 'YYYY-MM-DD HH:mm:ss...' -> 'YYYY-MM-DDTHH:mm:ss...'
  str = str.replace(/^(\d{4}-\d{2}-\d{2})\s+/, '$1T');

  // If naive ISO format YYYY-MM-DDTHH:mm:ss(.sss)? without Z or +HH:mm/-HH:mm,
  // append 'Z' because all stored DB timestamps in Tortoise/Postgres are UTC.
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(str)) {
    str += 'Z';
  }

  const d = new Date(str);
  return Number.isNaN(d.getTime()) ? null : d;
};

/**
 * Formats a timestamp into full date + time representation in the resolved timezone:
 * e.g., "21 Oct 2026, 03:30 pm"
 */
export const formatDateTime = (
  value: string | number | Date | null | undefined,
  timezone?: string | null,
  fallback = '—'
): string => {
  const d = parseTimestamp(value);
  if (!d) return fallback;

  const tz = getUserTimezone(timezone);
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: tz,
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: true,
    }).format(d);
  } catch {
    return fallback;
  }
};

/**
 * Formats a timestamp into date-only representation in the resolved timezone:
 * e.g., "21 Oct 2026"
 */
export const formatDate = (
  value: string | number | Date | null | undefined,
  timezone?: string | null,
  fallback = 'Date unknown'
): string => {
  const d = parseTimestamp(value);
  if (!d) return fallback;

  const tz = getUserTimezone(timezone);
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: tz,
      day: '2-digit',
      month: 'short',
      year: 'numeric',
    }).format(d);
  } catch {
    return fallback;
  }
};

/**
 * Formats a timestamp into time-only representation in the resolved timezone:
 * e.g., "03:30 pm" or "03:30:45 pm" when includeSeconds=true
 */
export const formatTime = (
  value: string | number | Date | null | undefined,
  timezone?: string | null,
  fallback = '',
  includeSeconds = false
): string => {
  const d = parseTimestamp(value);
  if (!d) return fallback;

  const tz = getUserTimezone(timezone);
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: tz,
      hour: '2-digit',
      minute: '2-digit',
      ...(includeSeconds ? { second: '2-digit' } : {}),
      hour12: true,
    }).format(d);
  } catch {
    return fallback;
  }
};

/**
 * Formats a timestamp into split date and time parts for tabular directory views.
 * e.g., { date: "21 Oct 2026", time: "03:30 pm" }
 */
export const formatDateTimeParts = (
  value: string | number | Date | null | undefined,
  timezone?: string | null
): { date: string; time: string } => {
  const d = parseTimestamp(value);
  if (!d) {
    return { date: 'Date unknown', time: '' };
  }

  return {
    date: formatDate(d, timezone, 'Date unknown'),
    time: formatTime(d, timezone, ''),
  };
};

/**
 * Formats a half-open [startIso, endIso) date range label in the resolved timezone.
 * Adjusts end boundary backward by 1 second to display the inclusive last day.
 */
export const formatDateRangeLabel = (
  startIso?: string | null,
  endIso?: string | null,
  timezone?: string | null
): string => {
  const s = parseTimestamp(startIso);
  const e = parseTimestamp(endIso);
  if (!s || !e) return '';

  const tz = getUserTimezone(timezone);
  const adjustedEnd = new Date(e.getTime() - 1000);
  return `${formatDate(s, tz, '')} – ${formatDate(adjustedEnd, tz, '')}`;
};

// Backward-compatible explicit IST helpers
export const formatDateTimeIST = (
  value: string | number | Date | null | undefined,
  fallback = '—'
): string => formatDateTime(value, IST_TIMEZONE, fallback);

export const formatDateIST = (
  value: string | number | Date | null | undefined,
  fallback = 'Date unknown'
): string => formatDate(value, IST_TIMEZONE, fallback);

export const formatTimeIST = (
  value: string | number | Date | null | undefined,
  fallback = ''
): string => formatTime(value, IST_TIMEZONE, fallback);

export const formatDateTimePartsIST = (
  value: string | number | Date | null | undefined
): { date: string; time: string } => formatDateTimeParts(value, IST_TIMEZONE);
