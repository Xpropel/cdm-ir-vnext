/**
 * Classifies a `cdm-interactor-pick` message from the 3D viewer iframe.
 *
 * The viewer reuses one channel for three situations: a real pick (non-empty
 * `scene_object_id`), an empty marquee, and a click on empty canvas. The empty
 * cases arrive with a blank `scene_object_id` and mean "the viewer cleared its
 * selection" — the host must clear too, or its pick chip and the ui/state
 * snapshot keep advertising an object the user already deselected.
 *
 * A message without the `scene_object_id` key at all is not something our
 * viewer sends; treat it as foreign and ignore it rather than wiping a live
 * selection on a malformed payload.
 */

export type ScenePickMessage =
  | {
      kind: "pick";
      payload: {
        scene_object_id: string;
        solid_id?: string;
        building_object_ids?: string[];
      };
    }
  | { kind: "clear" }
  | { kind: "ignore" };

export function classifyScenePickMessage(data: unknown): ScenePickMessage {
  if (!data || typeof data !== "object") return { kind: "ignore" };
  const record = data as Record<string, unknown>;
  if (!("scene_object_id" in record)) return { kind: "ignore" };
  const sceneObjectId = record.scene_object_id;
  if (typeof sceneObjectId !== "string") return { kind: "ignore" };
  if (!sceneObjectId.trim()) return { kind: "clear" };
  return {
    kind: "pick",
    payload: {
      scene_object_id: sceneObjectId,
      solid_id: typeof record.solid_id === "string" ? record.solid_id : undefined,
      building_object_ids: Array.isArray(record.building_object_ids)
        ? record.building_object_ids.filter(
            (item): item is string => typeof item === "string",
          )
        : undefined,
    },
  };
}
