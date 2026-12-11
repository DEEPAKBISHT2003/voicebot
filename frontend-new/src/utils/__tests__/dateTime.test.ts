import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  USER_TIMEZONE_STORAGE_KEY,
  isValidTimezone,
  getUserTimezone,
  parseTimestamp,
  formatDateTime,
  formatDate,
  formatTime,
  formatDateTimeParts,
  formatDateRangeLabel,
  formatDateTimeIST,
  formatDateIST,
  formatTimeIST,
  formatDateTimePartsIST,
} from '../dateTime';

describe('dateTime utility (IST Asia/Kolkata)', () => {
  it('correctly parses UTC ISO string with Z and converts to IST (+05:30)', () => {
    // 10:00:00 UTC = 15:30:00 IST (03:30 pm)
    const utcIso = '2026-10-21T10:00:00Z';
    const formatted = formatDateTimeIST(utcIso);
    expect(formatted).toBe('21 Oct 2026, 03:30 pm');

    const parts = formatDateTimePartsIST(utcIso);
    expect(parts.date).toBe('21 Oct 2026');
    expect(parts.time).toBe('03:30 pm');
  });

  it('correctly parses ISO string with explicit timezone offset', () => {
    // 15:30:00 +05:30 = 03:30 pm IST
    const offsetIso = '2026-10-21T15:30:00+05:30';
    const parts = formatDateTimePartsIST(offsetIso);
    expect(parts.date).toBe('21 Oct 2026');
    expect(parts.time).toBe('03:30 pm');
  });

  it('correctly parses SQLite space-separated timestamps with microsecond precision and offset', () => {
    // 17:40:09 UTC = 23:10:09 IST (11:10 pm)
    const sqliteIso = '2026-10-21 17:40:09.738686+00:00';
    const parts = formatDateTimePartsIST(sqliteIso);
    expect(parts.date).toBe('21 Oct 2026');
    expect(parts.time).toBe('11:10 pm');
    expect(formatDateTimeIST(sqliteIso)).toBe('21 Oct 2026, 11:10 pm');
  });

  it('safely handles naive ISO strings by treating them as UTC database timestamps', () => {
    // 04:15:00 UTC = 09:45:00 IST (09:45 am)
    const naiveIso = '2026-05-10T04:15:00';
    const parts = formatDateTimePartsIST(naiveIso);
    expect(parts.date).toBe('10 May 2026');
    expect(parts.time).toBe('09:45 am');
  });

  it('safely handles space-separated naive timestamps', () => {
    // 04:15:00 UTC = 09:45:00 IST (09:45 am)
    const naiveSpace = '2026-05-10 04:15:00';
    const parts = formatDateTimePartsIST(naiveSpace);
    expect(parts.date).toBe('10 May 2026');
    expect(parts.time).toBe('09:45 am');
  });

  it('handles midnight boundary across days accurately', () => {
    // 2026-10-21 21:00:00 UTC + 5:30 = 2026-10-22 02:30:00 IST
    const lateUtc = '2026-10-21T21:00:00Z';
    const parts = formatDateTimePartsIST(lateUtc);
    expect(parts.date).toBe('22 Oct 2026');
    expect(parts.time).toBe('02:30 am');
  });

  it('handles null, undefined, empty strings, and invalid dates gracefully', () => {
    expect(formatDateTimeIST(null)).toBe('—');
    expect(formatDateTimeIST(undefined)).toBe('—');
    expect(formatDateTimeIST('')).toBe('—');
    expect(formatDateTimeIST('invalid-date-string')).toBe('—');

    expect(formatDateIST(null)).toBe('Date unknown');
    expect(formatTimeIST(null)).toBe('');

    const emptyParts = formatDateTimePartsIST(null);
    expect(emptyParts.date).toBe('Date unknown');
    expect(emptyParts.time).toBe('');

    const invalidParts = formatDateTimePartsIST('not-a-date');
    expect(invalidParts.date).toBe('Date unknown');
    expect(invalidParts.time).toBe('');
  });

  it('handles native Date objects and numeric epoch timestamps', () => {
    const d = new Date('2026-10-21T10:00:00Z');
    expect(formatDateIST(d)).toBe('21 Oct 2026');
    expect(formatTimeIST(d)).toBe('03:30 pm');

    const epochMs = d.getTime();
    expect(formatDateTimeIST(epochMs)).toBe('21 Oct 2026, 03:30 pm');
  });
});

