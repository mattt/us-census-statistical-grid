import { describe, expect, it } from "vitest";
import { formatAngle, formatBytes, formatPercent } from "./format.ts";

describe("formatBytes", () => {
  it("uses decimal units with three significant digits", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(999)).toBe("999 B");
    expect(formatBytes(87_457)).toBe("87.5 kB");
    expect(formatBytes(1_580_000)).toBe("1.58 MB");
    expect(formatBytes(118_097_466)).toBe("118 MB");
  });

  it("moves to the next unit when rounding reaches 1,000", () => {
    expect(formatBytes(999_499)).toBe("999 kB");
    expect(formatBytes(999_500)).toBe("1 MB");
  });
});

describe("formatPercent", () => {
  it("keeps up to two decimal places", () => {
    expect(formatPercent(87_457 / 118_097_466)).toBe("0.07%");
  });
});

describe("formatAngle", () => {
  it("keeps one decimal place", () => {
    expect(formatAngle(16.0824)).toBe("16.1°");
    expect(formatAngle(0)).toBe("0°");
  });
});
