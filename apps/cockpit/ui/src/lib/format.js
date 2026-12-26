export function relativeTime(value) {
  if (!value) return "—";
  const then = new Date(String(value).replace("Z", "+00:00"));
  if (Number.isNaN(then.getTime())) return "—";
  const seconds = (Date.now() - then.getTime()) / 1000;
  const future = seconds < 0;
  const abs = Math.abs(seconds);
  let text;
  if (abs < 45) return "just now";
  else if (abs < 3600) text = `${Math.floor(abs / 60)}m`;
  else if (abs < 86400) text = `${Math.floor(abs / 3600)}h`;
  else if (abs < 86400 * 30) text = `${Math.floor(abs / 86400)}d`;
  else if (abs < 86400 * 365) text = `${Math.floor(abs / (86400 * 30))}mo`;
  else text = `${(abs / (86400 * 365)).toFixed(1)}y`;
  return future ? `in ${text}` : `${text} ago`;
}

export function clock(value) {
  if (!value) return "—";
  const date = new Date(String(value).replace("Z", "+00:00"));
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function bytes(value) {
  let number = Number(value || 0);
  for (const unit of ["B", "KB", "MB", "GB", "TB"]) {
    if (number < 1024 || unit === "TB") {
      return unit === "B" ? `${number.toFixed(0)} ${unit}` : `${number.toFixed(1)} ${unit}`;
    }
    number /= 1024;
  }
  return `${number.toFixed(1)} TB`;
}

export function shortId(value, length = 8) {
  const text = String(value || "");
  return text.length > length ? text.slice(0, length) + "…" : text;
}

export function truncate(value, limit = 60) {
  const text = String(value ?? "").replace(/\s+/g, " ");
  return text.length > limit ? text.slice(0, limit - 1) + "…" : text;
}

export function stripMarkup(value) {
  return String(value || "").replace(/\[[^\]]*\]/g, "");
}

export function kindColor(kind) {
  switch (String(kind || "").toLowerCase()) {
    case "domain": return "var(--silk)";
    case "host": return "var(--ice)";
    case "ip": return "var(--mint)";
    case "netblock": return "var(--mint)";
    case "asn": return "var(--amber)";
    case "company":
    case "org": return "var(--sand)";
    case "email":
    case "phone":
    case "name":
    case "username":
    case "person": return "var(--rose)";
    case "profile_url": return "var(--rose)";
    case "address":
    case "location": return "var(--sand)";
    case "port": return "var(--ice)";
    case "vulnerability": return "var(--crit)";
    case "image":
    case "artifact": return "var(--ink-faint)";
    case "run": return "var(--silk)";
    default: return "var(--ink-faint)";
  }
}

export function statusTone(status) {
  const text = String(status || "").toLowerCase();
  if (["completed", "ok", "healthy", "confirmed", "reviewed", "verified"].includes(text)) return "good";
  if (["running", "planned", "pending", "partial"].includes(text)) return "warn";
  if (["failed", "completed_with_errors", "interrupted", "unreadable", "error"].includes(text)) return "crit";
  return "";
}

export function titleCase(value) {
  return String(value || "")
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function dossierSections(doc) {
  if (!doc || typeof doc !== "object") return [];
  const skip = new Set(["version", "target", "facts", "runs", "created_at", "updated_at", "notes"]);
  const sections = [];
  for (const [key, value] of Object.entries(doc)) {
    if (skip.has(key)) continue;
    if (Array.isArray(value)) {
      sections.push({
        title: titleCase(key),
        rows: value.map((item, index) => ({
          label: String(index + 1),
          value: typeof item === "object" ? JSON.stringify(item, null, 2) : String(item),
          note: "",
        })),
      });
    } else if (value && typeof value === "object") {
      sections.push({
        title: titleCase(key),
        rows: Object.entries(value).map(([label, item]) => {
          if (item && typeof item === "object" && !Array.isArray(item)) {
            if ("value" in item || "source" in item) {
              return {
                label: titleCase(label),
                value: String(item.value ?? ""),
                note: String(item.source ?? ""),
              };
            }
            return { label: titleCase(label), value: JSON.stringify(item, null, 2), note: "" };
          }
          return {
            label: titleCase(label),
            value: Array.isArray(item) ? item.join(", ") : String(item ?? ""),
            note: "",
          };
        }),
      });
    } else {
      sections.push({ title: titleCase(key), rows: [{ label: "", value: String(value ?? ""), note: "" }] });
    }
  }
  return sections;
}

export function factGroups(dossier) {
  const facts = dossier?.facts;
  if (!facts || typeof facts !== "object") return [];
  return Object.entries(facts).map(([kind, items]) => ({
    kind,
    items: Array.isArray(items) ? items : [],
  })).filter((group) => group.items.length);
}
