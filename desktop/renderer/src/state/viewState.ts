import type { RenderKind, SheetDefaultKind } from "../api/bridge";

type RegionLike = { region_id: string };

export const MAX_DISPLAY_PANES = 4;
export const PRIMARY_PANE_ID = "pane-1";

export type PaneGridLayout = "single" | "split-2" | "grid-2x2";

export function createPaneId(existingIds: readonly string[]): string {
  const used = new Set(existingIds);
  let n = 1;
  while (used.has(`pane-${n}`)) n += 1;
  return `pane-${n}`;
}

export function paneGridLayout(count: number): PaneGridLayout {
  if (count <= 1) return "single";
  if (count === 2) return "split-2";
  return "grid-2x2";
}

export function canSplitPanes(count: number): boolean {
  return count < MAX_DISPLAY_PANES;
}

export function canClosePane(count: number): boolean {
  return count > 1;
}

export function neighborPaneId(ids: readonly string[], closingId: string): string {
  const remaining = ids.filter((id) => id !== closingId);
  return lowestPaneId(remaining) ?? closingId;
}

export function paneOrdinal(id: string): number {
  const match = id.match(/(\d+)\s*$/);
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER;
}

export function lowestPaneId(ids: readonly string[]): string | undefined {
  if (!ids.length) return undefined;
  return [...ids].sort((a, b) => paneOrdinal(a) - paneOrdinal(b) || a.localeCompare(b))[0];
}

export type DisplayLayoutPreset = 1 | 2 | 4;

export function layoutPresetFromCount(count: number): DisplayLayoutPreset | 3 {
  if (count >= 4) return 4;
  if (count === 3) return 3;
  if (count === 2) return 2;
  return 1;
}

export function defaultSheetView(
  defaultKind: SheetDefaultKind,
  defaultRegionId: string | null,
): { kind: RenderKind; regionId: string | null } {
  const kind: RenderKind = defaultKind === "working_set" ? "working_set" : "sheet";
  return {
    kind,
    regionId: kind === "working_set" ? defaultRegionId : null,
  };
}

export function bootstrapSheetView(
  defaultKind: SheetDefaultKind,
  defaultRegionId: string | null,
  lastRegionId: string | null,
  regions: RegionLike[],
  restoreLastRegion = true,
): { kind: RenderKind; regionId: string | null } {
  if (restoreLastRegion && lastRegionId && regions.some((item) => item.region_id === lastRegionId)) {
    return { kind: "working_set", regionId: lastRegionId };
  }
  return defaultSheetView(defaultKind, defaultRegionId);
}

/** A stored session region that is not one of the sheet's working sets opens the full sheet. */
export function restoredSessionView(
  regionId: string | null,
  regions: readonly RegionLike[],
): { kind: RenderKind; regionId: string | null } {
  if (regionId && regions.some((item) => item.region_id === regionId)) {
    return { kind: "working_set", regionId };
  }
  return { kind: "sheet", regionId: null };
}

/** Region a new chat session remembers: a working set only, never a full-sheet stand-in. */
export function sessionRegionId(kind: RenderKind, regionId: string | null): string | null {
  return kind === "working_set" && regionId ? regionId : null;
}
