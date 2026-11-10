export const STICK_TO_BOTTOM_PX = 80;

export function distanceFromBottom(el: { scrollHeight: number; scrollTop: number; clientHeight: number }): number {
  return el.scrollHeight - el.scrollTop - el.clientHeight;
}

export function shouldFollowScroll(pinned: boolean): boolean {
  return pinned;
}

export function pinFromDistance(distance: number, threshold = STICK_TO_BOTTOM_PX): boolean {
  return distance <= threshold;
}
