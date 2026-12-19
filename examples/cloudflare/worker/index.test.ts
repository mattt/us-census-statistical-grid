// Runs in the Workers runtime with a local R2 bucket (vitest.config.ts).
// Each test calls the Worker's fetch handler with a GRID binding that records
// every call and every body that R2 sends. afterEach checks the Worker's limit,
// at most two R2 operations, head() and get(), for any request, and each
// request checks that the bodies the response does not carry were cancelled.
// R2's own range and onlyIf behavior here is the local simulation's.
import { env, exports } from "cloudflare:workers";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker, { evaluatePreconditions, ifRangeMatches, objectKey, parseRange } from "./index.ts";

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
  vi.restoreAllMocks();
  for (const calls of requests) {
    expect(calls.length).toBeLessThanOrEqual(2);
    for (const call of calls) expect(["head", "get"]).toContain(call);
  }
});

type Fault = (bucket: R2Bucket, ...args: unknown[]) => unknown;

/**
 * The test bucket, with each call recorded and some methods replaced. Each
 * body that get() returns goes into bodies, and its cancel() into cancelled.
 */
function recorded(
  calls: string[],
  faults: Record<string, Fault>,
  bodies: ReadableStream[],
  cancelled: Set<ReadableStream>,
): R2Bucket {
  return new Proxy(env.GRID, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (typeof value !== "function") return value;
      return async (...args: unknown[]) => {
        calls.push(String(name));
        const fault = faults[String(name)];
        const result = await (fault ? fault(target, ...args) : value.apply(target, args));
        if (result && typeof result === "object" && "body" in result) {
          const body = result.body as ReadableStream;
          const cancel = body.cancel.bind(body);
          body.cancel = (reason) => (cancelled.add(body), cancel(reason));
          bodies.push(body);
        }
        return result;
      };
    },
  });
}

