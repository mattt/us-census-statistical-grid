import type { RangeResponse, Source } from "pmtiles";
import { describe, expect, it } from "vitest";
import { MeteredSource, type Meter } from "./metered-source.ts";

/** A source that returns `length` zero bytes, or fails when told to. */
class FakeSource implements Source {
  calls: [number, number, string | undefined][] = [];
  fail = false;
  getKey() {
    return "https://example.com/grid.pmtiles";
  }
  async getBytes(
    offset: number,
    length: number,
    _signal?: AbortSignal,
    etag?: string,
  ): Promise<RangeResponse> {
    this.calls.push([offset, length, etag]);
    if (this.fail) throw new DOMException("aborted", "AbortError");
    return { data: new ArrayBuffer(length), etag: '"abc"' };
  }
}

describe("MeteredSource", () => {
  it("passes reads through and counts requests and body bytes", async () => {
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
    expect(source.meter).toEqual({ requests: 2, bytes: 17_384 });
    expect(source.getKey()).toBe(inner.getKey());
  });

  it("counts a failed request without bytes", async () => {
    const inner = new FakeSource();
    inner.fail = true;
    const source = new MeteredSource(inner);
    await expect(source.getBytes(0, 100)).rejects.toThrow("aborted");
    expect(source.meter).toEqual({ requests: 1, bytes: 0 });
  });

  it("reports each change", async () => {
    const seen: Meter[] = [];
    const source = new MeteredSource(new FakeSource(), (meter) => seen.push({ ...meter }));
    await source.getBytes(0, 10);
    expect(seen).toEqual([
      { requests: 1, bytes: 0 },
      { requests: 1, bytes: 10 },
    ]);
  });
});
