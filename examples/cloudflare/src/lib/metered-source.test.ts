import type { RangeResponse, Source } from "pmtiles";
import { describe, expect, it } from "vitest";
import { MeteredSource, type Meter } from "./metered-source.ts";

/** A source that returns zero bytes, up to `size`, or fails when told to. */
class FakeSource implements Source {
  calls: [number, number, string | undefined][] = [];
  signals: (AbortSignal | undefined)[] = [];
  fail = false;
  size = Infinity;
  getKey() {
    return "https://example.com/grid.pmtiles";
  }
  async getBytes(
    offset: number,
    length: number,
    signal?: AbortSignal,
    etag?: string,
  ): Promise<RangeResponse> {
    this.calls.push([offset, length, etag]);
    this.signals.push(signal);
    if (this.fail) throw new DOMException("aborted", "AbortError");
    return { data: new ArrayBuffer(Math.min(length, this.size - offset)), etag: '"abc"' };
  }
}

describe("MeteredSource", () => {
  it("passes reads through and counts reads and returned bytes", async () => {
    const inner = new FakeSource();
    const source = new MeteredSource(inner);
    const response = await source.getBytes(0, 16_384);
    await source.getBytes(500, 1_000, undefined, '"abc"');

    expect(response.data.byteLength).toBe(16_384);
    expect(response.etag).toBe('"abc"');
    expect(inner.calls).toEqual([
      [0, 16_384, undefined],
      [500, 1_000, '"abc"'],
    ]);
    expect(source.meter).toEqual({ reads: 2, bytes: 17_384 });
    expect(source.getKey()).toBe(inner.getKey());
  });

  it("counts the bytes returned, not the bytes asked for", async () => {
    const inner = new FakeSource();
    inner.size = 1_000;
    const source = new MeteredSource(inner);
    const response = await source.getBytes(900, 16_384);
    expect(response.data.byteLength).toBe(100);
    expect(source.meter).toEqual({ reads: 1, bytes: 100 });
  });

  it("passes the abort signal through", async () => {
    const inner = new FakeSource();
    const controller = new AbortController();
    await new MeteredSource(inner).getBytes(0, 10, controller.signal);
    expect(inner.signals[0]).toBe(controller.signal);
  });

  it("counts a failed read without bytes", async () => {
    const inner = new FakeSource();
    inner.fail = true;
    const source = new MeteredSource(inner);
    await expect(source.getBytes(0, 100)).rejects.toThrow("aborted");
    expect(source.meter).toEqual({ reads: 1, bytes: 0 });
  });

  it("reports each change", async () => {
    const seen: Meter[] = [];
    const source = new MeteredSource(new FakeSource(), (meter) => seen.push({ ...meter }));
    await source.getBytes(0, 10);
    expect(seen).toEqual([
      { reads: 1, bytes: 0 },
      { reads: 1, bytes: 10 },
    ]);
  });
});
