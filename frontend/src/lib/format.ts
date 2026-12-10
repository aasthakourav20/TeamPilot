const dayFmt = new Intl.DateTimeFormat("en-IN", { weekday: "short", day: "numeric", month: "short" });
const timeFmt = new Intl.DateTimeFormat("en-IN", { hour: "numeric", minute: "2-digit" });

/** "2026-12-21" -> "Mon, 21 Dec" (parsed as a local date, not UTC). */
export function formatDay(iso: string): string {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return dayFmt.format(new Date(y!, (m ?? 1) - 1, d));
}

/** One day, or "<start> to <end>" when the dates differ. */
export function formatRange(start: string, end: string): string {
  return start === end ? formatDay(start) : `${formatDay(start)} to ${formatDay(end)}`;
}

/** Number plus the right word form: "1 day", "3 days". Non-whole numbers show one decimal ("1.5 days"). */
export function plural(n: number, word: string, many = `${word}s`): string {
  return `${Number.isInteger(n) ? n : n.toFixed(1)} ${n === 1 ? word : many}`;
}

/** Leave length in words; 0.5 becomes "half a day". */
export function formatDays(n: number): string {
  return n === 0.5 ? "half a day" : plural(n, "day");
}

/** File size as B, KB or MB; empty string when the size is unknown. */
export function formatBytes(n: number | null): string {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** "just now", "5 min ago", "3 h ago", "yesterday", or a date. */
export function relativeTime(iso: string, now = Date.now()): string {
  const t = new Date(iso).getTime();
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 172800) return "yesterday";
  return dayFmt.format(new Date(t));
}

/** Time of day from an ISO timestamp, in en-IN style and the browser's timezone. */
export function clock(iso: string): string {
  return timeFmt.format(new Date(iso));
}

/** First word of a full name, for friendly text such as "Approved Rahul's leave." */
export function firstName(full: string): string {
  return full.split(" ")[0] ?? full;
}
