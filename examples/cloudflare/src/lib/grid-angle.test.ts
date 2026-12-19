import { describe, expect, it } from "vitest";
import cells from "./grid-cells.json" with { type: "json" };
import { describeGridAngle, gridBearing, regionAt, turn } from "./grid-angle.ts";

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
    // The page's view of Portland, #10/45.52/-122.68, in CN_0384_0324. As an
    // azimuth on the ellipsoid, the west edge of the cell beside it,
    // CN_0383_0324, runs 16.09 degrees west of north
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
  const where = "At the center of the view (Contiguous United States), the grid";

  it("gives the grid's angle on the screen for the map's bearing", () => {
    expect(describeGridAngle(-122.68, 45.52, 0)).toEqual({
      target: expect.closeTo(-16.033, 3),
      text: `${where} is turned 16° counterclockwise on the screen.`,
    });
    expect(describeGridAngle(-122.68, 45.52, -16.033).text).toBe(
      `${where} is upright on the screen.`,
    );
    expect(describeGridAngle(-71.06, 42.36, 0).text).toMatch(/turned 15\.\d° clockwise/);
  });

  it("does not call a turned map north up where the grid runs north", () => {
    expect(describeGridAngle(-96.05, 40, 0)).toEqual({
      target: 0,
      text: `${where} is upright on the screen.`,
    });
    expect(describeGridAngle(-96.05, 40, 45).text).toBe(
      `${where} is turned 45° counterclockwise on the screen.`,
    );
    expect(describeGridAngle(-96.05, 40, -170).text).toBe(
      `${where} is turned 170° clockwise on the screen.`,
    );
  });

  it("has no target where no region is", () => {
    expect(describeGridAngle(-140, 35, 0)).toEqual({
      target: null,
      text: "No grid region is at the center of the view.",
    });
  });
});

describe("turn", () => {
  it("keeps angles from -180 to 180 degrees", () => {
    expect(turn(190)).toBe(-170);
    expect(turn(-190)).toBe(170);
    expect(turn(45)).toBe(45);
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
