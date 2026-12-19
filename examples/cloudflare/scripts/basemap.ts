// Builds public/basemap.json, the map's land, lakes, borders, and place names,
// from Natural Earth GeoJSON files (public domain).
//
//   node scripts/basemap.ts <directory of Natural Earth GeoJSON> public/basemap.json
//
// The directory must hold these files from
// https://github.com/nvkelso/natural-earth-vector/tree/v5.1.2/geojson:
// ne_50m_land, ne_50m_lakes, ne_50m_admin_1_states_provinces_lines,
// ne_50m_admin_0_boundary_lines_land, and ne_10m_populated_places_simple,
// each with a .geojson extension.

import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

type Position = [number, number];
type Box = [west: number, south: number, east: number, north: number];
type Geometry =
  | { type: "Point"; coordinates: Position }
  | { type: "Polygon"; coordinates: Position[][] }
  | { type: "MultiPolygon"; coordinates: Position[][][] }
  | { type: "LineString"; coordinates: Position[] }
  | { type: "MultiLineString"; coordinates: Position[][] };
type Feature = { type: "Feature"; properties: Record<string, unknown>; geometry: Geometry };

// The areas that the map shows: North America with Hawaii and the Caribbean,
// American Samoa, and the western Pacific from Guam to the western Aleutians.
const BOXES: Box[] = [
  [-180, 5, -50, 84],
  [-175, -20, -165, -10],
  [140, 5, 180, 60],
];

// Three decimal places are about 100 m, finer than the 1:50m source.
const round = (value: number) => Math.round(value * 1000) / 1000;

function roundLine(line: Position[]): Position[] {
  const out: Position[] = [];
  for (const [x, y] of line) {
    const point: Position = [round(x), round(y)];
    const last = out.at(-1);
    if (!last || last[0] !== point[0] || last[1] !== point[1]) out.push(point);
  }
  return out;
}

/** Clips a closed ring to a box with the Sutherland-Hodgman algorithm. */
export function clipRing(ring: Position[], [west, south, east, north]: Box): Position[] {
  const edges: [(p: Position) => boolean, (a: Position, b: Position) => Position][] = [
    [(p) => p[0] >= west, (a, b) => at(a, b, (west - a[0]) / (b[0] - a[0]))],
    [(p) => p[0] <= east, (a, b) => at(a, b, (east - a[0]) / (b[0] - a[0]))],
    [(p) => p[1] >= south, (a, b) => at(a, b, (south - a[1]) / (b[1] - a[1]))],
    [(p) => p[1] <= north, (a, b) => at(a, b, (north - a[1]) / (b[1] - a[1]))],
  ];
  let points = ring.slice(0, -1);
  for (const [inside, cross] of edges) {
    const input = points;
    points = [];
    for (let i = 0; i < input.length; i++) {
      const current = input[i]!;
      const previous = input[(i + input.length - 1) % input.length]!;
      if (inside(current)) {
        if (!inside(previous)) points.push(cross(previous, current));
        points.push(current);
      } else if (inside(previous)) {
        points.push(cross(previous, current));
      }
    }
  }
  return points.length < 3 ? [] : [...points, points[0]!];
}

function at(a: Position, b: Position, t: number): Position {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
}

function polygons(geometry: Geometry): Position[][][] {
  if (geometry.type === "Polygon") return [geometry.coordinates];
  if (geometry.type === "MultiPolygon") return geometry.coordinates;
  return [];
}

function lines(geometry: Geometry): Position[][] {
  if (geometry.type === "LineString") return [geometry.coordinates];
  if (geometry.type === "MultiLineString") return geometry.coordinates;
  return [];
}

function bounds(points: Position[]): Box {
  const xs = points.map((p) => p[0]);
  const ys = points.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

function intersects(a: Box, b: Box): boolean {
  return a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3];
}

/** Clips each polygon to each box, and keeps the clipped polygons with an area. */
function clipPolygons(features: Feature[], kind: string): Feature[] {
  const out: Feature[] = [];
  for (const feature of features) {
    for (const [outer, ...holes] of polygons(feature.geometry)) {
      for (const box of BOXES) {
        // A polygon whose outer ring misses the box has nothing inside it.
        const clipped = roundLine(clipRing(outer!, box));
        if (clipped.length < 4) continue;
        const rings = [
          clipped,
          ...holes.map((ring) => roundLine(clipRing(ring, box))).filter((ring) => ring.length >= 4),
        ];
        out.push({
          type: "Feature",
          properties: { kind },
          geometry: { type: "Polygon", coordinates: rings },
        });
      }
    }
  }
  return out;
}

/** Keeps each line that touches a box, without clipping it. */
function keepLines(features: Feature[], kind: string): Feature[] {
  const out: Feature[] = [];
  for (const feature of features) {
    const kept = lines(feature.geometry)
      .filter((line) => BOXES.some((box) => intersects(bounds(line), box)))
      .map(roundLine)
      .filter((line) => line.length >= 2);
    if (kept.length > 0) {
      out.push({
        type: "Feature",
        properties: { kind },
        geometry: { type: "MultiLineString", coordinates: kept },
      });
    }
  }
  return out;
}

// The United States and its territories in Natural Earth's adm0_a3 codes.
const PLACE_COUNTRIES = new Set(["USA", "PRI", "VIR", "GUM", "MNP", "ASM"]);

/** Keeps each place's name, its smallest zoom level, and its population for ranking. */
function places(features: Feature[]): Feature[] {
  const out: Feature[] = [];
  for (const { properties, geometry } of features) {
    if (geometry.type !== "Point" || !PLACE_COUNTRIES.has(String(properties.adm0_a3))) continue;
    const { name, min_zoom, pop_max } = properties;
    const [x, y] = geometry.coordinates;
    out.push({
      type: "Feature",
      properties: { kind: "place", name, min_zoom, population: pop_max },
      geometry: { type: "Point", coordinates: [round(x), round(y)] },
    });
  }
  return out;
}

function read(directory: string, name: string): Feature[] {
  return JSON.parse(readFileSync(join(directory, `${name}.geojson`), "utf8")).features;
}

function main([directory, output]: string[]) {
  if (!directory || !output) {
    console.error("usage: node scripts/basemap.ts <natural-earth-directory> <output.json>");
    process.exit(2);
  }
  const states = read(directory, "ne_50m_admin_1_states_provinces_lines").filter(
    (feature) => feature.properties.ADM0_A3 === "USA",
  );
  const features = [
    ...clipPolygons(read(directory, "ne_50m_land"), "land"),
    ...clipPolygons(read(directory, "ne_50m_lakes"), "lake"),
    ...keepLines(read(directory, "ne_50m_admin_0_boundary_lines_land"), "country"),
    ...keepLines(states, "state"),
    ...places(read(directory, "ne_10m_populated_places_simple")),
  ];
  const collection = {
    type: "FeatureCollection",
    // Natural Earth is in the public domain: https://www.naturalearthdata.com/about/terms-of-use/
    attribution: "Natural Earth 5.1.2, 1:50m and 1:10m populated places",
    features,
  };
  writeFileSync(output, `${JSON.stringify(collection)}\n`);
  console.log(`${output}: ${features.length} features`);
}

if (import.meta.main) main(process.argv.slice(2));
