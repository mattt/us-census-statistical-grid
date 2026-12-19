// Runs in the Workers runtime with a local R2 bucket (vitest.config.ts).
// Each test sends requests through serve() with a bucket that records every
// call, and afterEach checks the Worker's limit: at most two R2 operations,
// head() and get(), for any request.
import { env, exports } from "cloudflare:workers";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { evaluatePreconditions, ifRangeMatches, objectKey, parseRange, serve } from "./index.ts";

const KEY = "data/2026-11/test.pmtiles";
const URL = `https://example.com/${KEY}`;
const SIZE = 1000;
const BYTES = Uint8Array.from({ length: SIZE }, (_, i) => i % 251);

let etag: string;
// The R2 calls of each request in the current test.
let requests: string[][] = [];

beforeEach(async () => {
  requests = [];
  const object = await env.GRID.put(KEY, BYTES);
  etag = object!.httpEtag;
  await env.GRID.put("secret.txt", "not for the public");
  await env.GRID.put("data/typed.json", "{}", {
    httpMetadata: { contentType: "application/json" },
  });
});

afterEach(() => {
  for (const calls of requests) {
    expect(calls.length).toBeLessThanOrEqual(2);
    for (const call of calls) expect(["head", "get"]).toContain(call);
  }
});

type Fault = (bucket: R2Bucket, ...args: unknown[]) => unknown;

/** The test bucket, with each call recorded and some methods replaced. */
function recorded(calls: string[], faults: Record<string, Fault>): R2Bucket {
  return new Proxy(env.GRID, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (typeof value !== "function") return value;
      return (...args: unknown[]) => {
        calls.push(String(name));
        const fault = faults[String(name)];
        return fault ? fault(target, ...args) : value.apply(target, args);
      };
    },
  });
}

function get(headers: HeadersInit = {}, method = "GET", url = URL, faults = {}) {
  const calls: string[] = [];
  requests.push(calls);
  return serve(new Request(url, { method, headers }), recorded(calls, faults));
}

async function bytes(response: Response) {
  return new Uint8Array(await response.arrayBuffer());
}

describe("GET", () => {
  it("returns the whole object with its headers", async () => {
    const response = await get();
    expect(response.status).toBe(200);
    expect(await bytes(response)).toEqual(BYTES);
    expect(response.headers.get("Content-Length")).toBe(String(SIZE));
    expect(response.headers.get("Accept-Ranges")).toBe("bytes");
    expect(response.headers.get("ETag")).toBe(etag);
    expect(response.headers.get("Cache-Control")).toBe("public, max-age=86400");
    expect(response.headers.get("Content-Type")).toBe("application/octet-stream");
  });

  it("returns a stored content type", async () => {
    const response = await get({}, "GET", "https://example.com/data/typed.json");
    expect(response.headers.get("Content-Type")).toBe("application/json");
  });

  it("is the Worker's fetch handler", async () => {
    const response = await exports.default.fetch(
      new Request(URL, { headers: { Range: "bytes=0-9" } }),
    );
    expect(response.status).toBe(206);
    expect(await bytes(response)).toEqual(BYTES.slice(0, 10));
  });
});

