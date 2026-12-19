import type { ExpressionSpecification, FilterSpecification, StyleSpecification } from "maplibre-gl";

// The archive's one layer, as `census-grid build tiles` writes it.
// At zoom levels 9 and 10, each feature is a 1 km cell; below 9, a block of
// block_size by block_size cells with summed counts. Empty cells are left out.
export const GRID_LAYER = "grid";
export const CELL_ZOOM = 9;

// Housing-unit addresses per square kilometer. A cell is 1 km², so at zoom 9
// and above this is the cell's count. A block's sum is divided by its whole
// area, block_size², also where it has no cells, such as over water, so that
// one scale serves every zoom level.
export const DENSITY: ExpressionSpecification = [
  "/",
  ["get", "housing_unit_addresses"],
  ["*", ["get", "block_size"], ["get", "block_size"]],
];

// Seven classes from the viridis color map, from 0.36 to 1.0. Viridis grows
// lighter from class to class, also for readers with a common color vision
// deficiency, so the order of the classes stays readable. Every class has a
// contrast ratio of at least 3:1 with the land and the water (style.test.ts).
// Each class starts at its min, which belongs to it and not to the class below.
export const CLASSES = [
  { min: 0, color: "#2e6f8e", label: "Under 10" },
  { min: 10, color: "#23888e", label: "10 to under 50" },
  { min: 50, color: "#1fa187", label: "50 to under 250" },
  { min: 250, color: "#3bbb75", label: "250 to under 500" },
  { min: 500, color: "#73d056", label: "500 to under 1,000" },
  { min: 1000, color: "#b8de29", label: "1,000 to under 2,500" },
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
  // Light text on a dark halo, readable on every class.
  label: "#ffffff",
  labelHalo: "#000000",
  // A white line on a black one, visible on every class.
  selected: "#ffffff",
  selectedCasing: "#000000",
  // The grid control, on MapLibre's white control background. When pressed,
  // the button is filled.
  controlBackground: "#ffffff",
  controlIcon: "#333333",
  controlPressed: "#0b57d0",
  controlPressedIcon: "#ffffff",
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

/**
 * The block size that the map shows at a zoom level. MapLibre draws a vector
 * source with 512-pixel tiles from tile zoom level floor(zoom), and the archive
 * has 1 km cells from CELL_ZOOM up, overzoomed past its last level, 10.
 */
export function blockSizeAt(zoom: number): number {
  return zoom >= CELL_ZOOM ? 1 : 2 ** (CELL_ZOOM - Math.floor(zoom));
}

/**
 * The first of the features that has the block size of the zoom level.
 * While a tile loads, MapLibre keeps its parent on screen, and the parent's
 * blocks can have the grid_id of a cell or a smaller block.
 */
export function featureAtZoom<T extends { properties: Record<string, unknown> }>(
  features: T[],
  zoom: number,
): T | undefined {
  return features.find((feature) => feature.properties["block_size"] === blockSizeAt(zoom));
}

/** Matches the copies of one feature in every tile, by its ID and block size, or no feature. */
export function selectedFilter(gridId: string | null, blockSize = 0): FilterSpecification {
  return [
    "all",
    ["==", ["get", "grid_id"], gridId ?? ""],
    ["==", ["get", "block_size"], blockSize],
  ];
}

// One open-licensed font, as SDF glyphs that the site serves itself, in
// public/fonts. MapLibre loads a range of 256 characters only when a label
// needs it: 0-255 for most names, and 256-511 for Utqiaġvik, Alaska.
export const FONT = "Noto Sans Regular";

export function buildStyle(siteUrl: string, archiveUrl: string): StyleSpecification {
  return {
    version: 8,
    glyphs: `${new URL("/fonts/", siteUrl).href}{fontstack}/{range}.pbf`,
    sources: {
      basemap: {
        type: "geojson",
        data: new URL("/basemap.json", siteUrl).href,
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
        // Natural Earth gives each place the smallest zoom level at which to label it.
        id: "places",
        type: "symbol",
        source: "basemap",
        filter: ["all", ["==", ["get", "kind"], "place"], [">=", ["zoom"], ["get", "min_zoom"]]],
        layout: {
          "text-field": ["get", "name"],
          "text-font": [FONT],
          "text-size": 13,
          "symbol-sort-key": ["-", ["get", "population"]],
        },
        paint: {
          "text-color": COLORS.label,
          "text-halo-color": COLORS.labelHalo,
          "text-halo-width": 1.5,
        },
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
