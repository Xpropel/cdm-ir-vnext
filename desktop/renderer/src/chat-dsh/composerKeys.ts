export function isImeComposing(event: {
  nativeEvent?: { isComposing?: boolean };
  isComposing?: boolean;
  keyCode?: number;
}): boolean {
  return Boolean(event.nativeEvent?.isComposing || event.isComposing || event.keyCode === 229);
}

export function shouldSendOnEnter(event: {
  key: string;
  shiftKey: boolean;
  nativeEvent?: { isComposing?: boolean };
  isComposing?: boolean;
  keyCode?: number;
}): boolean {
  if (isImeComposing(event)) return false;
  return event.key === "Enter" && !event.shiftKey;
}
