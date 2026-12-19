// Serves files from the R2 bucket bound as GRID, for HTTP range clients
// such as the PMTiles library. wrangler.jsonc runs this Worker only for
// /data/*; Workers static assets serve the site itself.
//
// The object key is the URL path without its leading slash, so
// /data/2026-11/grid_2026-11.pmtiles reads the key data/2026-11/grid_2026-11.pmtiles.
// Keys outside data/ are never read, and the bucket is never listed.

const PREFIX = "data/";

// Browsers may reuse a response for a day. Upload a new archive under a new
// key, such as data/2027-05/..., rather than over the old one.
const CACHE_CONTROL = "public, max-age=86400";

/** A range as R2 takes it. R2 shortens a range that ends past the object. */
type RequestedRange = { offset: number; length?: number } | { suffix: number };

export default {
  fetch: (request, env) => serve(request, env.GRID),
} satisfies ExportedHandler<Env>;

/**
 * Answers one request. A GET is one get(), with or without a range, and a HEAD
 * is one head(). Two operations is the limit, for two rare requests: a range
 * that the object cannot satisfy adds a head() for the 416, and an If-Range
 * that names another version adds a get() for the whole object.
 */
export async function serve(request: Request, bucket: R2Bucket): Promise<Response> {
  const key = objectKey(new URL(request.url).pathname);
  if (key === null) return status(404);
  if (request.method !== "GET" && request.method !== "HEAD") {
    return status(405, { Allow: "GET, HEAD" });
  }
  const conditions = request.headers;

  try {
    if (request.method === "HEAD") {
      const meta = await bucket.head(key);
      if (meta === null) return status(404);
      return (
        failedPrecondition(meta, conditions) ?? new Response(null, { headers: headersFor(meta) })
      );
    }

    // If-Range applies only to a range, and only a strong tag can match it
    // (RFC 9110, section 13.1.5). R2 checks the tag with onlyIf before it reads
    // the range, and returns the metadata without a body if the tag is outdated.
    const ifRange = conditions.get("If-Range");
    const tag = ifRange?.trim().match(/^"([^"]*)"$/)?.[1];
    const range =
      ifRange === null || tag !== undefined ? parseRange(conditions.get("Range")) : null;
    const options: R2GetOptions = {};
    if (range !== null) options.range = range;
    if (range !== null && tag !== undefined) options.onlyIf = { etagMatches: tag };
    let object: R2Object | null;
    try {
      object = await bucket.get(key, options);
    } catch (error) {
      if (range === null) throw error;
      return await unsatisfiable(bucket, key, range, conditions, error);
    }
    if (object === null) return status(404);

    // The preconditions come before the range (RFC 9110, section 13.2.2).
    // The Worker evaluates them with the ETag that get() returned, because R2's
    // documentation does not say how get() compares weak tags or "*".
    // A 304 or 412 cancels the body that R2 has started to send.
    const body = "body" in object ? (object as R2ObjectBody).body : null;
    const precondition = failedPrecondition(object, conditions);
    const outdated = range !== null && !ifRangeMatches(ifRange, object.httpEtag);
    if (precondition !== null || outdated) await body?.cancel();
    if (precondition !== null) return precondition;

    if (outdated || body === null) {
      // If-Range named another version, so R2 sent no body: read the whole
      // object, if it is still the version that the preconditions saw.
      const whole = await bucket.get(key, { onlyIf: { etagMatches: object.etag } });
      if (whole === null || !("body" in whole)) return status(503);
      return new Response(whole.body, { headers: headersFor(whole) });
    }

    const headers = headersFor(object);
    const served = servedRange(object);
    if (served === null) return new Response(body, { headers });
    const last = served.offset + served.length - 1;
    headers.set("Content-Range", `bytes ${served.offset}-${last}/${object.size}`);
    headers.set("Content-Length", String(served.length));
    return new Response(body, { status: 206, headers });
  } catch (error) {
    console.error({ message: "R2 read failed", key, error: String(error) });
    return status(503);
  }
}

/**
 * Answers a ranged get() that failed. R2 documents error 10039 for a range that
 * starts past the end, but the local simulation throws error 0 for a closed one,
 * so the Worker checks the size from one head() instead of the error code.
 * Past the end, the answer is 416, after the preconditions. Otherwise, as for a
 * storage fault or an object that changed after get(), the error goes on to 503.
 */
async function unsatisfiable(
  bucket: R2Bucket,
  key: string,
  range: RequestedRange,
  conditions: Headers,
  error: unknown,
): Promise<Response> {
  const meta = await bucket.head(key);
  if (meta === null) return status(404);
  const precondition = failedPrecondition(meta, conditions);
  if (precondition !== null) return precondition;
  const pastEnd = "suffix" in range ? range.suffix === 0 : range.offset >= meta.size;
  if (!pastEnd || !ifRangeMatches(conditions.get("If-Range"), meta.httpEtag)) throw error;
  return status(416, { "Content-Range": `bytes */${meta.size}` });
}

