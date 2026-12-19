import type { IControl } from "maplibre-gl";
import { COLORS } from "../lib/style.ts";

// A square of 3 by 3 cells, turned 16 degrees, as the grid looks at Portland.
const ICON = `<svg class="maplibregl-ctrl-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
  <g transform="rotate(-16 12 12)" fill="none" stroke="currentColor" stroke-width="1.75">
    <rect x="5.5" y="5.5" width="13" height="13" />
    <path d="M9.83 5.5v13M14.17 5.5v13M5.5 9.83h13M5.5 14.17h13" />
  </g>
</svg>`;

const LABEL = "Turn the map so the grid is upright";

/**
 * A map control with one toggle button, in MapLibre's control style. The map
 * script sets its pressed and disabled states and handles its clicks.
 */
export class GridControl implements IControl {
  readonly button = document.createElement("button");
  readonly #container = document.createElement("div");

  constructor() {
    this.#container.className = "maplibregl-ctrl maplibregl-ctrl-group";
    this.button.type = "button";
    this.button.title = LABEL;
    this.button.setAttribute("aria-label", LABEL);
    this.button.innerHTML = ICON;
    this.#container.append(this.button);
    this.show(false, true);
  }

  /** Shows the state. A pressed button is filled, unless it is disabled. */
  show(pressed: boolean, disabled: boolean) {
    this.button.setAttribute("aria-pressed", String(pressed));
    this.button.disabled = disabled;
    const filled = pressed && !disabled;
    this.button.style.color = filled ? COLORS.controlPressedIcon : COLORS.controlIcon;
    this.button.style.backgroundColor = filled ? COLORS.controlPressed : "";
  }

  onAdd(): HTMLElement {
    return this.#container;
  }

  onRemove() {
    this.#container.remove();
  }
}
