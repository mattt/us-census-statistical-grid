import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { FONT } from "../src/lib/style.ts";
import { clipRing } from "./basemap.ts";

type Feature = { properties: { kind: string; name?: string } };
const basemap: { features: Feature[] } = JSON.parse(
  readFileSync(new URL("../public/basemap.json", import.meta.url), "utf8"),
);

describe("clipRing", () => {
  it("cuts a ring at the edges of a box", () => {
    const ring: [number, number][] = [
      [-2, -2],
      [2, -2],
      [2, 2],
      [-2, 2],
      [-2, -2],
    ];
    expect(clipRing(ring, [0, 0, 5, 5])).toEqual([
      [0, 0],
      [2, 0],
      [2, 2],
      [0, 2],
      [0, 0],
    ]);
    expect(clipRing(ring, [10, 10, 20, 20])).toEqual([]);
  });
});

describe("public/basemap.json", () => {
  it("has a glyph range in public/fonts for every character of every place name", () => {
    const places = basemap.features.filter((feature) => feature.properties.kind === "place");
    expect(places.length).toBeGreaterThan(700);
    const ranges = new Set<number>();
    for (const { properties } of places) {
      for (const character of properties.name ?? "")
        ranges.add(Math.floor(character.codePointAt(0)! / 256));
    }
    for (const range of ranges) {
      const file = `../public/fonts/${FONT}/${range * 256}-${range * 256 + 255}.pbf`;
      expect(existsSync(new URL(file, import.meta.url)), file).toBe(true);
    }
  });
});