describe("Range (RFC 9110, section 14)", () => {
  it("returns a closed range with 206 and Content-Range", async () => {
    const response = await get({ Range: "bytes=100-199" });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 100-199/${SIZE}`);
    expect(response.headers.get("Content-Length")).toBe("100");
    expect(response.headers.get("Accept-Ranges")).toBe("bytes");
    expect(response.headers.get("ETag")).toBe(etag);
    expect(response.headers.get("Cache-Control")).toBe("public, max-age=86400");
    expect(await bytes(response)).toEqual(BYTES.slice(100, 200));
  });

  it("returns an open range to the end", async () => {
    const response = await get({ Range: "bytes=900-" });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 900-999/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(900));
  });

  it("returns a suffix range", async () => {
    const response = await get({ Range: "bytes=-10" });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 990-999/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(990));
  });

  it("shortens a range that ends past the object (14.1.2)", async () => {
    const response = await get({ Range: "bytes=990-5000" });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 990-999/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(990));
  });

  it("matches the range unit without regard to case (14.1)", async () => {
    const response = await get({ Range: "Bytes=0-1" });
    expect(response.status).toBe(206);
    expect(await bytes(response)).toEqual(BYTES.slice(0, 2));
  });

  it("answers a range that starts past the object with 416 (14.1.2)", async () => {
    for (const range of [
      `bytes=${SIZE}-${SIZE + 10}`,
      "bytes=18446744073709551616-18446744073709551616",
    ]) {
      const response = await get({ Range: range });
      expect(response.status, range).toBe(416);
      expect(response.headers.get("Content-Range")).toBe(`bytes */${SIZE}`);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
  });

  it("answers an empty suffix range with 416 (14.1.2)", async () => {
    const response = await get({ Range: "bytes=-0" });
    expect(response.status).toBe(416);
    expect(response.headers.get("Content-Range")).toBe(`bytes */${SIZE}`);
  });

  it("returns the whole object with 200 for a range that covers it, or several ranges", async () => {
    for (const range of [
      "bytes=0-",
      "bytes=-1500",
      "bytes=0-99999999999999999999",
      "bytes=0-9,20-29",
    ]) {
      const response = await get({ Range: range });
      expect(response.status, range).toBe(200);
      expect(await bytes(response)).toEqual(BYTES);
    }
  });

  it("returns the range when If-Range names the current ETag (13.1.5)", async () => {
    const response = await get({ Range: "bytes=0-9", "If-Range": etag });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 0-9/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(0, 10));
  });

  it.each([
    ["another ETag", '"other"'],
    ["a weak ETag", "W/<etag>"],
    ["a date", "Tue, 01 Dec 2026 00:00:00 GMT"],
  ])("returns the whole object when If-Range is %s (13.1.5)", async (_, tag) => {
    const response = await get({ Range: "bytes=0-9", "If-Range": tag.replace("<etag>", etag) });
    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Range")).toBeNull();
    expect(await bytes(response)).toEqual(BYTES);
  });

  it("returns the whole object for an unsatisfiable range when If-Range does not match", async () => {
    const response = await get({ Range: `bytes=${SIZE}-`, "If-Range": '"other"' });
    expect(response.status).toBe(200);
    expect(await bytes(response)).toEqual(BYTES);
  });
});

describe("HEAD", () => {
  it("returns the headers without a body, and ignores Range", async () => {
    const response = await get({ Range: "bytes=0-9" }, "HEAD");
    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Length")).toBe(String(SIZE));
    expect(response.headers.get("ETag")).toBe(etag);
    expect(response.headers.get("Accept-Ranges")).toBe("bytes");
    expect(response.headers.get("Content-Range")).toBeNull();
    expect(await response.text()).toBe("");
  });

  it("answers If-None-Match with 304", async () => {
    const response = await get({ "If-None-Match": etag }, "HEAD");
    expect(response.status).toBe(304);
  });
});

describe("preconditions (RFC 9110, section 13.2.2)", () => {
  it("answers a matching If-None-Match with 304 and the validators", async () => {
    const response = await get({ "If-None-Match": etag, Range: "bytes=0-9" });
    expect(response.status).toBe(304);
    expect(response.headers.get("ETag")).toBe(etag);
    expect(response.headers.get("Cache-Control")).toBe("public, max-age=86400");
    expect(await response.text()).toBe("");
  });

  it("compares If-None-Match weakly", async () => {
    expect((await get({ "If-None-Match": `"other", W/${etag}` })).status).toBe(304);
  });

  it("returns the object for another ETag", async () => {
    const response = await get({ "If-None-Match": '"other"', Range: "bytes=0-9" });
    expect(response.status).toBe(206);
  });

  it("answers a different If-Match with 412", async () => {
    const response = await get({ "If-Match": '"other"', Range: "bytes=0-9" });
    expect(response.status).toBe(412);
    expect(response.headers.get("ETag")).toBe(etag);
  });

  it("returns the range for a matching If-Match", async () => {
    const response = await get({ "If-Match": etag, Range: "bytes=0-9" });
    expect(response.status).toBe(206);
    expect(await bytes(response)).toEqual(BYTES.slice(0, 10));
  });

  it("evaluates preconditions before the range and If-Range", async () => {
    const unsatisfiable = await get({ "If-None-Match": etag, Range: `bytes=${SIZE}-` });
    expect(unsatisfiable.status).toBe(304);
    const outdated = await get({ "If-None-Match": etag, Range: "bytes=0-9", "If-Range": '"old"' });
    expect(outdated.status).toBe(304);
  });
});

describe("R2 operations", () => {
  it.each([
    ["a missing key", {}, "GET", "https://example.com/data/2026-11/missing.pmtiles", ["head"]],
    ["a path outside data/", {}, "GET", "https://example.com/secret.txt", []],
    ["another method", {}, "POST", URL, []],
    ["HEAD", { Range: "bytes=0-9" }, "HEAD", URL, ["head"]],
    ["304", { "If-None-Match": "<etag>" }, "GET", URL, ["head"]],
    ["416", { Range: `bytes=${SIZE}-` }, "GET", URL, ["head"]],
    ["206", { Range: "bytes=0-9" }, "GET", URL, ["head", "get"]],
    [
      "200 for an outdated If-Range",
      { Range: `bytes=${SIZE}-`, "If-Range": '"old"' },
      "GET",
      URL,
      ["head", "get"],
    ],
  ])("reads %s with the calls listed", async (_, headers, method, url, expected) => {
    // etag is set in beforeEach, after it.each builds its table.
    const fixed = Object.fromEntries(
      Object.entries(headers).map(([name, value]) => [name, value.replace("<etag>", etag)]),
    );
    await get(fixed, method, url);
    expect(requests.at(-1)).toEqual(expected);
  });

  it("answers a storage fault with an uncached 503", async () => {
    const fail = () => Promise.reject(new Error("R2 is unavailable"));
    for (const faults of [{ head: fail }, { get: fail }]) {
      const response = await get({ Range: "bytes=0-9" }, "GET", URL, faults);
      expect(response.status).toBe(503);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
  });

  it("answers with 503 when the object changes between head() and get()", async () => {
    const replace: Fault = async (bucket, key, options) => {
      await bucket.put(KEY, new Uint8Array(SIZE).fill(7));
      return bucket.get(key as string, options as R2GetOptions);
    };
    const response = await get({ Range: "bytes=0-9" }, "GET", URL, { get: replace });
    expect(response.status).toBe(503);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
  });
});

describe("keys and methods", () => {
  it("answers a missing key with 404", async () => {
    const response = await get({}, "GET", "https://example.com/data/2026-11/missing.pmtiles");
    expect(response.status).toBe(404);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
  });

  it("does not serve keys outside data/", async () => {
    for (const path of [
      "/secret.txt",
      "/data/../secret.txt",
      "/data/%2e%2e/secret.txt",
      "/data/",
    ]) {
      const response = await get({}, "GET", `https://example.com${path}`);
      expect(response.status, path).toBe(404);
    }
  });

  it("answers other methods with 405 and leaves the object", async () => {
    for (const method of ["POST", "PUT", "DELETE"]) {
      const response = await get({}, method);
      expect(response.status, method).toBe(405);
      expect(response.headers.get("Allow")).toBe("GET, HEAD");
    }
    expect(await env.GRID.head(KEY)).not.toBeNull();
  });
});

