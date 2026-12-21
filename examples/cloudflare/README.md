# Census grid map on Cloudflare

![Housing-unit addresses per square kilometer in Portland, Oregon, with north up and one grid cell selected.](map.webp)

This example maps housing-unit addresses per square kilometer
using the [U.S. Census Bureau's Statistical Grid](../../README.md).
You can try it with the PMTiles archive on Hugging Face
or serve the archive from Cloudflare R2 with a Worker.

## Try the map

Start [Astro](https://astro.build/) from the repository root.
You don't need a Cloudflare account or a local copy of the archive.

```sh
mise install
mise run example:dev
```

Open the [map of Portland, Oregon](http://localhost:4731/#9.35/45.53/-122.67)
and select a square to see its grid ID and address counts.
At zoom level 9 and above, each square covers 1 km².
Zoom out to see blocks of cells.
A block's color shows the average density across its area, including water.
Select the block to see its totals.

As you pan, watch **Archive reads this visit**.
[MapLibre GL JS](https://maplibre.org/) uses
[`pmtiles`](https://github.com/protomaps/PMTiles/tree/main/js)
to read just the parts of the archive it needs with HTTP range requests.
The meter includes reads from the browser cache.
The site serves its own base map, place names, and font.

Open <http://localhost:4731/> for the national view.
To stop Astro, run `mise exec -- npx astro dev stop` in `examples/cloudflare`.

### Use another archive

Set `PUBLIC_PMTILES_URL` to a full URL
or a same-origin path before you start or build the site.
An external host must allow cross-origin range requests.
Add the host to `connect-src` in `examples/cloudflare/public/_headers`.

## Download the archive for R2

For local R2 testing or deployment, start in a directory outside the repository
and download the 118 MB archive.
Check that the SHA-256 checksum matches the one below.

```sh
ARCHIVE="$PWD/grid_2026-11.pmtiles"
curl -L -o "$ARCHIVE" https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11.pmtiles
shasum -a 256 "$ARCHIVE"   # 0b1befc0fbf561488d682e4cdc20aedb3677c82ffc3c8c6359919d302e7807a3
```

Keep the same shell open so `ARCHIVE` stays set.
You can [deploy](#deploy) without running the local preview.

## Test the Worker with local R2

Wrangler simulates an R2 bucket on your computer.
You don't need a Cloudflare account.
From the repository root, load the archive and start the preview.

```sh
mise run example:upload:local "$ARCHIVE"
mise run example:preview
```

`example:preview` builds the site and runs the Worker with `wrangler dev`.
Open <http://localhost:8731/>.
Under **Archive reads this visit**, check that the source is `localhost:8731`.

## Deploy

You need a Cloudflare account with R2 enabled.
If you opened a new shell, set `ARCHIVE` to the absolute path
of the [verified archive](#download-the-archive-for-r2).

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

   ```sh
   mise exec -- npx wrangler r2 object put census-grid/data/2026-11/grid_2026-11.pmtiles \
     --file "$ARCHIVE" --remote
   ```

3. Build the site so the map requests the archive from the Worker.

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

The Worker handles only `GET` and `HEAD` requests under `/data/`.
For a `GET` with a single valid byte range,
the Worker normally reads just that range from R2.
It returns the whole archive if the range is missing or malformed,
the request specifies multiple ranges,
or the request includes an `If-Range` header that doesn't match the current ETag.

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

From the repository root, run `mise run example:check` to check formatting,
lint the code, check types, and run tests.
Worker tests use a simulated R2 bucket.

## Credits

The base map and place names come from
[Natural Earth](https://www.naturalearthdata.com/), which is in the public domain.
The SIL Open Font License (`public/fonts/OFL.txt`) covers Noto Sans.
The U.S. Census Bureau supplies the grid and counts
and does not endorse this map.
