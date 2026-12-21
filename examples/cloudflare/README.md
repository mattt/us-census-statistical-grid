# Census grid map on Cloudflare

This map shows housing-unit addresses per square kilometer.
At zoom level 9 and above, each square represents a 1 km grid cell.
At lower zoom levels, the map shows the average density across each block
of cells.

The map uses HTTP range requests to read only the parts of
`grid_2026-11.pmtiles` it needs for the current view.
The meter counts archive reads and bytes returned, including cache hits.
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

`example:dev` runs `npm ci` as needed before starting Astro.
Open <http://localhost:4731/>.
Press Ctrl-C to stop the server.

To use another archive, set `PUBLIC_PMTILES_URL` to a full URL
or a same-origin path before you start or build the site.
An external host must allow cross-origin range requests.
Add the host to `connect-src` in `examples/cloudflare/public/_headers`.

## Run with the Worker and a local R2 bucket

No Cloudflare account is needed.
Download the archive outside the repository and check its SHA-256 checksum.

```sh
ARCHIVE="$PWD/grid_2026-11.pmtiles"
curl -L -o "$ARCHIVE" https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11.pmtiles
shasum -a 256 "$ARCHIVE"   # 0b1befc0fbf561488d682e4cdc20aedb3677c82ffc3c8c6359919d302e7807a3
```

In the same shell, change to the repository root.
Upload the archive to Wrangler's simulated R2 bucket and start the preview.

```sh
mise run example:upload:local "$ARCHIVE"
mise run example:preview
```

Open <http://localhost:8731/>.
The preview runs the Worker locally with `wrangler dev`.

## Deploy

You need a Cloudflare account with R2 enabled
and `ARCHIVE` set to the verified archive's path.

Run `mise run example:setup` from the repository root.
Then change to `examples/cloudflare` and log in with
`mise exec -- npx wrangler login`.

1. Create the bucket.

   ```sh
   mise exec -- npx wrangler r2 bucket create census-grid --update-config=false
   ```

   `wrangler.jsonc` already binds the bucket as `GRID`.
   If you use another name, change `bucket_name` there
   and use the same name in the upload command.

2. Upload the archive under `data/`.
   Wrangler accepts files up to 315 MB.

   ```sh
   mise exec -- npx wrangler r2 object put census-grid/data/2026-11/grid_2026-11.pmtiles \
     --file "$ARCHIVE" --remote
   ```

3. Build the site for same-origin requests.

   ```sh
   PUBLIC_PMTILES_URL=/data/2026-11/grid_2026-11.pmtiles mise run example:build
   ```

4. Deploy the Worker and site.

   ```sh
   mise exec -- npx wrangler deploy
   ```

## What the Worker does

Cloudflare serves the page, scripts, base map, and font as static assets.
The 118 MB archive exceeds the
[25 MiB limit for static assets](https://developers.cloudflare.com/workers/platform/limits/#static-assets).
Static assets also return the whole file for
[range requests](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/#range-requests).

The Worker handles `GET` and `HEAD` requests under `/data/` only.
For a single valid byte range, it normally reads just that range from R2.
If the archive has changed since the client's `If-Range` ETag,
the Worker returns the full archive.
A `GET` request with no range, a malformed range header, or multiple ranges
returns the whole archive.

Browsers can cache ranges for a day.
To avoid mixing old and new data, give each release a new R2 key
and rebuild the site with the new path in `PUBLIC_PMTILES_URL`.
Update `ARCHIVE_BYTES` in `src/scripts/map.ts`
and the archive size and release date in `src/pages/index.astro`.

## Cost

Each range request that reaches the Worker counts toward your account's
[Workers limits](https://developers.cloudflare.com/workers/platform/limits/)
and usually takes one R2 Class B read.
If you reach the daily request limit on the Free plan,
the page can still load without grid cells.

See Cloudflare's pricing for
[Workers](https://developers.cloudflare.com/workers/platform/pricing/),
[static assets](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/),
and [R2](https://developers.cloudflare.com/r2/pricing/).
The example enables Workers Logs.
Log ingestion counts toward
[Observability usage](https://developers.cloudflare.com/observability/pricing/).
To disable logs, set `observability.enabled` to `false` in `wrangler.jsonc`.

## The grid's angle on the map

Cells are squares in each region's Albers equal-area projection.
On a north-up Web Mercator map, the grid looks tilted
where grid north differs from true north.

The legend shows the grid's angle at the center of the view.
Use the grid button below the compass to turn the map
so the grid is upright there.
Press it again to put north at the top.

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

Run `mise run example:check` to lint the code, check types, and run tests.

## Credits

The base map and place names come from
[Natural Earth](https://www.naturalearthdata.com/), which is in the public domain.
The SIL Open Font License (`public/fonts/OFL.txt`) covers Noto Sans.
The U.S. Census Bureau supplies the grid and counts
and does not endorse this map.
