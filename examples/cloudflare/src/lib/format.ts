// Sizes in decimal units, as in the repository's README: 1 MB is 1,000,000 bytes.
const UNITS = ["B", "kB", "MB", "GB"] as const;

const threeDigits = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 3 });
const wholeNumber = new Intl.NumberFormat("en-US");
const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 2 });

/** Formats a byte count with three significant digits, such as "1.58 MB". */
export function formatBytes(bytes: number): string {
  let unit = 0;
  let value = bytes;
  // Round first, so that 999,999 bytes reads "1 MB", not "1,000 kB".
  while (unit < UNITS.length - 1 && Number(value.toPrecision(3)) >= 1000) {
    value /= 1000;
    unit += 1;
  }
  return `${threeDigits.format(value)} ${UNITS[unit]}`;
}

export function formatCount(count: number): string {
  return wholeNumber.format(count);
}

export function formatPercent(fraction: number): string {
  return percent.format(fraction);
}

const angle = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

/** Formats an angle in degrees with one decimal place, such as "16.1°". */
export function formatAngle(degrees: number): string {
  return `${angle.format(degrees)}°`;
}
