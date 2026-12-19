import { PUBLIC_PMTILES_URL } from "astro:env/client";
import {
  addProtocol,
  AttributionControl,
  type ErrorEvent,
  MapLibreMap,
  NavigationControl,
  setWorkerUrl,
} from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import "maplibre-gl/dist/maplibre-gl.css";
import { FetchSource, PMTiles, Protocol } from "pmtiles";
import { formatBytes, formatCount, formatPercent } from "../lib/format.ts";
import { describeGridAngle, turn, UPRIGHT_TOLERANCE } from "../lib/grid-angle.ts";
import { GridControl } from "./grid-control.ts";
import { MeteredSource, type Meter } from "../lib/metered-source.ts";
import { blockSizeAt, buildStyle, CELL_ZOOM, featureAtZoom, selectedFilter } from "../lib/style.ts";

// The size of grid_2026-11.pmtiles, which both data sources serve.
const ARCHIVE_BYTES = 118_097_466;

// MapLibre finds its worker next to its own module, which the bundle moves.
setWorkerUrl(workerUrl);

// A relative setting, such as /data/..., resolves against this page's origin.
const archiveUrl = new URL(PUBLIC_PMTILES_URL, window.location.href).href;

const element = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const meterReads = element("meter-reads");
const meterBytes = element("meter-bytes");
const meterShare = element("meter-share");
const cell = element<HTMLDListElement>("cell");
const cellHint = element("cell-hint");
element("archive-host").textContent = new URL(archiveUrl).host;

let frame = 0;
function showMeter(meter: Meter) {
  // Many reads can finish in one frame; draw the numbers once per frame.
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(() => {
    meterReads.textContent = formatCount(meter.reads);
    meterBytes.textContent = formatBytes(meter.bytes);
    meterShare.textContent = formatPercent(meter.bytes / ARCHIVE_BYTES);
  });
}

const protocol = new Protocol();
protocol.add(new PMTiles(new MeteredSource(new FetchSource(archiveUrl), showMeter)));
addProtocol("pmtiles", protocol.tile);

// MapLibre ignores a view in the URL that is outside the limits below, and
// shows the default bounds instead. Keep such a view, such as
// #-0.5/18.25/-66.45 or #10/40/-96/45/60, with the zoom raised to 0 and
// without the pitch.
const view = window.location.hash.slice(1).split("/");
if (view.length >= 3) {
  view[0] = String(Math.max(0, Number(view[0])));
  history.replaceState(null, "", `#${view.slice(0, 4).join("/")}`);
}

const map = new MapLibreMap({
  container: "map",
  style: buildStyle(window.location.href, archiveUrl),
  bounds: [-125, 24, -66, 50],
  // Zoom 0 has the archive's largest blocks, and blockSizeAt() expects no
  // zoom below it. The grid's angle on the screen assumes a flat, unpitched
  // map, so pitch is off, also for a pitch in the URL.
  minZoom: 0,
  maxZoom: 12,
  maxPitch: 0,
  // Keep the view in the URL, such as #10/45.52/-122.68, so that a view can be shared.
  hash: true,
  attributionControl: false,
});
// The compass shows north and turns the map back to north when selected.
map.addControl(new NavigationControl({ visualizePitch: false }));
// Below the compass, a button that turns the map so that the grid is upright.
const gridControl = new GridControl();
map.addControl(gridControl);
map.addControl(new AttributionControl({ compact: true }));

// pmtiles keeps a failed read of the archive's header or a directory, so the
// map cannot recover from it without a reload. MapLibre logs errors only when
// nothing listens for them, so this listener logs them itself.
const archiveError = element("archive-error");
element("archive-reload").addEventListener("click", () => window.location.reload());
map.on("error", (event: ErrorEvent & { sourceId?: string }) => {
  console.error(event.error);
  if (event.sourceId === "grid") archiveError.hidden = false;
});

map.on("mousemove", "grid", () => (map.getCanvas().style.cursor = "pointer"));
map.on("mouseleave", "grid", () => (map.getCanvas().style.cursor = ""));

// The selected feature's block size. A feature with the same grid_id at
// another zoom level is a different block, so a change of block size clears it.
let selectedSize: number | null = null;

function select(props: Record<string, unknown> | null) {
  selectedSize = props ? Number(props["block_size"]) : null;
  const filter = selectedFilter(props ? String(props["grid_id"]) : null, selectedSize ?? 0);
  map.setFilter("selected-casing", filter);
  map.setFilter("selected", filter);
  cell.hidden = props === null;
  cellHint.hidden = props !== null;
  if (!props || selectedSize === null) return;
  element("cell-id").textContent = String(props["grid_id"]);
  element("cell-kind").textContent =
    selectedSize === 1
      ? "1 km cell"
      : `Block of ${selectedSize} by ${selectedSize} cells, zoom in to level ${CELL_ZOOM} for cells`;
  element("cell-housing").textContent = formatCount(Number(props["housing_unit_addresses"]));
  element("cell-group").textContent = formatCount(Number(props["group_quarters_addresses"]));
}

function selectAt(point: { x: number; y: number }) {
  const features = map.queryRenderedFeatures([point.x, point.y], { layers: ["grid"] });
  select(featureAtZoom(features, map.getZoom())?.properties ?? null);
}

map.on("click", (event) => selectAt(event.point));
// From the keyboard: the arrow keys move the focused map, and Enter selects
// the cell at the center of the view.
map.getCanvas().addEventListener("keydown", (event) => {
  if (event.key === "Enter") selectAt(map.project(map.getCenter()));
});
map.on("zoom", () => {
  if (selectedSize !== null && blockSizeAt(map.getZoom()) !== selectedSize) select(null);
});

// The grid's angle on the screen at the center of the view. The grid control
// is pressed while the grid is upright there. Selecting it turns the map so
// that the grid is upright, or, when it is, back to north up.
const gridAngle = element("grid-angle");
let target: number | null = null;

function showGridAngle() {
  const { lng, lat } = map.getCenter();
  const described = describeGridAngle(lng, lat, map.getBearing());
  target = described.target;
  gridAngle.textContent = described.text;
  const pressed = target !== null && Math.abs(turn(map.getBearing() - target)) < UPRIGHT_TOLERANCE;
  // Where north up makes the grid upright, the pressed button has nothing to do.
  gridControl.show(pressed, target === null || (pressed && target === 0));
}

gridControl.button.addEventListener("click", () => {
  const pressed = gridControl.button.getAttribute("aria-pressed") === "true";
  map.easeTo({ bearing: pressed ? 0 : (target ?? 0) });
});
map.on("moveend", showGridAngle);
showGridAngle();
