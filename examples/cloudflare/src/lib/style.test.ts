import {
  Color,
  expression,
  validateStyleMin,
  type StylePropertySpecification,
} from "@maplibre/maplibre-gl-style-spec";
import { describe, expect, it } from "vitest";
import {
  blockSizeAt,
  buildStyle,
  CLASSES,
  COLORS,
  featureAtZoom,
  FILL_COLOR,
  GROUP_QUARTERS_ONLY,
  selectedFilter,
} from "./style.ts";

// The parts of the style specification's fill-color property that parsing reads.
const FILL_COLOR_SPEC: StylePropertySpecification = {
  type: "color",
  "property-type": "data-driven",
  expression: { interpolated: true, parameters: ["zoom", "feature"] },
  transition: true,
  overridable: false,
};

function fillColor(properties: Record<string, number>, paint: unknown = FILL_COLOR): string {
  const parsed = expression.createExpression(paint, "fill-color", FILL_COLOR_SPEC);
  if (parsed.result !== "success") throw new Error(JSON.stringify(parsed.value));
  const value = parsed.value.evaluate({ zoom: 9 }, { type: "Polygon", properties }) as Color;
  return value.toString();
}

const color = (hex: string) => Color.parse(hex)!.toString();

describe("buildStyle", () => {
  it("is a valid MapLibre style", () => {
    const style = buildStyle("https://example.com/", "https://example.org/grid.pmtiles");
    expect(validateStyleMin(style)).toEqual([]);
    expect(style.sources["grid"]).toMatchObject({
      url: "pmtiles://https://example.org/grid.pmtiles",
    });
    expect(style.sources["basemap"]).toMatchObject({ data: "https://example.com/basemap.json" });
    expect(style.glyphs).toBe("https://example.com/fonts/{fontstack}/{range}.pbf");
  });
});

describe("the grid layer", () => {
  it("colors each class from its lower bound, as the legend says", () => {
    const style = buildStyle("https://example.com/", "https://example.org/grid.pmtiles");
    const grid = style.layers.find((layer) => layer.id === "grid");
    const paint = grid?.type === "fill" ? grid.paint?.["fill-color"] : undefined;
    // fillColor() would use FILL_COLOR in place of a missing paint value.
    expect(paint).toBeDefined();
    for (const [i, { min, color: hex }] of CLASSES.entries()) {
      expect(fillColor({ housing_unit_addresses: min || 1, block_size: 1 }, paint)).toBe(
        color(hex),
      );
      if (i > 0) {
        const below = { housing_unit_addresses: min - 0.5, block_size: 1 };
        expect(fillColor(below, paint)).toBe(color(CLASSES[i - 1]!.color));
      }
    }
    expect(fillColor({ housing_unit_addresses: 0, block_size: 1 }, paint)).toBe(
      color(GROUP_QUARTERS_ONLY.color),
    );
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

describe("blockSizeAt", () => {
  it("follows the archive's zoom levels", () => {
    expect(blockSizeAt(12)).toBe(1);
    expect(blockSizeAt(9)).toBe(1);
    expect(blockSizeAt(8.99)).toBe(2);
    expect(blockSizeAt(8)).toBe(2);
    expect(blockSizeAt(7.5)).toBe(4);
    expect(blockSizeAt(0)).toBe(512);
  });
});

describe("featureAtZoom", () => {
  it("skips a parent tile's block that shares the grid ID", () => {
    const block = { properties: { grid_id: "CN_0383_0323", block_size: 2 } };
    const cell = { properties: { grid_id: "CN_0383_0323", block_size: 1 } };
    expect(featureAtZoom([block, cell], 9.5)).toBe(cell);
    expect(featureAtZoom([block], 9.5)).toBeUndefined();
    expect(featureAtZoom([cell, block], 8.5)).toBe(block);
  });
});

describe("selectedFilter", () => {
  it("matches one grid ID at one block size, or nothing", () => {
    expect(selectedFilter("CN_0383_0323", 2)).toEqual([
      "all",
      ["==", ["get", "grid_id"], "CN_0383_0323"],
      ["==", ["get", "block_size"], 2],
    ]);
    expect(selectedFilter(null)).toEqual([
      "all",
      ["==", ["get", "grid_id"], ""],
      ["==", ["get", "block_size"], 0],
    ]);
  });
});

/** The WCAG 2 contrast ratio of two sRGB colors in #rrggbb form. */
function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r, g, b] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    }) as [number, number, number];
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (high + 0.05) / (low + 0.05);
}

describe("colors", () => {
  it("have a contrast of at least 3:1 with the land and the water", () => {
    for (const { color } of [...CLASSES, GROUP_QUARTERS_ONLY]) {
      expect(contrast(color, COLORS.land), color).toBeGreaterThanOrEqual(3);
      expect(contrast(color, COLORS.water), color).toBeGreaterThanOrEqual(3);
    }
  });

  it("give the grid control's icon a contrast of at least 3:1, also when pressed", () => {
    expect(contrast(COLORS.controlIcon, COLORS.controlBackground)).toBeGreaterThanOrEqual(3);
    expect(contrast(COLORS.controlPressedIcon, COLORS.controlPressed)).toBeGreaterThanOrEqual(3);
    // The filled button against the rest of the control.
    expect(contrast(COLORS.controlPressed, COLORS.controlBackground)).toBeGreaterThanOrEqual(3);
  });

  it("measures contrast as WCAG 2 does", () => {
    expect(contrast("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrast("#2e6f8e", COLORS.land)).toBeCloseTo(3.26, 2);
  });
});