/** The headers of a response with the whole object. */
function headersFor(object: R2Object): Headers {
  return new Headers({
    "Accept-Ranges": "bytes",
    "Cache-Control": CACHE_CONTROL,
    "Content-Length": String(object.size),
    "Content-Type": object.httpMetadata?.contentType ?? "application/octet-stream",
    ETag: object.httpEtag,
    "X-Content-Type-Options": "nosniff",
  });
}

/** A 304 or 412 with the object's headers, or null if the request proceeds. */
function failedPrecondition(object: R2Object, conditions: Headers): Response | null {
  const code = evaluatePreconditions(conditions, object.httpEtag);
  if (code === null) return null;
  const headers = headersFor(object);
  headers.delete("Content-Length");
  return new Response(null, { status: code, headers });
}

/**
 * The part of the object that get() returned, or null for the whole object.
 * For get(), R2 gives the offset and length of the body, also for a suffix.
 */
function servedRange(object: R2Object): { offset: number; length: number } | null {
  const range = object.range as { offset?: number; length?: number } | undefined;
  const { offset, length } = range ?? {};
  if (offset === undefined || length === undefined) return null;
  return offset === 0 && length === object.size ? null : { offset, length };
}

/** Returns the R2 key for a path under /data/, or null for any other path. */
export function objectKey(pathname: string): string | null {
  const key = pathname.slice(1);
  if (!key.startsWith(PREFIX)) return null;
  // Plain path segments only: no empty segment, no "..",
  // and no percent-encoded character.
  if (!/^[\w.-]+(\/[\w.-]+)+$/.test(key) || key.split("/").includes("..")) return null;
  return key;
}

/**
 * Reads a Range header with one byte range (RFC 9110, section 14.1.2) as a
 * range for R2, or returns null to send the whole object: for no header,
 * another unit, several ranges, or a malformed range (section 14.2).
 * R2 resolves the range against the object's size: it shortens a range that
 * ends past the object, and get() fails for a range that starts past the end
 * or an empty suffix.
 */
export function parseRange(header: string | null): RequestedRange | null {
  // Range units are case-insensitive (RFC 9110, section 14.1).
  const match = header?.match(/^bytes=\s*(\d*)-(\d*)\s*$/i);
  if (!match) return null;
  const [, first = "", last = ""] = match;
  // A numeral too long for an exact Number becomes a larger float or Infinity,
  // never a smaller one. R2 takes integers below 2^53, and no object is that
  // large, so a larger start stays past the end and a larger end covers the rest.
  const start = Number(first);
  const end = Number(last);
  if (first === "") return last === "" ? null : { suffix: Math.min(end, Number.MAX_SAFE_INTEGER) };
  if (last !== "" && end < start) return null;
  if (last === "" || end >= Number.MAX_SAFE_INTEGER) {
    return { offset: Math.min(start, Number.MAX_SAFE_INTEGER) };
  }
  return { offset: start, length: end - start + 1 };
}

/**
 * Evaluates If-Match and If-None-Match in the order of RFC 9110, section 13.2.2,
 * and returns 412 or 304 if a precondition fails, or null if the request proceeds.
 * Responses carry no Last-Modified, so the date preconditions do not apply.
 */
export function evaluatePreconditions(headers: Headers, etag: string): 304 | 412 | null {
  const ifMatch = headers.get("If-Match");
  if (ifMatch !== null && !matches(ifMatch, etag, "strong")) return 412;
  const ifNoneMatch = headers.get("If-None-Match");
  if (ifNoneMatch !== null && matches(ifNoneMatch, etag, "weak")) return 304;
  return null;
}

/**
 * Evaluates If-Range (RFC 9110, section 13.1.5). The range applies with no If-Range,
 * or when If-Range is a strong entity tag equal to the ETag. A weak tag or a date
 * never matches, because the responses carry no Last-Modified.
 */
export function ifRangeMatches(header: string | null, etag: string): boolean {
  return header === null || header.trim() === etag;
}

/** Compares a list of entity tags, or "*", with an ETag. */
function matches(list: string, etag: string, comparison: "strong" | "weak"): boolean {
  if (list.trim() === "*") return true;
  const tags = list.split(",").map((tag) => tag.trim());
  if (comparison === "weak") return tags.some((tag) => opaque(tag) === opaque(etag));
  return tags.some((tag) => !tag.startsWith("W/") && tag === etag);
}

/** The tag without its weakness indicator, for the weak comparison. */
function opaque(tag: string): string {
  return tag.replace(/^W\//, "");
}

/** A response without the object, which no cache keeps. */
function status(code: number, extra: Record<string, string> = {}): Response {
  return new Response(null, { status: code, headers: { "Cache-Control": "no-store", ...extra } });
}
