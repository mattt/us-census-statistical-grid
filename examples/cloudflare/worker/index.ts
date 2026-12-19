// Serves files from the R2 bucket bound as GRID, for HTTP range clients
// such as the PMTiles library. wrangler.jsonc runs this Worker only for
// /data/*; Workers static assets serve the site itself.
//
// The object key is the URL path without its leading slash, so
// /data/2026-11/grid_2026-11.pmtiles reads the key data/2026-11/grid_2026-11.pmtiles.
// Keys outside data/ are never read, and the bucket is never listed.

const PREFIX = "data/";

// Browsers may reuse a response for a day. A new upload under the same key
// changes the ETag, and the PMTiles library then reloads the archive.
const CACHE_CONTROL = "public, max-age=86400";

export default {
  async fetch(request, env): Promise<Response> {
    const key = objectKey(new URL(request.url).pathname);
    if (key === null) return status(404);
    if (request.method !== "GET" && request.method !== "HEAD") {
      return status(405, { Allow: "GET, HEAD" });
    }

    // HEAD reads only the metadata, and RFC 9110 defines Range for GET alone.
    // A Range with If-Range is also ignored, which RFC 9110 permits.
    const range =
      request.method === "GET" && !request.headers.has("If-Range")
        ? parseRange(request.headers.get("Range"))
        : null;

    let object: R2Object | R2ObjectBody | null;
    let unsatisfiable = range === "unsatisfiable";
    if (request.method === "HEAD" || unsatisfiable) {
      object = await env.GRID.head(key);
    } else {
      try {
        object = await env.GRID.get(key, range ? { range } : {});
      } catch (error) {
        // R2 throws for a range that starts at or past the end of the object.
        // Its message differs between Cloudflare and the local simulator,
        // so the Worker compares the range with the object's size instead.
        object = await env.GRID.head(key);
        if (object === null || !startsPastEnd(range, object.size)) throw error;
        unsatisfiable = true;
      }
    }
    if (object === null) return status(404);

    const headers = new Headers({
      "Accept-Ranges": "bytes",
      "Cache-Control": CACHE_CONTROL,
      "Content-Type": object.httpMetadata?.contentType ?? "application/octet-stream",
      ETag: object.httpEtag,
      "X-Content-Type-Options": "nosniff",
    });
    const body = "body" in object ? object.body : null;

    // Preconditions come before the range, in the order of RFC 9110, section 13.2.2.
    const precondition = evaluatePreconditions(request.headers, object.httpEtag);
    if (precondition !== null) {
      await body?.cancel();
      return new Response(null, { status: precondition, headers });
    }
    if (unsatisfiable) {
      return status(416, { "Content-Range": `bytes */${object.size}` });
    }

    // R2 gives the offset and length of the bytes in the body, even for a suffix range.
    const read = object.range;
    if (range && read && "offset" in read && read.offset !== undefined) {
      const length = read.length ?? object.size - read.offset;
      if (length < object.size) {
        const last = read.offset + length - 1;
        headers.set("Content-Range", `bytes ${read.offset}-${last}/${object.size}`);
        headers.set("Content-Length", String(length));
        return new Response(body, { status: 206, headers });
      }
    }
    headers.set("Content-Length", String(object.size));
    return new Response(body, { status: 200, headers });
  },
} satisfies ExportedHandler<Env>;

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
 * Parses a Range header with one byte range, as RFC 9110, section 14.1.2, defines it.
 * Returns null for no header, another unit, several ranges, or a malformed range,
 * which the Worker ignores, and "unsatisfiable" for the empty suffix "bytes=-0".
 */
export function parseRange(header: string | null): R2Range | "unsatisfiable" | null {
  const match = header?.trim().match(/^bytes=(\d*)-(\d*)$/);
  if (!match) return null;
  const [, first = "", last = ""] = match;
  if (first === "") {
    if (last === "") return null;
    const suffix = Number(last);
    return suffix === 0 ? "unsatisfiable" : { suffix };
  }
  const offset = Number(first);
  if (last === "") return { offset };
  const end = Number(last);
  return end < offset ? null : { offset, length: end - offset + 1 };
}

function startsPastEnd(range: R2Range | null, size: number): boolean {
  return range !== null && "offset" in range && (range.offset ?? 0) >= size;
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

function status(code: number, extra: Record<string, string> = {}): Response {
  return new Response(null, { status: code, headers: { "Cache-Control": "no-store", ...extra } });
}
