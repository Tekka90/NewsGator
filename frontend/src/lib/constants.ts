// Shared numeric constants (units, HTTP codes, UI timings and sizes).

export const PERCENT = 100;
export const MS_PER_SECOND = 1000;
export const SECONDS_PER_MINUTE = 60;
export const MINUTES_PER_HOUR = 60;
export const HOURS_PER_DAY = 24;
export const SECONDS_PER_HOUR = SECONDS_PER_MINUTE * MINUTES_PER_HOUR;
export const MS_PER_MINUTE = MS_PER_SECOND * SECONDS_PER_MINUTE;

export const HTTP_NO_CONTENT = 204;
export const HTTP_UNAUTHORIZED = 401;

/** How long a "copied" / "saved" confirmation stays visible. */
export const FEEDBACK_MS = 2000;

export const ICON_SIZE_SM = 15;
export const ICON_SIZE_MD = 16;
export const ICON_SIZE_LG = 18;

/** Source favicons shown on a story card. */
export const MAX_SOURCE_FAVICONS = 4;
/** Default window of the daily usage chart, in days. */
export const USAGE_DAYS = 90;
/** Length of an ISO date (YYYY-MM-DD). */
export const ISO_DATE_LENGTH = 10;
export const BASE36 = 36;
