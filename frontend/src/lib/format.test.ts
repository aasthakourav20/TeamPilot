import { describe, expect, it } from "vitest";
import { formatBytes, formatDays, formatRange, plural, relativeTime } from "./format";

describe("format", () => {
  it("formats leave dates and day counts", () => {
    expect(formatRange("2026-12-21", "2026-12-29")).toBe("Mon, 21 Dec to Tue, 29 Dec");
    expect(formatRange("2026-12-21", "2026-12-21")).toBe("Mon, 21 Dec");
    expect(formatDays(0.5)).toBe("half a day");
    expect(formatDays(1)).toBe("1 day");
    expect(plural(4.5, "day")).toBe("4.5 days");
  });
  it("formats sizes and relative times", () => {
    expect(formatBytes(2_500_000)).toBe("2.4 MB");
    const now = Date.parse("2026-12-09T12:00:00Z");
    expect(relativeTime("2026-12-09T11:55:00Z", now)).toBe("5 min ago");
    expect(relativeTime("2026-12-08T10:00:00Z", now)).toBe("yesterday");
  });
});