async function get(headers: HeadersInit = {}, method = "GET", url = URL, faults = {}) {
  const calls: string[] = [];
  const bodies: ReadableStream[] = [];
  const cancelled = new Set<ReadableStream>();
  requests.push(calls);
  const grid = recorded(calls, faults, bodies, cancelled);
  const response = await worker.fetch(new Request(url, { method, headers }), {
    ...env,
    GRID: grid,
  });
  for (const body of bodies) {
    expect(cancelled.has(body), "a body that the response does not carry is cancelled").toBe(
      body !== response.body,
    );
  }
  return response;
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

  it("matches * in If-None-Match and If-Match, and no weak tag in If-Match (13.1.1, 13.1.2)", async () => {
    expect((await get({ "If-None-Match": "*", Range: "bytes=0-9" })).status).toBe(304);
    expect((await get({ "If-Match": "*", Range: "bytes=0-9" })).status).toBe(206);
    expect((await get({ "If-Match": `W/${etag}`, Range: "bytes=0-9" })).status).toBe(412);
  });

  it("returns the object for another ETag", async () => {
    const response = await get({ "If-None-Match": '"other"', Range: "bytes=0-9" });
    expect(response.status).toBe(206);
  });

  it("answers a different If-Match with 412", async () => {
    const response = await get({ "If-Match": '"other"', Range: "bytes=0-9" });
    expect(response.status).toBe(412);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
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
  const missing = "https://example.com/data/2026-11/missing.pmtiles";
  it.each([
    ["206", { Range: "bytes=0-9" }, "GET", URL, 206, ["get"]],
    ["200 without a range", {}, "GET", URL, 200, ["get"]],
    [
      "206 with a matching If-Range",
      { Range: "bytes=0-9", "If-Range": "<etag>" },
      "GET",
      URL,
      206,
      ["get"],
    ],
    [
      "200 with a weak If-Range",
      { Range: "bytes=0-9", "If-Range": "W/<etag>" },
      "GET",
      URL,
      200,
      ["get"],
    ],
    ["304", { "If-None-Match": "<etag>", Range: "bytes=0-9" }, "GET", URL, 304, ["get"]],
    ["412", { "If-Match": '"other"', Range: "bytes=0-9" }, "GET", URL, 412, ["get"]],
    ["a missing key", { Range: "bytes=0-9" }, "GET", missing, 404, ["get"]],
    ["HEAD", { Range: "bytes=0-9" }, "HEAD", URL, 200, ["head"]],
    ["304 on HEAD", { "If-None-Match": "<etag>" }, "HEAD", URL, 304, ["head"]],
    ["416", { Range: `bytes=${SIZE}-` }, "GET", URL, 416, ["get", "head"]],
    ["416 for an empty suffix", { Range: "bytes=-0" }, "GET", URL, 416, ["get", "head"]],
    [
      "304 for a range past the end",
      { Range: `bytes=${SIZE}-`, "If-None-Match": "<etag>" },
      "GET",
      URL,
      304,
      ["get", "head"],
    ],
    [
      "304 for an outdated If-Range",
      { Range: "bytes=0-9", "If-Range": '"old"', "If-None-Match": "<etag>" },
      "GET",
      URL,
      304,
      ["get"],
    ],
    [
      "200 for an outdated If-Range",
      { Range: "bytes=0-9", "If-Range": '"old"' },
      "GET",
      URL,
      200,
      ["get", "get"],
    ],
    ["a path outside data/", {}, "GET", "https://example.com/secret.txt", 404, []],
    ["another method", {}, "POST", URL, 405, []],
  ])("answers %s with the calls listed", async (_, headers, method, url, code, expected) => {
    // etag is set in beforeEach, after it.each builds its table.
    const fixed = Object.fromEntries(
      Object.entries(headers).map(([name, value]) => [name, value.replace("<etag>", etag)]),
    );
    const response = await get(fixed, method, url);
    expect(response.status).toBe(code);
    expect(requests.at(-1)).toEqual(expected);
    await response.body?.cancel();
  });

  it("answers a storage fault with an uncached 503, and logs it", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const fail = () => Promise.reject(new Error("R2 is unavailable"));
    for (const [headers, method, faults] of [
      [{ Range: "bytes=0-9" }, "GET", { get: fail }],
      [{}, "HEAD", { head: fail }],
      [{ Range: `bytes=${SIZE}-` }, "GET", { head: fail }],
    ] as const) {
      const response = await get(headers, method, URL, faults);
      expect(response.status).toBe(503);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
    expect(log).toHaveBeenCalledTimes(3);
  });

  it("cancels the body when the response fails after get()", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    await env.GRID.put("data/bad.json", "{}", { httpMetadata: { contentType: "a\nb" } });
    const response = await get({}, "GET", "https://example.com/data/bad.json");
    expect(response.status).toBe(503);
    expect(log).toHaveBeenCalledOnce();
  });

  it("answers with 503 when the object changes before the second get()", async () => {
    let first = true;
    const replaceLater: Fault = async (bucket, key, options) => {
      if (!first) await bucket.put(KEY, new Uint8Array(SIZE).fill(7));
      first = false;
      return bucket.get(key as string, options as R2GetOptions);
    };
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const response = await get({ Range: "bytes=0-9", "If-Range": '"old"' }, "GET", URL, {
      get: replaceLater,
    });
    expect(response.status).toBe(503);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(log).toHaveBeenCalledOnce();
  });

  it("checks If-Range itself, even if R2 returns a body for another tag", async () => {
    const ignoreOnlyIf: Fault = (bucket, key, options) => {
      const { onlyIf: _, ...rest } = options as R2GetOptions;
      return bucket.get(key as string, rest);
    };
    const response = await get({ Range: "bytes=0-9", "If-Range": '"old"' }, "GET", URL, {
      get: ignoreOnlyIf,
    });
    expect(response.status).toBe(200);
    expect(await bytes(response)).toEqual(BYTES);
    expect(requests.at(-1)).toEqual(["get", "get"]);
  });

  it("answers with 503 when the object grows before the head() for a 416", async () => {
    const grow: Fault = async (bucket, key) => {
      await bucket.put(KEY, new Uint8Array(SIZE * 2));
      return bucket.head(key as string);
    };
    vi.spyOn(console, "error").mockImplementation(() => {});
    const response = await get({ Range: `bytes=${SIZE}-` }, "GET", URL, { head: grow });
    expect(response.status).toBe(503);
  });

  it("logs a failed cancel and still sends the response", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const failingCancel: Fault = async (bucket, key, options) => {
      const object = await bucket.get(key as string, options as R2GetOptions);
      if (object !== null && "body" in object) {
        object.body.cancel = () => Promise.reject(new Error("cancel failed"));
      }
      return object;
    };
    const response = await get({ "If-None-Match": "*" }, "GET", URL, { get: failingCancel });
    expect(response.status).toBe(304);
    expect(log).toHaveBeenCalledOnce();
  });

  it("answers an empty part of a multipart object with 416 (14.1.2)", async () => {
    const upload = await env.GRID.createMultipartUpload("data/multipart");
    await upload.complete([await upload.uploadPart(1, BYTES)]);
    const response = await get(
      { Range: `bytes=${SIZE}-${SIZE + 1}` },
      "GET",
      "https://example.com/data/multipart",
    );
    expect(response.status).toBe(416);
    expect(response.headers.get("Content-Range")).toBe(`bytes */${SIZE}`);
  });

  it("answers any range of an empty object with 416 (14.1.2)", async () => {
    await env.GRID.put("data/empty", new Uint8Array(0));
    for (const range of ["bytes=-1", "bytes=0-"]) {
      const response = await get({ Range: range }, "GET", "https://example.com/data/empty");
      expect(response.status, range).toBe(416);
      expect(response.headers.get("Content-Range")).toBe("bytes */0");
    }
  });
});

