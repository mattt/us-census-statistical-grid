import type { RangeResponse, Source } from "pmtiles";

export type Meter = { requests: number; bytes: number };

/**
 * A PMTiles source that counts the range requests that it makes and the bytes
 * of their response bodies. Every read of the archive goes through getBytes,
 * so the counts include the header, the directories, and the tiles.
 *
 * Each call is one HTTP request from the page. A redirect that the browser
 * follows, as from Hugging Face to its storage, is part of the same request.
 */
export class MeteredSource implements Source {
  readonly meter: Meter = { requests: 0, bytes: 0 };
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
    // Count the request when it starts, so that an aborted request still counts.
    this.meter.requests += 1;
    this.#onChange(this.meter);
    const response = await this.#inner.getBytes(offset, length, signal, etag);
    this.meter.bytes += response.data.byteLength;
    this.#onChange(this.meter);
    return response;
  }
}
