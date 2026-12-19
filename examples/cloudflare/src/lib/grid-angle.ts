// The angle between the grid and north on this map.
//
// Each grid region has its own Albers equal-area conic projection, in which
// the cells are squares with edges along the projection's x and y axes.
// This map is Web Mercator with north up. In Albers, a meridian turns from
// the y axis by n × (longitude − central meridian), where n is the cone
// constant, so the grid looks turned by an angle that grows with the
// distance from the region's central meridian.
//
// The formulas are those of the ellipsoidal Albers projection in
// J. P. Snyder, Map Projections: A Working Manual (USGS, 1987), pages 101-102.
// The tests compare the result with the corners of real cells (grid-cells.json).

import { formatAngle } from "./format.ts";
import regions from "./regions.json" with { type: "json" };

export type Region = (typeof regions)[number];

const radians = (degrees: number) => (degrees * Math.PI) / 180;
const degrees = (radians: number) => (radians * 180) / Math.PI;

/** Longitude minus the central meridian, from -180 to 180 degrees. */
function fromCentralMeridian(longitude: number, centralMeridian: number): number {
  return ((((longitude - centralMeridian + 180) % 360) + 360) % 360) - 180;
}

/** The region whose cell centers have bounds that hold the point, or null. */
export function regionAt(longitude: number, latitude: number): Region | null {
  const lon = fromCentralMeridian(longitude, 0);
  // Half a degree of margin keeps a coast in its region when the center is at sea.
  const margin = 0.5;
  return (
    regions.find((region) =>
      region.bounds.some(
        ([west, south, east, north]) =>
          lon >= west! - margin &&
          lon <= east! + margin &&
          latitude >= south! - margin &&
          latitude <= north! + margin,
      ),
    ) ?? null
  );
}

/**
 * The map bearing, in degrees clockwise from north, at which the region's
 * grid is upright at the point: the angle between north and the grid on this
 * Web Mercator map, not the azimuth on the ellipsoid. North of the equator it
 * is negative west of the central meridian; in American Samoa, south of the
 * equator, the cone opens the other way, and the sign is reversed.
 */
export function gridBearing(region: Region, longitude: number, latitude: number): number {
  const flattening = 1 / region.inverseFlattening;
  const e2 = 2 * flattening - flattening ** 2;
  const e = Math.sqrt(e2);
  const m = (phi: number) => Math.cos(phi) / Math.sqrt(1 - e2 * Math.sin(phi) ** 2);
  const q = (phi: number) => {
    const s = Math.sin(phi);
    return (1 - e2) * (s / (1 - e2 * s * s) - Math.log((1 - e * s) / (1 + e * s)) / (2 * e));
  };

  const [phi1, phi2] = region.standardParallels.map(radians) as [number, number];
  const n = (m(phi1) ** 2 - m(phi2) ** 2) / (q(phi2) - q(phi1));
  const c = m(phi1) ** 2 + n * q(phi1);
  const phi = radians(latitude);

  // The y axis turns from the meridian by the convergence n × Δλ in the plane.
  const convergence = n * radians(fromCentralMeridian(longitude, region.centralMeridian));
  // Albers keeps area, so the scale along the meridian is 1 / k, where k is the
  // scale along the parallel. The ratio of the two turns the plane's angle into
  // the angle on the ellipsoid.
  const k = Math.sqrt(c - n * q(phi)) / m(phi);
  // Web Mercator draws the ellipsoid's latitude as if on a sphere, which
  // scales north-south distances by (1 - e²) / (1 - e² sin² φ) relative to east-west.
  const mercator = (1 - e2) / (1 - e2 * Math.sin(phi) ** 2);
  return degrees(Math.atan((Math.tan(convergence) / k ** 2) * mercator));
}

// Below this angle, the grid counts as upright, as far as the page shows
// angles (to a tenth of a degree).
export const UPRIGHT_TOLERANCE = 0.05;

/** An angle in degrees, turned into the range from -180 to 180. */
export function turn(degrees: number): number {
  return ((((degrees + 180) % 360) + 360) % 360) - 180;
}

/**
 * The bearing that makes the grid upright at the point, 0 where north up
 * already does, or null where no region is; and the sentence that the page
 * shows for a map at the bearing, with the grid's angle on the screen.
 */
export function describeGridAngle(
  longitude: number,
  latitude: number,
  bearing: number,
): { target: number | null; text: string } {
  const region = regionAt(longitude, latitude);
  if (region === null)
    return { target: null, text: "No grid region is at the center of the view." };
  const grid = gridBearing(region, longitude, latitude);
  const target = Math.abs(grid) < UPRIGHT_TOLERANCE ? 0 : grid;
  const angle = turn(target - bearing);
  const where = `At the center of the view (${region.name}), the grid`;
  if (Math.abs(angle) < UPRIGHT_TOLERANCE) {
    return { target, text: `${where} is upright on the screen.` };
  }
  const direction = angle < 0 ? "counterclockwise" : "clockwise";
  return {
    target,
    text: `${where} is turned ${formatAngle(Math.abs(angle))} ${direction} on the screen.`,
  };
}
