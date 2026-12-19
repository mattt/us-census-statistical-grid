# Census grid map on Cloudflare

This example is a one-page site that maps the grid's housing-unit addresses
from the PMTiles archive, `grid_2026-11.pmtiles`.
The page reads only the parts of the 118 MB archive that the view needs,
with HTTP range requests,
and a meter beside the map counts those requests and their bytes.
By default the page reads the archive from Hugging Face;
deployed to Cloudflare, it reads the archive from an R2 bucket through a small Worker.

The site is [Astro](https://astro.build/) with
[MapLibre GL JS](https://maplibre.org/) and the
[`pmtiles`](https://github.com/protomaps/PMTiles/tree/main/js) library.
The base map, place names, and font are files in the site itself,
so the page calls no map service.

## Run locally

From the repository root:

```sh
mise install
mise run example:dev
```

Then open <http://localhost:4731/>.
`mise install` installs Node.js 24 with the repository's other tools,
and `example:dev` installs the packages with `npm ci` before it starts Astro.
Press Ctrl-C to stop the server.
This page reads the archive from Hugging Face, which answers range requests
and allows them from any origin.

The archive's location is one build setting, `PUBLIC_PMTILES_URL`.
It is a full URL, or a path on the site's own origin.
A URL on a host other than Hugging Face also needs that host in `connect-src`
in `public/_headers`, the site's Content Security Policy.

## Run with the Worker and a local R2 bucket

To try the Cloudflare setup without an account,
download the archive and check it against its SHA-256 checksum,
in a directory outside the repository:

```sh
ARCHIVE="$PWD/grid_2026-11.pmtiles"
curl -L -o "$ARCHIVE" https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11.pmtiles
shasum -a 256 "$ARCHIVE"   # 0b1befc0fbf561488d682e4cdc20aedb3677c82ffc3c8c6359919d302e7807a3
```

Then, in the same shell, from the repository:

```sh
mise run example:upload:local "$ARCHIVE"
mise run example:preview
```

and open <http://localhost:8731/>.
`example:upload:local` also takes a path relative to the current directory.
It puts the archive in a bucket that Wrangler simulates
under `examples/cloudflare/.wrangler/`.
`example:preview` builds the site with
`PUBLIC_PMTILES_URL=/data/2026-11/grid_2026-11.pmtiles`
and serves it with `wrangler dev`, which runs the Worker in the local Workers runtime.

## Deploy

These steps need a Cloudflare account with R2 turned on,
`mise exec -- npx wrangler login` once,
and the archive from the download and checksum step above, with `ARCHIVE` set to its path.
Run them in `examples/cloudflare`, after `mise run example:setup`.
`mise exec --` runs Wrangler with the Node.js version that mise installs;
Wrangler needs Node.js 22.19.0 or later.

1. Create the bucket:

   ```sh
   mise exec -- npx wrangler r2 bucket create census-grid --update-config=false
   ```

   Without `--update-config=false`, Wrangler asks whether to add the bucket to `wrangler.jsonc`.
   Answer no: the file already binds it as `GRID`, and the Worker reads that name.
   To use another bucket name, change `bucket_name` in `wrangler.jsonc` as well.

2. Upload the archive under the `data/` prefix:

   ```sh
   mise exec -- npx wrangler r2 object put census-grid/data/2026-11/grid_2026-11.pmtiles \
     --file "$ARCHIVE" --remote
   ```

   Wrangler uploads objects up to 315 MB, and the archive is 118 MB.
   Put a later release under its own key, such as `data/2027-05/grid_2027-05.pmtiles`,
   rather than over this one (see below).

3. Build the site to read the archive from its own origin:

   ```sh
   PUBLIC_PMTILES_URL=/data/2026-11/grid_2026-11.pmtiles mise run example:build
   ```

4. Deploy the Worker with the site:

   ```sh
   mise exec -- npx wrangler deploy
   ```

The site cannot hold the archive as a static asset,
because Workers static assets accept files up to 25 MiB,
and they answer a range request with the whole file
([limits](https://developers.cloudflare.com/workers/platform/limits/#static-assets),
[range requests](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/#range-requests)).

## What the Worker does

`wrangler.jsonc` runs the Worker for `/data/*` only;
Workers static assets serve the page, its scripts, the base map, and the font.
The Worker (`worker/index.ts`) maps the path to an object key in the bucket bound as `GRID`:
`/data/2026-11/grid_2026-11.pmtiles` reads the key `data/2026-11/grid_2026-11.pmtiles`.
It reads no key outside `data/`, and it never lists the bucket.

The Worker answers a request in these steps:

1. **Path and method.** A path outside `data/` gets 404,
   and a method other than `GET` and `HEAD` gets 405 with `Allow: GET, HEAD`.
   Neither reads from R2.
2. **Read.** A `HEAD` is one R2 `head()`.
   A `GET` is one R2 `get()`, with the byte range from the `Range` header if it has one.
   The unit `bytes` is matched without regard to case.
   No `Range`, several ranges, or a malformed range reads the whole object,
   and R2 shortens a range that ends past the object.
   Browsers send `If-Range` when they complete a cached partial response.
   For a strong tag in `If-Range`, R2 reads the range only if the object still has that ETag;
   a weak tag or a date never matches, so the Worker reads the whole object.
3. **Preconditions.** `If-Match` and `If-None-Match` give 412 or 304
   in the order of RFC 9110, section 13.2.2, with the ETag that R2 returned.
   The Worker evaluates them itself,
   because R2's documentation does not say how `get()` compares weak tags or `*`.
4. **Response.** A part of the object gets 206 with `Content-Range`,
   and the whole object gets 200.

Two code paths add a second R2 operation:

- **R2 rejects a ranged `get()`.**
  One `head()` gives the object's size and ETag for the preconditions.
  Then a range that starts past the end, or an empty suffix, gets 416
  with `Content-Range: bytes */<size>`, and any other failure gets 503.
- **R2 sends no body because `If-Range` names another version.**
  After the preconditions, a second `get()` reads the whole object for 200,
  on the condition that its ETag has not changed.

So a request makes at most two R2 operations, and both are Class B operations.
The tests call the Worker's `fetch` handler with a `GRID` binding that records every call.
They fail if a request makes a third call or a call other than `head()` and `get()`,
and they list the exact calls for each kind of request.
They also check that the Worker cancels every body from R2 that its response does not carry,
such as the body behind a 304.
The tests run against the local R2 simulation.

A fault before the response starts gets 503 and a log entry.
So does a change of the object between two `get()` calls,
because the second one reads only the version that the first one returned.
A change before the `head()` that follows a rejected range
gets the answer for the new object, such as 404 after a deletion.
A body that fails while it streams ends the response early,
after its status has been sent.

Responses with the object, and 304,
carry `Accept-Ranges: bytes`, the object's `ETag`,
and `Cache-Control: public, max-age=86400`,
so a browser reuses ranges for a day.
The 404, 405, 412, 416, and 503 responses carry `Cache-Control: no-store`.
Because browsers keep ranges for a day,
put a new release under a new key, as the release in the path does,
such as `data/2027-05/grid_2027-05.pmtiles`,
and build the site with the new path.
Replacing the object under the same key can leave a browser
with ranges of the old archive.

The Worker does not use the Cache API.
The Cache API has no effect on a `*.workers.dev` deployment
([R2 Cache API example](https://developers.cloudflare.com/r2/examples/cache-api/)),
which is where a first deployment of this example runs.
[Workers Cache](https://developers.cloudflare.com/workers/cache/)
bills every request to the Worker at the request rate,
including requests for static assets, which are otherwise free.
Each `GET` or `HEAD` under `data/` that reaches the Worker therefore reads from R2.

## Cost

These numbers come from Cloudflare's pages as read on 2026-12-19:
[R2 pricing](https://developers.cloudflare.com/r2/pricing/),
[Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/),
[Workers limits](https://developers.cloudflare.com/workers/platform/limits/),
[static assets billing](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/),
and [Observability pricing](https://developers.cloudflare.com/observability/pricing/),
which took effect on 2026-12-01.

| Item                                             | Included                                                        | Beyond that                                                                                           |
| ------------------------------------------------ | --------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| R2 storage                                       | 10 GB-month per month                                           | $0.015 per GB-month; $0.0185 for subscriptions from 2027-01-01, and for existing ones from 2027-03-15 |
| R2 Class A operations (uploads)                  | 1 million per month                                             | $4.50 per million                                                                                     |
| R2 Class B operations (reads)                    | 10 million per month                                            | $0.36 per million                                                                                     |
| R2 egress                                        | free                                                            | free                                                                                                  |
| Requests to static assets                        | free and unlimited                                              | free                                                                                                  |
| Requests to the Worker, Free plan                | 100,000 per day                                                 | none: 429                                                                                             |
| Requests to the Worker, Paid plan ($5 per month) | 10 million per month                                            | $0.30 per million                                                                                     |
| Observability ingestion, Free plan               | 0.5 GB per day                                                  | none: ingestion stops until 00:00 UTC                                                                 |
| Observability, Paid plan                         | 50 GB of ingestion and 10 GB-month of storage per billing cycle | $0.25 per GB; $0.10 per GB-month                                                                      |

All of these allowances belong to the Cloudflare account,
and every Worker, bucket, and tool in the account uses them together.
The numbers below are what this example's own requests can use.

Each request to the Worker makes at most two R2 Class B operations (see above).
A `GET` makes one `get()`, a `HEAD` makes one `head()`,
and a path outside `data/` or another method makes none.
A `GET` takes a second operation only when R2 rejects its range,
as for a range past the end or a storage fault,
or when `If-Range` names an older version.
Each range request that the map makes, for a part of the archive, takes one.
A client can also ask for the whole 118 MB archive,
with no `Range` header or with several ranges:
that is one request and one operation, like a range request,
and R2 does not charge for the bytes, because egress is free.
The archive is 0.118 GB of storage, and its upload is a few Class A operations.

On the Workers Free plan, the account's Workers run at most 100,000 times a day.
After that, Cloudflare answers `/data/*` with 429 until midnight UTC,
so the page loads but the map draws no cells.
For this example alone, that is about 16,000 first views a day at 6 range requests each,
or about 9,000 visits that also zoom to a city, at 11.
In a 31-day month, 3.1 million range requests make 3.1 million Class B operations.
If every request needed two, they would make 6.2 million;
both are less than the 10 million that the account includes.
The account pays for R2 reads only if its total use goes past the included amounts.

On the Paid plan, beyond the included 10 million requests and 10 million Class B operations,
each million range requests costs $0.30 for the Worker and $0.36 for R2, or $0.66.
That is about 91,000 visits that zoom to a city.
If every request needed two operations, the most that the Worker makes,
a million requests would cost $0.30 and $0.72, or $1.02.
This leaves out CPU time, which is billed past 30 million CPU milliseconds a month
and has not been measured on Cloudflare,
and Workers Logs.

`wrangler.jsonc` keeps Workers Logs on and traces off.
Workers Logs stores one event for each request to the Worker,
and an error event for each 503.
On the Free plan, ingestion stops at the daily allowance and costs nothing.
On the Paid plan, ingestion past 50 GB in a billing cycle costs $0.25 per GB,
and storage past 10 GB-month costs $0.10 per GB-month.
The size of one event has not been measured.
To turn the logs off, set `observability.enabled` to `false`.

## Measurements

On 2026-12-19, headless Chrome at 1280 by 800 pixels opened the page with an empty cache,
waited for the map to settle, and then moved to Portland, Oregon (`#10/45.52/-122.68`).
The meter counts reads of the archive, each a part that the map asked for,
and the bytes that those reads returned to the map.
With an empty cache and no failed reads, a read is one 206 response.
In every run with the Worker, the meter's numbers matched Chrome's own count
of 206 responses and their bytes.
In every run with Hugging Face, the meter's reads matched Chrome's count of redirects.
A read that the browser answers from its cache also counts,
and a read that fails or is cancelled counts without bytes.

| Source                                               | View                       | Reads | Bytes returned | Share of the archive |
| ---------------------------------------------------- | -------------------------- | ----: | -------------: | -------------------: |
| Hugging Face, with `mise run example:dev`            | first view                 |     6 |        87.5 kB |                0.07% |
|                                                      | after the move to Portland |    11 |         146 kB |                0.12% |
| Worker and local R2, with `mise run example:preview` | first view                 |     6 |        87.5 kB |                0.07% |
|                                                      | after the move to Portland |    11 |         146 kB |                0.12% |

The counts are totals for the visit; the bytes are 87,457 and 145,835.
Hugging Face answers each read with a 302 to its storage and then a 206;
the meter counts the read once.
These runs were local, and a deployed Worker has not been measured.

The meter counts archive reads only.
The page also loads files from the site itself, which the meter does not count:

| File                                                                  |   Bytes |    gzip |  Brotli |
| --------------------------------------------------------------------- | ------: | ------: | ------: |
| `basemap.json`: land, lakes, borders, and place names                 | 789,769 | 210,284 | 134,249 |
| `fonts/Noto Sans Regular/0-255.pbf`, for every label                  |  76,044 |  45,960 |  35,612 |
| `fonts/Noto Sans Regular/256-511.pbf`, only for the label "Utqiaġvik" | 127,726 |  62,260 |  46,455 |

The compressed sizes are from `gzip -9` and `brotli -q 11` on this computer;
what Cloudflare sends depends on its own compression settings.

## The grid's angle on the map

The grid's cells are squares in each region's Albers equal-area projection,
so on this north-up Web Mercator map they look turned
by the angle between the projection's grid north and true north.
The page states the grid's angle on the screen at the center of the view,
from that angle and the map's bearing,
and a button turns the map so that the grid is upright there,
or back to north up when it is.
The angle is the one on this Web Mercator map,
which `gridBearing` in `src/lib/grid-angle.ts` gives,
with each region's projection parameters as the published GeoParquet files record them.
Over the bounding box of the contiguous United States' cell centers,
evaluated on a lattice of 201 by 201 points over the bounds in `src/lib/regions.json`,
it runs from 17.6° counterclockwise at the west edge
to 17.8° clockwise at the east edge.
At Portland (`#10/45.52/-122.68`) it is 16.03° counterclockwise,
which the page shows as 16°;
the view's center is in `CN_0384_0324`,
and as an azimuth on the ellipsoid, the west edge of the cell beside it, `CN_0383_0324`,
runs 16.09° west of north.
Where the angle is less than 0.05°, the grid counts as upright,
and with north up there the button has nothing to do and is off.
The tests compare `gridBearing` with the west edges of real cells in all six regions,
transformed by PROJ.

## Generated files

- `src/lib/regions.json` and `src/lib/grid-cells.json` come from `scripts/regions.py`,
  which reads the published GeoParquet files with DuckDB.
  Run it from the repository root with `uv run python examples/cloudflare/scripts/regions.py`.
- `public/basemap.json` comes from `scripts/basemap.ts`
  and [Natural Earth 5.1.2](https://github.com/nvkelso/natural-earth-vector/tree/v5.1.2/geojson).
  The script's header lists the five files that it reads.
- The glyph files are Noto Sans Regular from
  [protomaps/basemaps-assets](https://github.com/protomaps/basemaps-assets)
  at commit `028c18f713baecad011301ff7a69acc39bcc2ae7`.

## Checks

`mise run example:check` runs Oxlint, oxfmt, `astro check`, `tsc` for the Worker,
and the Vitest tests.
The Worker's tests run in the local Workers runtime against a simulated R2 bucket.

## Credits

The base map and place names are from [Natural Earth](https://www.naturalearthdata.com/),
which is in the public domain.
Noto Sans is licensed under the SIL Open Font License; see `public/fonts/OFL.txt`.
The grid and its counts are from the U.S. Census Bureau,
which does not endorse this map.
