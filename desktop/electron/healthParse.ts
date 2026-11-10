export function parseBridgeHealth(text: string): boolean {
  try {
    const payload = JSON.parse(text) as {
      result?: { version?: string; python?: string };
      version?: string;
      python?: string;
    };
    const result = payload.result ?? payload;
    const parts = String(result.version || "")
      .split(".")
      .map((part) => parseInt(part, 10) || 0);
    if (parts[0] < 1 || (parts[0] === 1 && (parts[1] ?? 0) < 3)) return false;
    if (result.python === "mock") return false;
    return true;
  } catch {
    return false;
  }
}

export function parseHostDescribe(text: string): boolean {
  try {
    const payload = JSON.parse(text) as { result?: { ok?: boolean }; ok?: boolean };
    const result = payload.result ?? payload;
    return Boolean(result && result.ok === true);
  } catch {
    return false;
  }
}
