// Calendar days as YYYY-MM-DD text. All arithmetic is in UTC, where every day has 24 hours, so a daylight saving
// change or the reader's own time zone can never skip or repeat a day.

const DAY_MS = 86_400_000;
const ms = (iso: string) => Date.parse(`${iso}T00:00:00Z`);

export const addDays = (iso: string, n: number): string => new Date(ms(iso) + n * DAY_MS).toISOString().slice(0, 10);

/** Whole days from `from` to `to`; negative when `to` is earlier. */
export const daysBetween = (from: string, to: string): number => Math.round((ms(to) - ms(from)) / DAY_MS);

/** 0 = Monday … 6 = Sunday. */
export const weekdayOf = (iso: string): number => (new Date(ms(iso)).getUTCDay() + 6) % 7;

export const mondayOf = (iso: string): string => addDays(iso, -weekdayOf(iso));

/** The month a day is in, as YYYY-MM. */
export const monthOf = (iso: string): string => iso.slice(0, 7);

export function addMonths(month: string, n: number): string {
  const at = Number(month.slice(0, 4)) * 12 + Number(month.slice(5, 7)) - 1 + n;
  return `${Math.floor(at / 12)}-${String((at % 12) + 1).padStart(2, "0")}`;
}

export const firstDay = (month: string): string => `${month}-01`;
export const lastDay = (month: string): string => addDays(firstDay(addMonths(month, 1)), -1);

/** The same day `n` months on, or that month's last day when it is shorter. */
export function addMonthsTo(iso: string, n: number): string {
  const month = addMonths(monthOf(iso), n);
  const same = `${month}-${iso.slice(8)}`;
  return same < lastDay(month) ? same : lastDay(month);
}

export const say = (iso: string, options: Intl.DateTimeFormatOptions): string =>
  new Date(ms(iso)).toLocaleDateString("en-US", { ...options, timeZone: "UTC" });