describe("objectKey", () => {
  it("keeps plain keys under data/", () => {
    expect(objectKey("/data/2026-11/grid_2026-11.pmtiles")).toBe(
      "data/2026-11/grid_2026-11.pmtiles",
    );
    expect(objectKey("/data/a%20b")).toBeNull();
    expect(objectKey("/data//x")).toBeNull();
    expect(objectKey("/data/../x")).toBeNull();
    expect(objectKey("/other/x")).toBeNull();
  });
});

describe("ifRangeMatches (RFC 9110, section 13.1.5)", () => {
  it("matches no header and the same strong tag only", () => {
    expect(ifRangeMatches(null, '"a"')).toBe(true);
    expect(ifRangeMatches('"a"', '"a"')).toBe(true);
    expect(ifRangeMatches('"b"', '"a"')).toBe(false);
    expect(ifRangeMatches('W/"a"', '"a"')).toBe(false);
    expect(ifRangeMatches("Tue, 01 Dec 2026 00:00:00 GMT", '"a"')).toBe(false);
  });
});

describe("evaluatePreconditions (RFC 9110, section 13.2.2)", () => {
  const tag = '"abc"';
  const check = (headers: Record<string, string>) =>
    evaluatePreconditions(new Headers(headers), tag);

  it("orders If-Match before If-None-Match", () => {
    expect(check({ "If-Match": '"x"', "If-None-Match": tag })).toBe(412);
    expect(check({ "If-Match": tag, "If-None-Match": tag })).toBe(304);
    expect(check({ "If-Match": "*" })).toBeNull();
    expect(check({ "If-Match": `W/${tag}` })).toBe(412);
    expect(check({ "If-None-Match": "*" })).toBe(304);
    expect(check({})).toBeNull();
  });
});

describe("parseRange (RFC 9110, sections 14.1 and 14.2)", () => {
  it("resolves one byte range against the size (14.1.2)", () => {
    expect(parseRange("bytes=0-16383", 100_000)).toEqual({ offset: 0, length: 16_384 });
    expect(parseRange("bytes=100-", 1000)).toEqual({ offset: 100, length: 900 });
    expect(parseRange("bytes=-10", 1000)).toEqual({ offset: 990, length: 10 });
    expect(parseRange("bytes=990-5000", 1000)).toEqual({ offset: 990, length: 10 });
    expect(parseRange("bytes= 5-9", 1000)).toEqual({ offset: 5, length: 5 });
  });

  it("matches the unit without regard to case (14.1)", () => {
    expect(parseRange("BYTES=0-1", 1000)).toEqual({ offset: 0, length: 2 });
  });

  it("finds unsatisfiable ranges, also with numerals past 2^53 (14.1.2)", () => {
    expect(parseRange("bytes=-0", 1000)).toBe("unsatisfiable");
    expect(parseRange("bytes=1000-", 1000)).toBe("unsatisfiable");
    expect(parseRange("bytes=18446744073709551616-18446744073709551616", 1000)).toBe(
      "unsatisfiable",
    );
    expect(parseRange(`bytes=${"9".repeat(400)}-`, 1000)).toBe("unsatisfiable");
  });

  it("returns null for the whole object or a header it ignores (14.2)", () => {
    for (const header of [
      null,
      "",
      "bytes=",
      "bytes=-",
      "bytes=5-2",
      "bytes=0-1,4-5",
      "items=0-1",
      "bytes=0-",
      "bytes=-1000",
      "bytes=-1500",
      "bytes=0-18446744073709551616",
    ]) {
      expect(parseRange(header, 1000), String(header)).toBeNull();
    }
  });
});
