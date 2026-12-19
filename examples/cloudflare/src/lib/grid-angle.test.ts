import { describe, expect, it } from "vitest";
import cells from "./grid-cells.json" with { type: "json" };
import { describeGridAngle, gridBearing, regionAt } from "./grid-angle.ts";

/**
 * The bearing of a cell's west edge, from its south end to its north end, as
 * Web Mercator draws it: x is the longitude and y is asinh(tan(latitude)).
 * The corners come from PROJ, through DuckDB (scripts/regions.py).
 */
type Edge = [[number, number], [number, number]];

function edgeBearing([[lon1, lat1], [lon2, lat2]]: Edge): number {
  const y = (lat: number) => Math.asinh(Math.tan((lat * Math.PI) / 180));
  const dx = ((lon2 - lon1 + 540) % 360) - 180;
  const dy = ((y(lat2) - y(lat1)) * 180) / Math.PI;
  return (Math.atan2(dx, dy) * 180) / Math.PI;
}

describe("gridBearing", () => {
  it.each(cells)("matches the west edge of $gridId", ({ gridId, center, westEdge }) => {
    const region = regionAt(center[0]!, center[1]!);
    expect(region?.prefix).toBe(gridId.slice(0, 2));
    // At the middle of the edge, because the angle changes across a cell.
    const edge = westEdge as Edge;
    const [[lon1, lat1], [lon2, lat2]] = edge;
    const bearing = gridBearing(region!, (lon1 + lon2) / 2, (lat1 + lat2) / 2);
    expect(Math.abs(bearing - edgeBearing(edge))).toBeLessThan(0.001);
  });

  it("turns the grid 16.03 degrees counterclockwise at Portland", () => {
    // The page's view of Portland, #10/45.52/-122.68. As an azimuth on the
    // ellipsoid, CN_0383_0324's west edge runs 16.09 degrees west of north
    // (pyproj's Geod on GRS 1980, from its corners in grid-cells.json); on this
    // Web Mercator map, which the function gives, the angle is 16.03 degrees.
    expect(gridBearing(regionAt(-122.68, 45.52)!, -122.68, 45.52)).toBeCloseTo(-16.033, 3);
  });

  it("is positive west of the central meridian in American Samoa", () => {
    const region = regionAt(-170.7, -14.3)!;
    expect(region.prefix).toBe("AS");
    expect(gridBearing(region, region.centralMeridian - 1, -14.3)).toBeGreaterThan(0);
  });
});

describe("describeGridAngle", () => {
  it("gives the sentence that the page shows", () => {
    expect(describeGridAngle(-122.68, 45.52)).toEqual({
      target: expect.closeTo(-16.033, 3),
      text: "At the center of the view (Contiguous United States), the grid is turned 16° counterclockwise from north on this map.",
    });
    expect(describeGridAngle(-71.06, 42.36).text).toMatch(/turned 15\.\d° clockwise/);
  });

  it("has no target where north up is upright or no region is", () => {
    expect(describeGridAngle(-96.05, 40)).toEqual({
      target: null,
      text: "At the center of the view (Contiguous United States), the grid is upright on this north-up map.",
    });
    expect(describeGridAngle(-140, 35)).toEqual({
      target: null,
      text: "No grid region is at the center of the view.",
    });
  });
});

describe("regionAt", () => {
  it("finds no region in the open ocean", () => {
    expect(regionAt(-140, 35)).toBeNull();
  });

  it("keeps a point within half a degree of a region's cell centers in it", () => {
    // The westernmost cell center in the contiguous United States is at -124.853151.
    expect(regionAt(-125.2, 40)?.prefix).toBe("CN");
    expect(regionAt(-125.4, 40)).toBeNull();
  });

  it("finds Alaska on both sides of the antimeridian", () => {
    expect(regionAt(178, 52)?.prefix).toBe("AK");
    expect(regionAt(-178 + 360, 52)?.prefix).toBe("AK");
  });
});
