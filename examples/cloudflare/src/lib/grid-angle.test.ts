import { describe, expect, it } from "vitest";
import cells from "./grid-cells.json" with { type: "json" };
import { gridBearing, regionAt } from "./grid-angle.ts";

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

  it("turns the Portland cell about 16 degrees west of north", () => {
    const cell = cells.find(({ gridId }) => gridId === "CN_0383_0324")!;
    const [lon, lat] = cell.center as [number, number];
    expect(gridBearing(regionAt(lon, lat)!, lon, lat)).toBeCloseTo(-16.08, 1);
  });
});

describe("regionAt", () => {
  it("finds no region in the open ocean", () => {
    expect(regionAt(-140, 35)).toBeNull();
  });

  it("finds Alaska on both sides of the antimeridian", () => {
    expect(regionAt(178, 52)?.prefix).toBe("AK");
    expect(regionAt(-178 + 360, 52)?.prefix).toBe("AK");
  });
});
