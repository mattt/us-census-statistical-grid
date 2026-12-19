# Census grid map on Cloudflare

This one-page site maps housing-unit addresses
from the PMTiles archive `grid_2026-11.pmtiles`.
The page reads only the parts of the 118 MB archive that the view needs,
with HTTP range requests,
and a meter beside the map counts those reads and their bytes.
Hugging Face serves the archive by default.
On Cloudflare, a Worker serves it from R2.

The site uses [Astro](https://astro.build/),
[MapLibre GL JS](https://maplibre.org/),
and [`pmtiles`](https://github.com/protomaps/PMTiles/tree/main/js).
It serves its own base map, place names, and font without a map service.

## Run locally

Start in the repository root.

```sh
mise install
mise run example:dev
```

`mise install` installs Node.js 24 with the repository's other tools.
`example:dev` installs packages with `npm ci` before starting Astro.

Open <http://localhost:4731/>.
Ctrl-C stops the server.

Hugging Face accepts range requests from any origin.
At build time, `PUBLIC_PMTILES_URL` takes a full URL or a same-origin path.
Add any other archive host to the Content Security Policy's `connect-src`
in `public/_headers`.

## Run with the Worker and a local R2 bucket

No Cloudflare account is needed.
Download the archive outside the repository and check its SHA-256 checksum.

```sh
ARCHIVE="$PWD/grid_2026-11.pmtiles"
curl -L -o "$ARCHIVE" https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11.pmtiles
shasum -a 256 "$ARCHIVE"   # 0b1befc0fbf561488d682e4cdc20aedb3677c82ffc3c8c6359919d302e7807a3
```

In the same shell, change to the repository.

```sh
mise run example:upload:local "$ARCHIVE"
mise run example:preview
```

Open <http://localhost:8731/>.
`example:upload:local` puts the archive in Wrangler's simulated bucket
under `examples/cloudflare/.wrangler/`.
Paths can be relative to the current directory.
`example:preview` builds with
`PUBLIC_PMTILES_URL=/data/2026-11/grid_2026-11.pmtiles`
and serves the site with `wrangler dev`, which runs the Worker locally.

## Deploy

You need a Cloudflare account with R2 enabled
and `ARCHIVE` set to the verified archive's path.

After `mise run example:setup`, work in `examples/cloudflare`.
Log in once with `mise exec -- npx wrangler login`.
`mise exec --` uses mise's Node.js for Wrangler, which needs 22.19.0 or later.

1. Create the bucket.

   ```sh
   mise exec -- npx wrangler r2 bucket create census-grid --update-config=false
   ```

   Without `--update-config=false`, Wrangler asks to add the bucket
   to `wrangler.jsonc`.
   Answer no because the bucket is already bound as `GRID`.
   For another bucket name, change `bucket_name` in `wrangler.jsonc` too.

2. Upload the archive under `data/`.

   ```sh
   mise exec -- npx wrangler r2 object put census-grid/data/2026-11/grid_2026-11.pmtiles \
     --file "$ARCHIVE" --remote
   ```

   The 118 MB archive fits Wrangler's 315 MB upload limit.

3. Build the site for same-origin requests.

   ```sh
   PUBLIC_PMTILES_URL=/data/2026-11/grid_2026-11.pmtiles mise run example:build
   ```

4. Deploy the Worker and site.

   ```sh
   mise exec -- npx wrangler deploy
   ```

The archive exceeds the
[25 MiB limit for Workers static assets](https://developers.cloudflare.com/workers/platform/limits/#static-assets).
Static assets also return the whole file for
[range requests](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/#range-requests).

## What the Worker does

`wrangler.jsonc` runs the Worker only for `/data/*`.
Workers static assets serve the page, scripts, base map, and font.
For `/data/2026-11/grid_2026-11.pmtiles`, the Worker (`worker/index.ts`)
reads the key `data/2026-11/grid_2026-11.pmtiles` in the bucket bound as `GRID`.
It never lists the bucket or reads outside `data/`.

Each request takes at most two R2 Class B operations.

- Paths outside `data/` get 404.
  So do keys over 1,024 characters and keys with `..`, an empty segment,
  or a character other than a letter, a digit, `_`, `.`, `-`, and `/`.
  Methods other than `GET` and `HEAD` get 405 with `Allow: GET, HEAD`.
  None of these reads R2.
- `HEAD` takes one `head()`.
- `GET` takes one `get()` with the byte range from `Range`, if present.
  The unit `bytes` is case-insensitive.
  With no `Range`, several ranges, or a malformed range,
  `get()` reads the whole object.
  R2 shortens ranges that end past the object.

Browsers send `If-Range` to complete a cached partial response.
With `If-Range`, R2 reads the range only for a matching strong ETag.
Weak tags and dates never match, so the Worker reads the whole object.

R2 doesn't document how `get()` compares weak tags or `*`.
The Worker checks R2's ETag against `If-Match` (412 on failure),
then `If-None-Match` (304 on failure), per RFC 9110, section 13.2.2.
Partial responses get 206 with `Content-Range` and whole objects get 200.

Only two cases add an operation.

- **R2 rejects a ranged `get()`.**
  Causes include ranges past the end and storage faults.
  One `head()` supplies the size and ETag for preconditions.
  Then a range starting past the end or an empty suffix gets 416
  with `Content-Range: bytes */<size>`.
  Other failures get 503.
- **R2 sends no body because `If-Range` names another version.**
  After the precondition checks, a second `get()` reads the whole object
  for 200 only if the ETag hasn't changed.

In tests, `GRID` records every call from the Worker's `fetch` handler.
The tests list the exact calls per request and fail on a third call
or anything except `head()` and `get()`.
They also check that the Worker cancels every unused R2 body, as for a 304.

A read that fails before the response starts gets 503 and a log entry.
So does a change between `get()` calls.
A change before the `head()` that follows a rejected range
gets the answer for the new object, such as 404 after a deletion,
or 503 if the object now holds the range.
A stream failure ends the response early, after the status goes out.
A failed cancel gets a log entry, and the response still goes out.

Responses 200, 206, and 304 carry `Accept-Ranges: bytes`, the object's `ETag`,
and `Cache-Control: public, max-age=86400`.
Responses 404, 405, 412, 416, and 503 carry `Cache-Control: no-store`.

Browsers reuse ranges for a day, so overwriting a key can leave stale ranges.
Give each release a new key, such as `data/2027-05/grid_2027-05.pmtiles`,
and rebuild the site with that path.
The archive's size in `src/scripts/map.ts` (`ARCHIVE_BYTES`)
and the size and release date in `src/pages/index.astro` are fixed text,
so update them too.

The Worker doesn't use the Cache API, which
[has no effect](https://developers.cloudflare.com/r2/examples/cache-api/)
on `*.workers.dev`, where the first deployment runs.
[Workers Cache](https://developers.cloudflare.com/workers/cache/)
bills every Worker request at the request rate,
including otherwise free static assets.
Each `GET` or `HEAD` for a valid key under `data/` therefore reads from R2.

## Cost

The figures come from Cloudflare's
[R2 pricing](https://developers.cloudflare.com/r2/pricing/),
[Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/),
[Workers limits](https://developers.cloudflare.com/workers/platform/limits/),
[static assets billing](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/),
and [Observability pricing](https://developers.cloudflare.com/observability/pricing/),
which took effect on 2026-12-01.
All five pages were read on 2026-12-19.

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

Workers, buckets, and tools share the account's allowances.
These estimates cover only this example.

The archive uses 0.118 GB and takes a few Class A operations to upload.
Each map range request takes one Class B operation.
Reading all 118 MB (no `Range` or several ranges)
also takes one request and one operation, with free R2 egress.

**Workers Free.**
The daily limit of 100,000 Worker requests covers about 16,000 first views
(6 range requests each) or 9,000 visits that zoom to a city (11 each).
After that, `/data/*` gets 429 until midnight UTC.
The page loads without grid cells.

In a 31-day month, 3.1 million range requests take
3.1 million Class B operations, or 6.2 million at two per request.
Both fall below the account's 10 million free reads.

**Workers Paid.**
Beyond 10 million requests and 10 million Class B operations,
a million range requests cost $0.30 for the Worker plus $0.36 for R2, or $0.66.
That's about 91,000 visits that zoom to a city.
At two operations per request, the cost is $0.30 plus $0.72, or $1.02.

These estimates exclude Workers Logs and CPU time.
CPU time is billed beyond 30 million CPU milliseconds a month
and hasn't been measured on Cloudflare.

`wrangler.jsonc` enables Workers Logs and disables traces.
Workers Logs stores one event per Worker request and an error event per 503.
On Free, ingestion stops at the daily allowance and costs nothing.
On Paid, ingestion beyond 50 GB per billing cycle costs $0.25 per GB,
and storage beyond 10 GB-month costs $0.10 per GB-month.
Event size hasn't been measured.
Set `observability.enabled` to `false` to disable logs.

## Measurements

On 2026-12-19, headless Chrome (1280 by 800 pixels) opened the page
with an empty cache, waited for the map to settle,
then moved to Portland, Oregon (`#10/45.52/-122.68`).

The meter counts archive reads, including cache hits,
and bytes returned to the map.
Failed or cancelled reads count without bytes.
With an empty cache and no failed reads, a read is one 206 response.
In every Worker run, the totals matched Chrome's count of 206 responses
and their bytes.
With Hugging Face, reads matched Chrome's redirect count in every run.

| Source                                               | View                       | Reads | Bytes returned | Share of the archive |
| ---------------------------------------------------- | -------------------------- | ----: | -------------: | -------------------: |
| Hugging Face, with `mise run example:dev`            | first view                 |     6 |        87.5 kB |                0.07% |
|                                                      | after the move to Portland |    11 |         146 kB |                0.12% |
| Worker and local R2, with `mise run example:preview` | first view                 |     6 |        87.5 kB |                0.07% |
|                                                      | after the move to Portland |    11 |         146 kB |                0.12% |

Visit totals were 87,457 bytes at first and 145,835 after the move.
Hugging Face returns a 302 to storage followed by a 206, counted as one read.
All runs were local.
A deployed Worker hasn't been measured.

The meter excludes these files served by the site.

| File                                                                  |   Bytes |    gzip |  Brotli |
| --------------------------------------------------------------------- | ------: | ------: | ------: |
| `basemap.json`: land, lakes, borders, and place names                 | 789,769 | 210,284 | 134,249 |
| `fonts/Noto Sans Regular/0-255.pbf`, for every label                  |  76,044 |  45,960 |  35,612 |
| `fonts/Noto Sans Regular/256-511.pbf`, only for the label "Utqiaġvik" | 127,726 |  62,260 |  46,455 |

Local compression used `gzip -9` and `brotli -q 11`.
Cloudflare's compression settings determine what it sends.

## The grid's angle on the map

Cells are squares in each region's Albers equal-area projection.
On a north-up Web Mercator map, they look turned
by the angle between grid north and true north.
`gridBearing` in `src/lib/grid-angle.ts` computes that Web Mercator angle
from each region's projection parameters in the published GeoParquet files.

The page adjusts for map bearing to show the grid's angle on screen
at the center of the view.
The grid button below the compass turns the map to make the grid upright there
or restore north up.
Below 0.05°, the grid counts as upright.
If north is also up, the button is disabled.

On a lattice of 201 by 201 points over the bounding box of cell centers
in the contiguous United States (`src/lib/regions.json`),
the angle ranges from 17.6° counterclockwise at the west edge
to 17.8° clockwise at the east edge.

At Portland (`#10/45.52/-122.68`), the view centers on `CN_0384_0324`.
The page rounds 16.03° counterclockwise to 16°.
On the ellipsoid, the west edge of neighboring `CN_0383_0324`
has an azimuth of 16.09° west of north.
Tests compare `gridBearing` with the west edges of real cells
in all six regions, transformed by PROJ.

## Generated files

- `scripts/regions.py` reads the published GeoParquet files with DuckDB
  to write `src/lib/regions.json` and `src/lib/grid-cells.json`.
  From the repository root, run
  `uv run python examples/cloudflare/scripts/regions.py`.
- `scripts/basemap.ts` builds `public/basemap.json` from
  [Natural Earth 5.1.2](https://github.com/nvkelso/natural-earth-vector/tree/v5.1.2/geojson).
  Its header lists the five input files.
- Noto Sans Regular glyphs come from
  [protomaps/basemaps-assets](https://github.com/protomaps/basemaps-assets)
  at commit `028c18f713baecad011301ff7a69acc39bcc2ae7`.

## Checks

`mise run example:check` runs Oxlint, oxfmt, `astro check`,
`tsc` for the Worker, and Vitest.
Worker tests use the local Workers runtime and a simulated R2 bucket.

## Credits

The base map and place names come from
[Natural Earth](https://www.naturalearthdata.com/), which is in the public domain.
The SIL Open Font License (`public/fonts/OFL.txt`) covers Noto Sans.
The U.S. Census Bureau supplies the grid and counts
and does not endorse this map.
