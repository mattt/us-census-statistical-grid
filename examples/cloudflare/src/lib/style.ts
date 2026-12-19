import type { ExpressionSpecification, FilterSpecification, StyleSpecification } from "maplibre-gl";

// The archive's one layer, as `census-grid build tiles` writes it.
// At zoom levels 9 and 10, each feature is a 1 km cell; below 9, a block of
// block_size by block_size cells with summed counts. Empty cells are left out.
export const GRID_LAYER = "grid";
export const CELL_ZOOM = 9;

// Housing-unit addresses per square kilometer. A cell is 1 km², so at zoom 9
// and above this is the cell's count. A block's sum is divided by its area,
// block_size², so that one scale serves every zoom level.
export const DENSITY: ExpressionSpecification = [
  "/",
  ["get", "housing_unit_addresses"],
  ["*", ["get", "block_size"], ["get", "block_size"]],
];

// Seven classes from the viridis color map, from 0.36 to 1.0. Viridis grows
// lighter from class to class, also for readers with a common color vision
// deficiency, so the order of the classes stays readable. Every class has a
// contrast ratio of at least 3:1 with the land and the water (style.test.ts).
export const CLASSES = [
  { min: 0, color: "#2e6f8e", label: "Under 10" },
  { min: 10, color: "#23888e", label: "10 to 50" },
  { min: 50, color: "#1fa187", label: "50 to 250" },
  { min: 250, color: "#3bbb75", label: "250 to 500" },
  { min: 500, color: "#73d056", label: "500 to 1,000" },
  { min: 1000, color: "#b8de29", label: "1,000 to 2,500" },
  { min: 2500, color: "#fde725", label: "2,500 or more" },
] as const;

// Cells with group-quarters addresses but no housing-unit addresses.
// A light gray, far from every class also under simulated color vision deficiencies.
export const GROUP_QUARTERS_ONLY = { color: "#b0b4ba", label: "None; group quarters only" };

export const COLORS = {
  water: "#0a1a26",
  land: "#14161a",
  country: "#7b8494",
  state: "#4a515d",
  // A white line on a black one, visible on every class.
  selected: "#ffffff",
  selectedCasing: "#000000",
};

export const FILL_COLOR: ExpressionSpecification = [
  "case",
  ["==", ["get", "housing_unit_addresses"], 0],
  GROUP_QUARTERS_ONLY.color,
  [
    "step",
    DENSITY,
    CLASSES[0].color,
    ...CLASSES.slice(1).flatMap(({ min, color }) => [min, color]),
  ] as ExpressionSpecification,
];

/** Matches the copies of one feature in every tile, or no feature. */
export function selectedFilter(gridId: string | null): FilterSpecification {
  return ["==", ["get", "grid_id"], gridId ?? ""];
}

export function buildStyle(archiveUrl: string, basemapUrl: string): StyleSpecification {
  return {
    version: 8,
    sources: {
      basemap: {
        type: "geojson",
        data: basemapUrl,
        attribution: '<a href="https://www.naturalearthdata.com/">Natural Earth</a>',
      },
      grid: {
        type: "vector",
        url: `pmtiles://${archiveUrl}`,
        attribution:
          '<a href="https://www.census.gov/geographies/grids.html">U.S. Census Bureau</a>',
      },
    },
    layers: [
      { id: "water", type: "background", paint: { "background-color": COLORS.water } },
      {
        id: "land",
        type: "fill",
        source: "basemap",
        filter: ["==", ["get", "kind"], "land"],
        paint: { "fill-color": COLORS.land },
      },
      {
        id: "lakes",
        type: "fill",
        source: "basemap",
        filter: ["==", ["get", "kind"], "lake"],
        paint: { "fill-color": COLORS.water },
      },
      {
        id: "grid",
        type: "fill",
        source: "grid",
        "source-layer": GRID_LAYER,
        paint: { "fill-color": FILL_COLOR },
      },
      {
        id: "states",
        type: "line",
        source: "basemap",
        filter: ["==", ["get", "kind"], "state"],
        paint: { "line-color": COLORS.state, "line-width": 0.75 },
      },
      {
        id: "countries",
        type: "line",
        source: "basemap",
        filter: ["==", ["get", "kind"], "country"],
        paint: { "line-color": COLORS.country, "line-width": 1 },
      },
      {
        id: "selected-casing",
        type: "line",
        source: "grid",
        "source-layer": GRID_LAYER,
        filter: selectedFilter(null),
        paint: { "line-color": COLORS.selectedCasing, "line-width": 4 },
      },
      {
        id: "selected",
        type: "line",
        source: "grid",
        "source-layer": GRID_LAYER,
        filter: selectedFilter(null),
        paint: { "line-color": COLORS.selected, "line-width": 2 },
      },
    ],
  };
}