describe("keys and methods", () => {
  it("answers a key longer than R2 takes with 404, without a read", async () => {
    const response = await get({}, "GET", `https://example.com/data/${"k".repeat(1020)}`);
    expect(response.status).toBe(404);
    expect(requests.at(-1)).toEqual([]);
  });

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
  it("reads one byte range for R2 (14.1.2)", () => {
    expect(parseRange("bytes=0-16383")).toEqual({ offset: 0, length: 16_384 });
    expect(parseRange("bytes=100-")).toEqual({ offset: 100 });
    expect(parseRange("bytes=-10")).toEqual({ suffix: 10 });
    expect(parseRange("bytes=990-5000")).toEqual({ offset: 990, length: 4011 });
    expect(parseRange("bytes= 5-9")).toEqual({ offset: 5, length: 5 });
    expect(parseRange("bytes=-0")).toEqual({ suffix: 0 });
  });

  it("matches the unit without regard to case (14.1)", () => {
    expect(parseRange("BYTES=0-1")).toEqual({ offset: 0, length: 2 });
  });

  it("caps numerals at 2^53 - 1, so no start or end comes out smaller (14.1.2)", () => {
    const max = Number.MAX_SAFE_INTEGER;
    expect(parseRange("bytes=18446744073709551616-18446744073709551616")).toEqual({ offset: max });
    expect(parseRange(`bytes=${"9".repeat(400)}-`)).toEqual({ offset: max });
    expect(parseRange("bytes=0-18446744073709551616")).toEqual({ offset: 0 });
    expect(parseRange("bytes=-18446744073709551616")).toEqual({ suffix: max });
  });

  it("returns null for the whole object or a header it ignores (14.2)", () => {
    for (const header of [
      null,
      "",
      "bytes=",
      "bytes=-",
      "bytes=5-2",
      "bytes=9007199254740993-9007199254740992",
      "bytes=0-1,4-5",
      "items=0-1",
    ]) {
      expect(parseRange(header), String(header)).toBeNull();
    }
  });
});
