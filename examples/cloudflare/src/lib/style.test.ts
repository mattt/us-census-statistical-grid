import {
  Color,
  expression,
  validateStyleMin,
  type StylePropertySpecification,
} from "@maplibre/maplibre-gl-style-spec";
import { describe, expect, it } from "vitest";
import { buildStyle, CLASSES, FILL_COLOR, GROUP_QUARTERS_ONLY, selectedFilter } from "./style.ts";

// The parts of the style specification's fill-color property that parsing reads.
const FILL_COLOR_SPEC: StylePropertySpecification = {
  type: "color",
  "property-type": "data-driven",
  expression: { interpolated: true, parameters: ["zoom", "feature"] },
  transition: true,
  overridable: false,
};

function fillColor(properties: Record<string, number>): string {
  const parsed = expression.createExpression(FILL_COLOR, "fill-color", FILL_COLOR_SPEC);
  if (parsed.result !== "success") throw new Error(JSON.stringify(parsed.value));
  const value = parsed.value.evaluate({ zoom: 9 }, { type: "Polygon", properties }) as Color;
  return value.toString();
}

const color = (hex: string) => Color.parse(hex)!.toString();

describe("buildStyle", () => {
  it("is a valid MapLibre style", () => {
    const style = buildStyle(
      "https://example.com/grid.pmtiles",
      "https://example.com/basemap.json",
    );
    expect(validateStyleMin(style)).toEqual([]);
    expect(style.sources["grid"]).toMatchObject({
      url: "pmtiles://https://example.com/grid.pmtiles",
    });
  });
});

describe("FILL_COLOR", () => {
  it("colors a cell by its count", () => {
    expect(fillColor({ housing_unit_addresses: 9, block_size: 1 })).toBe(color(CLASSES[0].color));
    expect(fillColor({ housing_unit_addresses: 10, block_size: 1 })).toBe(color(CLASSES[1].color));
    expect(fillColor({ housing_unit_addresses: 10_057, block_size: 1 })).toBe(
      color(CLASSES[6].color),
    );
  });

  it("colors a block by its count per cell", () => {
    // 4 by 4 cells with 160 addresses average 10 per cell.
    expect(fillColor({ housing_unit_addresses: 160, block_size: 4 })).toBe(color(CLASSES[1].color));
    expect(fillColor({ housing_unit_addresses: 159, block_size: 4 })).toBe(color(CLASSES[0].color));
  });

  it("shows a cell with only group-quarters addresses apart", () => {
    expect(fillColor({ housing_unit_addresses: 0, block_size: 1 })).toBe(
      color(GROUP_QUARTERS_ONLY.color),
    );
    // A block with a few addresses is in the lowest class, not the gray one.
    expect(fillColor({ housing_unit_addresses: 1, block_size: 512 })).toBe(color(CLASSES[0].color));
  });
});

describe("selectedFilter", () => {
  it("matches one grid ID, or nothing", () => {
    expect(selectedFilter("CN_0383_0324")).toEqual(["==", ["get", "grid_id"], "CN_0383_0324"]);
    expect(selectedFilter(null)).toEqual(["==", ["get", "grid_id"], ""]);
  });
});
