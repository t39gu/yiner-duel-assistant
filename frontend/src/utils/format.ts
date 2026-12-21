export function formatLocalTime(iso?: string | null): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatSourceLabel(source: string): string {
  if (source === "dashen_adb") return "网易大神";
  if (source === "live_screen") return "个人实时识别";
  return source;
}
