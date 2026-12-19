import type { RangeResponse, Source } from "pmtiles";

export type Meter = { reads: number; bytes: number };

/**
 * A PMTiles source that counts reads of the archive and the bytes that they
 * return to the map. Every read goes through getBytes, so the counts include
 * the header, the directories, and the tiles.
 *
 * A read is one call, not one HTTP exchange: the browser may answer it from
 * its cache, follow a redirect, or, inside FetchSource, send a second request.
 * A read that fails or is cancelled counts, but adds no bytes, also when some
 * bytes arrived before it failed.
 */
export class MeteredSource implements Source {
  readonly meter: Meter = { reads: 0, bytes: 0 };
  readonly #inner: Source;
  readonly #onChange: (meter: Meter) => void;

  constructor(inner: Source, onChange: (meter: Meter) => void = () => {}) {
    this.#inner = inner;
    this.#onChange = onChange;
  }

  getKey(): string {
    return this.#inner.getKey();
  }

  async getBytes(
    offset: number,
    length: number,
    signal?: AbortSignal,
    etag?: string,
  ): Promise<RangeResponse> {
    // Count the read when it starts, so that a failed read still counts.
    this.meter.reads += 1;
    this.#onChange(this.meter);
    const response = await this.#inner.getBytes(offset, length, signal, etag);
    this.meter.bytes += response.data.byteLength;
    this.#onChange(this.meter);
    return response;
  }
}
