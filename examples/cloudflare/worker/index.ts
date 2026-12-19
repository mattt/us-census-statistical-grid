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
  /**
   * Answers one request with at most two R2 operations. A GET is one get(),
   * with or without a range, and a HEAD is one head(). A ranged get() that R2
   * rejects adds a head(), and an If-Range that names another version adds a
   * get() for the whole object. A fault before the response starts gets 503;
   * a body that fails while it streams ends the response early.
   */
  async fetch(request, env): Promise<Response> {
    // Every body that R2 sends, so that the ones the response does not carry
    // are cancelled, also after a fault.
    const bodies: ReadableStream[] = [];
    const response = await respond(request, env.GRID, bodies).catch((error: unknown) => {
      console.error({ message: "R2 read failed", url: request.url, error: String(error) });
      return status(503);
    });
    // A failed cancel is logged, and the response still goes out.
    const unsent = bodies.filter((body) => body !== response.body);
    await Promise.all(unsent.map((body) => body.cancel())).catch((error: unknown) => {
      console.error({ message: "R2 body cancel failed", url: request.url, error: String(error) });
    });
    return response;
  },
} satisfies ExportedHandler<Env>;

async function respond(
  request: Request,
  bucket: R2Bucket,
  bodies: ReadableStream[],
): Promise<Response> {
  const key = objectKey(new URL(request.url).pathname);
  if (key === null) return status(404);
  if (request.method !== "GET" && request.method !== "HEAD") {
    return status(405, { Allow: "GET, HEAD" });
  }
  const conditions = request.headers;
  const read = async (options: R2GetOptions): Promise<R2ObjectBody | R2Object | null> => {
    const object = await bucket.get(key, options);
    if (object !== null && "body" in object) bodies.push(object.body);
    return object;
  };

  // If-Range applies only to a range, and only a strong tag can match it
  // (RFC 9110, section 13.1.5). R2 checks the tag with onlyIf before it reads
  // the range, and sends no body if the tag is outdated.
  const ifRange = conditions.get("If-Range");
  const tag = ifRange?.trim().match(/^"([^"]*)"$/)?.[1];
  const range = ifRange === null || tag !== undefined ? parseRange(conditions.get("Range")) : null;
  const options: R2GetOptions = {};
  if (range !== null) options.range = range;
  if (range !== null && tag !== undefined) options.onlyIf = { etagMatches: tag };

  // A HEAD, or a GET whose range R2 rejected, reads the metadata with head().
  let rejected: unknown = null;
  let object: R2ObjectBody | R2Object | null | undefined;
  if (request.method === "GET") {
    object = await read(options).catch((error: unknown) => {
      if (range === null) throw error;
      rejected = error;
      return undefined;
    });
  }
  if (object === undefined) object = await bucket.head(key);
  if (object === null) return status(404);

  // The preconditions come before the range (RFC 9110, section 13.2.2).
  // The Worker evaluates them with the ETag that R2 returned, because R2's
  // documentation does not say how get() compares weak tags or "*".
  const precondition = evaluatePreconditions(conditions, object.httpEtag);
  if (precondition === 412) return status(412);
  const headers = headersFor(object);
  if (precondition === 304) return new Response(null, { status: 304, headers });
  if (request.method === "HEAD") return new Response(null, { headers });

  if (range !== null && rejected !== null) {
    // R2 documents error 10039 for a range that starts past the end, but the
    // local simulation throws error 0 for a closed one, so the size decides.
    const start = "suffix" in range ? (range.suffix === 0 ? object.size : 0) : range.offset;
    if (start < object.size || !ifRangeMatches(ifRange, object.httpEtag)) throw rejected;
    return status(416, { "Content-Range": `bytes */${object.size}` });
  }

  const outdated = range !== null && !ifRangeMatches(ifRange, object.httpEtag);
  if (outdated || !("body" in object)) {
    // If-Range named another version: read the whole object, if it is still
    // the version that the preconditions saw.
    object = await read({ onlyIf: { etagMatches: object.etag } });
    if (object === null || !("body" in object)) throw new Error("The object changed between reads");
  }
  // For get(), R2 gives the offset and length of the body, also for a suffix.
  const served = (object.range ?? {}) as { offset?: number; length?: number };
  const { offset = 0, length = object.size } = served;
  if (length === object.size) return new Response(object.body, { headers });
  // R2 can return an empty part of a multipart object for a range that starts at its end.
  if (length === 0) return status(416, { "Content-Range": `bytes */${object.size}` });
  headers.set("Content-Range", `bytes ${offset}-${offset + length - 1}/${object.size}`);
  headers.set("Content-Length", String(length));
  return new Response(object.body, { status: 206, headers });
}

/** The headers of a response with the whole object, also for 304 (RFC 9110, section 15.4.5). */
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

/** Returns the R2 key for a path under /data/, or null for any other path. */
export function objectKey(pathname: string): string | null {
  const key = pathname.slice(1);
  if (!key.startsWith(PREFIX)) return null;
  // Plain path segments only: no empty segment, no "..",
  // and no percent-encoded character.
  // R2 takes keys of up to 1,024 bytes.
  if (key.length > 1024 || !/^[\w.-]+(\/[\w.-]+)+$/.test(key) || key.split("/").includes("..")) {
    return null;
  }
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
  if (last !== "" && BigInt(last) < BigInt(first)) return null;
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

/** Compares a list of entity tags, or "*", with R2's ETag, which is strong. */
function matches(list: string, etag: string, comparison: "strong" | "weak"): boolean {
  if (list.trim() === "*") return true;
  const tags = list.split(",").map((tag) => tag.trim());
  if (comparison === "weak") return tags.some((tag) => opaque(tag) === etag);
  return tags.includes(etag);
}

/** The tag without its weakness indicator, for the weak comparison. */
function opaque(tag: string): string {
  return tag.replace(/^W\//, "");
}

/** A response without the object, which no cache keeps. */
function status(code: number, extra: Record<string, string> = {}): Response {
  return new Response(null, { status: code, headers: { "Cache-Control": "no-store", ...extra } });
}
