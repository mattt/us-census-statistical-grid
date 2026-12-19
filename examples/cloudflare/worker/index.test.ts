// Runs in the Workers runtime with a local R2 bucket (vitest.config.ts).
// Each test sends a request through the Worker's fetch handler.
import { env, exports } from "cloudflare:workers";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { evaluatePreconditions, ifRangeMatches, objectKey, parseRange } from "./index.ts";

const KEY = "data/2026-11/test.pmtiles";
const URL = `https://example.com/${KEY}`;
const SIZE = 1000;
const BYTES = Uint8Array.from({ length: SIZE }, (_, i) => i % 251);

let etag: string;

beforeEach(async () => {
  const object = await env.GRID.put(KEY, BYTES);
  etag = object!.httpEtag;
  await env.GRID.put("secret.txt", "not for the public");
  await env.GRID.put("data/typed.json", "{}", {
    httpMetadata: { contentType: "application/json" },
  });
});

function get(headers: HeadersInit = {}, method = "GET", url = URL) {
  return exports.default.fetch(new Request(url, { method, headers }));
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
});

describe("Range", () => {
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

  it("shortens a range that ends past the object", async () => {
    const response = await get({ Range: "bytes=990-5000" });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 990-999/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(990));
  });

  it("answers a range that starts past the object with 416", async () => {
    const response = await get({ Range: `bytes=${SIZE}-${SIZE + 10}` });
    expect(response.status).toBe(416);
    expect(response.headers.get("Content-Range")).toBe(`bytes */${SIZE}`);
  });

  it("answers an empty suffix range with 416", async () => {
    const response = await get({ Range: "bytes=-0" });
    expect(response.status).toBe(416);
    expect(response.headers.get("Content-Range")).toBe(`bytes */${SIZE}`);
  });

  it("returns the whole object for several ranges", async () => {
    const response = await get({ Range: "bytes=0-9,20-29" });
    expect(response.status).toBe(200);
    expect(await bytes(response)).toEqual(BYTES);
  });

  it("returns the range when If-Range names the current ETag", async () => {
    const response = await get({ Range: "bytes=0-9", "If-Range": etag });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe(`bytes 0-9/${SIZE}`);
    expect(await bytes(response)).toEqual(BYTES.slice(0, 10));
  });

  it.each([
    ["another ETag", '"other"'],
    ["a weak ETag", "W/<etag>"],
    ["a date", "Tue, 01 Dec 2026 00:00:00 GMT"],
  ])("returns the whole object when If-Range is %s", async (_, tag) => {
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

describe("conditional requests", () => {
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

  it("evaluates a precondition before an unsatisfiable range", async () => {
    const response = await get({ "If-None-Match": etag, Range: `bytes=${SIZE}-` });
    expect(response.status).toBe(304);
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

  it("never lists the bucket", async () => {
    const list = vi.spyOn(env.GRID, "list");
    await get();
    await get({}, "GET", "https://example.com/data/2026-11/missing.pmtiles");
    await get({ Range: `bytes=${SIZE}-` });
    expect(list).not.toHaveBeenCalled();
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

describe("ifRangeMatches", () => {
  it("matches no header and the same strong tag only", () => {
    expect(ifRangeMatches(null, '"a"')).toBe(true);
    expect(ifRangeMatches('"a"', '"a"')).toBe(true);
    expect(ifRangeMatches('"b"', '"a"')).toBe(false);
    expect(ifRangeMatches('W/"a"', '"a"')).toBe(false);
    expect(ifRangeMatches("Tue, 01 Dec 2026 00:00:00 GMT", '"a"')).toBe(false);
  });
});

describe("evaluatePreconditions", () => {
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

describe("parseRange", () => {
  it("parses one byte range", () => {
    expect(parseRange("bytes=0-16383")).toEqual({ offset: 0, length: 16_384 });
    expect(parseRange("bytes=100-")).toEqual({ offset: 100 });
    expect(parseRange("bytes=-10")).toEqual({ suffix: 10 });
    expect(parseRange("bytes=-0")).toBe("unsatisfiable");
  });

  it("ignores what it does not serve", () => {
    for (const header of [
      null,
      "",
      "bytes=",
      "bytes=-",
      "bytes=5-2",
      "bytes=0-1,4-5",
      "items=0-1",
    ]) {
      expect(parseRange(header), String(header)).toBeNull();
    }
  });
});