describe('dateTime multi-region timezone resolution and DST support', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.removeItem(USER_TIMEZONE_STORAGE_KEY);
  });

  const TARGET_UTC = '2026-12-08T08:31:35.000Z';

  it('renders 2026-12-08T08:31:35.000Z accurately across global regions (winter / standard time)', () => {
    expect(formatDateTime(TARGET_UTC, 'Asia/Kolkata')).toBe('08 Dec 2026, 02:01 pm');
    expect(formatTime(TARGET_UTC, 'Asia/Kolkata', '', true)).toBe('02:01:35 pm');

    expect(formatDateTime(TARGET_UTC, 'America/New_York')).toBe('08 Dec 2026, 03:31 am');
    expect(formatDateTime(TARGET_UTC, 'America/Toronto')).toBe('08 Dec 2026, 03:31 am');
    expect(formatDateTime(TARGET_UTC, 'America/Los_Angeles')).toBe('08 Dec 2026, 12:31 am');
    expect(formatDateTime(TARGET_UTC, 'America/Vancouver')).toBe('08 Dec 2026, 01:31 am');
    expect(formatDateTime(TARGET_UTC, 'UTC')).toBe('08 Dec 2026, 08:31 am');
  });

  it('automatically handles Daylight Saving Time (summer vs winter) via IANA rules', () => {
    const winterUtc = '2026-01-15T15:00:00.000Z';
    const summerUtc = '2026-07-15T15:00:00.000Z';

    // America/New_York & America/Toronto: EST (-05:00) in Jan, EDT (-04:00) in Jul
    expect(formatTime(winterUtc, 'America/New_York')).toBe('10:00 am');
    expect(formatTime(summerUtc, 'America/New_York')).toBe('11:00 am');
    expect(formatTime(winterUtc, 'America/Toronto')).toBe('10:00 am');
    expect(formatTime(summerUtc, 'America/Toronto')).toBe('11:00 am');

    // America/Los_Angeles & America/Vancouver: PST (-08:00) in Jan, PDT (-07:00) in Jul
    expect(formatTime(winterUtc, 'America/Los_Angeles')).toBe('07:00 am');
    expect(formatTime(summerUtc, 'America/Los_Angeles')).toBe('08:00 am');
    expect(formatTime(winterUtc, 'America/Vancouver')).toBe('07:00 am');
    expect(formatTime(summerUtc, 'America/Vancouver')).toBe('08:00 am');

    // Asia/Kolkata (+05:30) and UTC have no DST shift
    expect(formatTime(winterUtc, 'Asia/Kolkata')).toBe('08:30 pm');
    expect(formatTime(summerUtc, 'Asia/Kolkata')).toBe('08:30 pm');
    expect(formatTime(winterUtc, 'UTC')).toBe('03:00 pm');
    expect(formatTime(summerUtc, 'UTC')).toBe('03:00 pm');
  });

  it('follows resolution priority: explicit preference -> stored preference -> browser -> UTC', () => {
    const RealDateTimeFormat = Intl.DateTimeFormat;
    const resolvedMock = vi.spyOn(Intl, 'DateTimeFormat').mockImplementation(function (
      this: unknown,
      locales?: string | string[],
      options?: Intl.DateTimeFormatOptions
    ) {
      const fmt = new RealDateTimeFormat(locales, options);
      if (!options?.timeZone) {
        return {
          ...fmt,
          resolvedOptions: () => ({ ...fmt.resolvedOptions(), timeZone: 'America/Toronto' }),
        } as Intl.DateTimeFormat;
      }
      return fmt;
    } as unknown as typeof Intl.DateTimeFormat);

    // 3. Browser detected
    expect(getUserTimezone()).toBe('America/Toronto');

    // 2. Stored user preference overrides browser
    window.localStorage.setItem(USER_TIMEZONE_STORAGE_KEY, 'America/Los_Angeles');
    expect(getUserTimezone()).toBe('America/Los_Angeles');

    // 1. Explicit parameter overrides stored preference and browser
    expect(getUserTimezone('Asia/Kolkata')).toBe('Asia/Kolkata');

    // Invalid explicit timezone falls back to stored preference / browser
    expect(getUserTimezone('Invalid/Zone')).toBe('America/Los_Angeles');

    // Invalid stored preference falls back to browser
    window.localStorage.setItem(USER_TIMEZONE_STORAGE_KEY, 'Not/A_Zone');
    expect(getUserTimezone()).toBe('America/Toronto');

    resolvedMock.mockRestore();
  });

  it('falls back to UTC when browser timezone is unavailable or invalid', () => {
    const RealDateTimeFormat = Intl.DateTimeFormat;
    vi.spyOn(Intl, 'DateTimeFormat').mockImplementation(function (
      this: unknown,
      locales?: string | string[],
      options?: Intl.DateTimeFormatOptions
    ) {
      const fmt = new RealDateTimeFormat(locales, options);
      if (!options?.timeZone) {
        return {
          ...fmt,
          resolvedOptions: () => ({ ...fmt.resolvedOptions(), timeZone: '' }),
        } as Intl.DateTimeFormat;
      }
      return fmt;
    } as unknown as typeof Intl.DateTimeFormat);

    expect(getUserTimezone()).toBe('UTC');
    expect(isValidTimezone('Invalid/Timezone')).toBe(false);
    expect(isValidTimezone('America/New_York')).toBe(true);
  });

  it('consistently parses Z, +00:00, non-zero offsets, and naive historical UTC timestamps', () => {
    const withZ = '2026-12-08T08:31:35.000Z';
    const withPlusZero = '2026-12-08T08:31:35+00:00';
    const withNonZeroOffset = '2026-12-08T03:31:35-05:00'; // same instant
    const naiveHistorical = '2026-12-08T08:31:35'; // DB UTC provenance

    for (const tz of ['America/New_York', 'Asia/Kolkata', 'UTC']) {
      const expected = formatDateTime(withZ, tz);
      expect(formatDateTime(withPlusZero, tz)).toBe(expected);
      expect(formatDateTime(withNonZeroOffset, tz)).toBe(expected);
      expect(formatDateTime(naiveHistorical, tz)).toBe(expected);
    }

    expect(parseTimestamp(naiveHistorical)?.toISOString()).toBe('2026-12-08T08:31:35.000Z');
  });

  it('formats date range labels and split parts consistently for a given timezone', () => {
    expect(
      formatDateRangeLabel('2026-12-08T00:00:00+00:00', '2026-12-09T00:00:00+00:00', 'UTC')
    ).toBe('08 Dec 2026 – 08 Dec 2026');

    expect(
      formatDateTimeParts('2026-12-08T08:31:35.000Z', 'America/Los_Angeles')
    ).toEqual({
      date: '08 Dec 2026',
      time: '12:31 am',
    });

    expect(formatDate('2026-12-08T08:31:35.000Z', 'America/New_York')).toBe('08 Dec 2026');
  });
});
