import { useCallback, useEffect, useRef, useState } from "react";
import { useAppApi, useAppInfo, useTheme } from "@kirocrew/app-sdk";
import { Badge, Btn, PageHeader, SegmentedControl, Skeleton } from "@kirocrew/app-sdk/ui";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";
// src/copy.ts
var BANNER = "Cannot reach the Ossuary routes. Last known states are shown with their timestamps.";
var EMPTY_DOCKET = "No claims yet. Ossuary reads this repository and writes down every definition it finds.";
var EMPTY_DOCKET_HINT = "Just enabled? Restart the gateway so the two hooks load. Until they do, writes are not gated.";
var INDEX_REPO = "Index repository";
var INDEXING = "Indexing…";
var INDEX_DONE = (files, recorded) => `Indexed ${recorded} ${recorded === 1 ? "definition" : "definitions"} in ${files} ${files === 1 ? "file" : "files"}.`;
var INDEX_EMPTY = "Nothing to index here. Every definition already has a claim, or none is in a language Ossuary reads.";
var INDEX_FAILED = "Could not read the repository. Set repoPath in data/config.json, then try again.";
var YOLO_LABEL = "Auto-approve on";
var YOLO_TIP = "Auto-approve is on; the Hooks-page recall gate still runs.";
var NEVER_CHECKED = (sha) => `Recorded at ${sha}, no check yet. The next read checks it.`;
var UNRESOLVABLE = (sha) => `Anchor missing at ${sha}. UNVERIFIABLE, not valid.`;
var FILTERS = {
	all: "All",
	review: "Needs review",
	valid: "Valid"
};
var REPO_LABEL = "Repository";
var REPO_DEFAULT = "Configured repository";
var API = "/api/apps/ossuary";
// src/states.ts
var STATES = [
	"VALID",
	"UNVERIFIABLE",
	"STALE",
	"REFUTED",
	"CONTRADICTED",
	"SUPERSEDED",
	"GONE",
	"QUARANTINED"
];
var NEEDS_REVIEW = [
	"STALE",
	"REFUTED",
	"GONE",
	"UNVERIFIABLE",
	"CONTRADICTED"
];
var isState = (s) => typeof s === "string" && STATES.includes(s);
var needsReview = (s) => NEEDS_REVIEW.includes(s);
var qs = (o) => Object.entries(o).filter(([, v]) => v !== void 0 && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
var getRepos = (api) => api.get(`${API}/repos`);
var listClaims = (api, o = {}) => api.get(`${API}/claims?${qs({
	limit: 200,
	scope_paths: o.scope,
	repo: o.repo
})}`);
var countReview = async (api, repo) => (await api.get(`${API}/claims?${qs({
	state: NEEDS_REVIEW.join(","),
	limit: 1,
	repo
})}`)).total;
var getClaim = (api, id) => api.get(`${API}/claims/${encodeURIComponent(id)}`);
var recheck = (api, id) => api.post(`${API}/recheck`, { claim_id: id });
var indexRepo = (api, repo) => api.post(`${API}/index`, repo ? { repo } : {});
var pendingFilter = (api) => api.get(`${API}/pending-filter`);
var hostStatus = (api) => api.get("/api/status");
function reason(e) {
	const err = e;
	let text = err?.message ?? "request failed";
	try {
		const parsed = JSON.parse(err?.body ?? "");
		if (typeof parsed?.error === "string") text = parsed.error;
	} catch {}
	return {
		status: err?.status ?? 0,
		text
	};
}
// src/Chip.tsx
function Chip({ state }) {
	if (!state) return null;
	const known = isState(state);
	return /* @__PURE__ */ jsx("span", {
		className: `oss-chip ${known ? `s-${state.toLowerCase()}` : ""}`,
		children: state
	});
}
// src/format.ts
var short = (sha) => sha ? sha.slice(0, 7) : "";
var hash4 = (h) => h ? `${h.slice(0, 4)}…` : "";
function ago(iso, now = Date.now()) {
	if (!iso) return "";
	const t = Date.parse(iso);
	if (Number.isNaN(t)) return "";
	const s = Math.max(0, Math.round((now - t) / 1e3));
	if (s < 60) return "now";
	if (s < 3600) return `${Math.floor(s / 60)}m ago`;
	if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
	return `${Math.floor(s / 86400)}d ago`;
}
function localTime(iso) {
	if (!iso) return "";
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return "";
	return d.toLocaleString(void 0, {
		month: "short",
		day: "numeric",
		hour: "2-digit",
		minute: "2-digit"
	});
}
function ClaimList({ rows, selectedId, onSelect, onOpen }) {
	const box = useRef(null);
	const items = useRef(/* @__PURE__ */ new Map());
	const byKeyboard = useRef(false);
	const [top, setTop] = useState(0);
	const maxStart = Math.max(0, rows.length - 25);
	const start = Math.min(maxStart, Math.max(0, Math.floor(top / 44)));
	const visible = rows.slice(start, start + 25);
	const index = rows.findIndex((r) => r.claim_id === selectedId);
	useEffect(() => {
		if (byKeyboard.current && selectedId) {
			items.current.get(selectedId)?.focus();
			byKeyboard.current = false;
		}
	}, [selectedId, start]);
	useEffect(() => {
		if (selectedId) items.current.get(selectedId)?.focus();
	}, []);
	const move = (to) => {
		const next = Math.min(rows.length - 1, Math.max(0, to));
		const el = box.current;
		if (!rows[next] || !el) return;
		byKeyboard.current = true;
		onSelect(rows[next].claim_id);
		const rowTop = next * 44;
		if (rowTop < el.scrollTop) el.scrollTop = rowTop;
		else if (rowTop + 44 > el.scrollTop + el.clientHeight) el.scrollTop = rowTop + 44 - el.clientHeight;
	};
	const onKey = (e) => {
		if (e.key === "ArrowDown") e.preventDefault(), move(index < 0 ? 0 : index + 1);
		else if (e.key === "ArrowUp") e.preventDefault(), move(index < 0 ? 0 : index - 1);
		else if (e.key === "Home") e.preventDefault(), move(0);
		else if (e.key === "End") e.preventDefault(), move(rows.length - 1);
		else if ((e.key === "Enter" || e.key === " ") && selectedId) e.preventDefault(), onOpen(selectedId);
	};
	return /* @__PURE__ */ jsx("div", {
		className: "oss-list",
		ref: box,
		onScroll: (e) => setTop(e.currentTarget.scrollTop),
		children: /* @__PURE__ */ jsx("ul", {
			className: "oss-ul",
			role: "listbox",
			"aria-label": "Claims",
			style: {
				height: rows.length * 44,
				position: "relative"
			},
			onKeyDown: onKey,
			children: visible.map((c, i) => {
				const selectedVisible = index >= start && index < start + 25;
				const selected = c.claim_id === selectedId;
				const path = c.paths?.[0] ?? "";
				const age = ago(c.since);
				return /* @__PURE__ */ jsxs("li", {
					ref: (el) => {
						if (el) items.current.set(c.claim_id, el);
						else items.current.delete(c.claim_id);
					},
					className: "oss-row",
					role: "option",
					"aria-selected": selected,
					tabIndex: selected || !selectedVisible && i === 0 ? 0 : -1,
					style: {
						position: "absolute",
						top: (start + i) * 44,
						left: 0,
						right: 0
					},
					onClick: () => (onSelect(c.claim_id), onOpen(c.claim_id)),
					children: [/* @__PURE__ */ jsx(Chip, { state: c.state }), /* @__PURE__ */ jsxs("div", {
						className: "oss-text",
						children: [/* @__PURE__ */ jsx("div", {
							className: "oss-sentence",
							children: c.recorded_text
						}), /* @__PURE__ */ jsxs("div", {
							className: "oss-meta",
							title: c.since ?? void 0,
							children: [
								/* @__PURE__ */ jsx("span", {
									className: "oss-mono",
									children: path
								}),
								path && age ? " · " : "",
								age
							]
						})]
					})]
				}, c.claim_id);
			})
		})
	});
}
// src/ossuary.css?inline
var ossuary_default = "/* Tokens from docs/ui-spec.md section 2, defined once. The shell owns the window, the fonts and the theme:\n   where Crew already defines a value (--bg, --card, --bg-elevated, --border, --text, --muted, --ok, --danger,\n   --accent) its value wins and the hex here is only the fallback. The light set follows the shell's mode,\n   which useTheme() reports as the oss-light class. */\n.oss-root {\n  --oss-bg: var(--bg, #14161A);\n  --oss-surface: var(--card, #1B1E24);\n  --oss-raised: var(--bg-elevated, #22262E);\n  --oss-border: var(--border, #2A2F38);\n  --oss-text: var(--text, #E6E8EB);\n  --oss-muted: var(--muted, #9AA1AC);\n  --oss-dim: #6E7681;\n  --oss-valid: var(--ok, #3FB950);\n  --oss-unverifiable: #D29922;\n  --oss-stale: #DB6D28;\n  --oss-refuted: var(--danger, #F85149);\n  --oss-contradicted: #BC8CFF;\n  --oss-superseded: #8B949E;\n  --oss-gone: #484F58;\n  --oss-quarantined: #30363D;\n  --oss-accent: var(--accent, var(--oss-valid));\n  --oss-hatch: url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='6' height='6'%3E%3Cpath d='M0 6L6 0' stroke='%2330363D' stroke-width='1'/%3E%3C/svg%3E\");\n  --oss-t-chip: 120ms;\n  --oss-t-band: 180ms;\n  --oss-mono: \"SF Mono\", ui-monospace, Menlo, monospace;\n  /* The host SDK PageHeader pads its title 24px, and 16px below a 768px viewport (both measured in the dashboard),\n     so every row and bar inside the app carries the same inset: one gutter, under the title, on both surfaces. */\n  --oss-gutter: 24px;\n}\n\n.oss-root.oss-light {\n  --oss-bg: var(--bg, #FFFFFF);\n  --oss-surface: var(--card, #F6F8FA);\n  --oss-raised: var(--bg-elevated, #EAEEF2);\n  --oss-border: var(--border, #D0D7DE);\n  --oss-text: var(--text, #1F2328);\n  --oss-muted: var(--muted, #59636E);\n  --oss-dim: #818B98;\n  --oss-valid: var(--ok, #1A7F37);\n  --oss-unverifiable: #9A6700;\n  --oss-stale: #BC4C00;\n  --oss-refuted: var(--danger, #CF222E);\n  --oss-contradicted: #8250DF;\n  --oss-superseded: #6E7781;\n  --oss-gone: #8C959F;\n  --oss-quarantined: #D0D7DE;\n  --oss-hatch: url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='6' height='6'%3E%3Cpath d='M0 6L6 0' stroke='%23D0D7DE' stroke-width='1'/%3E%3C/svg%3E\");\n}\n\n/* Reduced motion sets both durations to 0ms. */\n@media (prefers-reduced-motion: reduce) {\n  .oss-root {\n    --oss-t-chip: 0ms;\n    --oss-t-band: 0ms;\n  }\n}\n\n/* The header's gutter narrows at the same breakpoint, so the rows keep starting under the title on a phone. */\n@media (max-width: 767px) {\n  .oss-root {\n    --oss-gutter: 16px;\n  }\n}\n\n.oss-root {\n  display: flex;\n  flex-direction: column;\n  min-height: 0;\n  min-width: 0;\n  height: 100%;\n  background: var(--oss-bg);\n  color: var(--oss-text);\n  font-size: 13px;\n  line-height: 18px;\n  font-variant-numeric: tabular-nums;\n}\n.oss-root *,\n.oss-root *::before,\n.oss-root *::after {\n  box-sizing: border-box;\n}\n.oss-root button:focus-visible,\n.oss-root [tabindex]:focus-visible,\n.oss-row:focus {\n  outline: 2px solid color-mix(in srgb, var(--oss-valid) 60%, transparent);\n  outline-offset: 0;\n}\n.oss-mono {\n  font-family: var(--oss-mono);\n  font-size: 12px;\n  line-height: 16px;\n}\n.oss-meta {\n  font-size: 11px;\n  line-height: 16px;\n  color: var(--oss-muted);\n}\n\n/* The one line of product copy in the panel, under the header and above the filter bar. Dim on purpose: it names\n   the product, it does not compete with the claim list. The 24px inset is the host SDK PageHeader's own horizontal\n   padding, measured in the dashboard at 1300px, so the line starts under the title and not on the panel's edge. */\n.oss-tagline {\n  margin: 2px 0 12px;\n  padding: 0 var(--oss-gutter);\n  font-size: 12px;\n  line-height: 16px;\n  color: var(--oss-dim);\n}\n.oss-sr {\n  position: absolute;\n  width: 1px;\n  height: 1px;\n  overflow: hidden;\n  clip: rect(0 0 0 0);\n  white-space: nowrap;\n}\n.oss-pad {\n  padding: 8px 12px;\n}\n.oss-bar {\n  display: flex;\n  align-items: center;\n  flex-wrap: wrap;\n  gap: 8px;\n  padding: 8px var(--oss-gutter);\n}\n.oss-bar .oss-grow {\n  flex: 1 1 auto;\n  min-width: 0;\n}\n/* The empty Graveyard is a centered block, so its note centers under that block instead of starting at the gutter. */\n.oss-empty-note {\n  margin: 12px auto 0;\n  max-width: 520px;\n  padding: 0 var(--oss-gutter);\n  text-align: center;\n}\n.oss-repo {\n  display: inline-flex;\n  align-items: center;\n  gap: 4px;\n  min-width: 0;\n}\n.oss-repo-select {\n  font-family: var(--oss-mono);\n  font-size: 12px;\n  line-height: 16px;\n  color: var(--oss-text);\n  background: var(--oss-surface);\n  border: 1px solid var(--oss-border);\n  border-radius: 4px;\n  padding: 4px 8px;\n  min-height: 32px;\n  max-width: 240px;\n}\n.oss-root button {\n  min-height: 32px;\n}\n.oss-textbtn {\n  min-height: 32px;\n}\n\n/* State chip: the word first, the tint second. 18% background, 45% border, label in text. */\n.oss-chip {\n  --c: var(--oss-superseded);\n  display: inline-flex;\n  align-items: center;\n  justify-content: center;\n  max-width: 100%;\n  padding: 2px 8px;\n  border: 1px solid color-mix(in srgb, var(--c) 45%, transparent);\n  border-radius: 6px;\n  background: color-mix(in srgb, var(--c) 18%, transparent);\n  color: var(--oss-text);\n  font-size: 10px;\n  line-height: 14px;\n  letter-spacing: 0.04em;\n  text-transform: uppercase;\n  white-space: nowrap;\n  transition: background-color var(--oss-t-chip) ease-out, border-color var(--oss-t-chip) ease-out;\n}\n.oss-chip.s-valid { --c: var(--oss-valid); }\n.oss-chip.s-unverifiable { --c: var(--oss-unverifiable); }\n.oss-chip.s-stale { --c: var(--oss-stale); }\n.oss-chip.s-refuted { --c: var(--oss-refuted); }\n.oss-chip.s-contradicted { --c: var(--oss-contradicted); }\n.oss-chip.s-superseded { --c: var(--oss-superseded); }\n.oss-chip.s-gone { --c: var(--oss-gone); }\n.oss-chip.s-quarantined {\n  --c: var(--oss-quarantined);\n  background-color: transparent;\n  background-image: var(--oss-hatch);\n}\n\n/* The Docket list. Rows are 44px: a sentence line and a meta line. */\n.oss-list {\n  flex: 1 1 auto;\n  min-height: 0;\n  overflow-y: auto;\n  position: relative;\n}\n.oss-row {\n  display: grid;\n  grid-template-columns: 96px minmax(0, 1fr);\n  column-gap: 8px;\n  align-items: center;\n  height: 44px;\n  padding: 0 var(--oss-gutter);\n  border-left: 2px solid transparent;\n  border-bottom: 1px solid var(--oss-border);\n  background: var(--oss-surface);\n  cursor: pointer;\n  list-style: none;\n}\n.oss-row[aria-selected=\"true\"] {\n  background: var(--oss-raised);\n  border-left-color: var(--oss-accent);\n}\n.oss-row .oss-text {\n  min-width: 0;\n}\n.oss-row .oss-sentence {\n  font-size: 14px;\n  line-height: 20px;\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n.oss-row .oss-meta {\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n.oss-skel {\n  height: 44px;\n  margin: 0 0 1px;\n}\n.oss-banner {\n  margin: 8px var(--oss-gutter);\n  padding: 8px 12px;\n  border: 1px solid var(--oss-border);\n  border-left: 2px solid var(--oss-unverifiable);\n  border-radius: 6px;\n  background: var(--oss-surface);\n  display: flex;\n  align-items: center;\n  gap: 8px;\n}\n.oss-banner .oss-grow {\n  flex: 1 1 auto;\n  min-width: 0;\n}\n.oss-filterline {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  padding: 0 var(--oss-gutter) 8px;\n}\n\n/* The Evidence Inspector. Drawn for 380px: every block wraps, nothing scrolls sideways. */\n.oss-inspector {\n  display: flex;\n  flex-direction: column;\n  gap: 12px;\n  min-width: 0;\n  padding: 8px var(--oss-gutter) 16px;\n  overflow-y: auto;\n  overflow-wrap: anywhere;\n}\n.oss-inspector section {\n  min-width: 0;\n}\n.oss-ihead {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n}\n.oss-ihead .oss-grow {\n  flex: 1 1 auto;\n  min-width: 0;\n}\n.oss-claim {\n  font-size: 14px;\n  line-height: 20px;\n}\n.oss-band {\n  display: grid;\n  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);\n  align-items: stretch;\n  transition: grid-template-columns var(--oss-t-band) ease-out;\n}\n.oss-band.one {\n  grid-template-columns: minmax(0, 1fr) 0 0;\n}\n.oss-band.one .oss-drift,\n.oss-band.one .oss-cur {\n  visibility: hidden;\n  padding: 0;\n  border-width: 0;\n}\n.oss-hashcard {\n  min-width: 0;\n  padding: 8px 12px;\n  border: 1px solid var(--oss-border);\n  border-radius: 6px;\n  background: var(--oss-surface);\n}\n.oss-drift {\n  display: flex;\n  align-items: center;\n  justify-content: center;\n  padding: 0 8px;\n  background: var(--oss-refuted);\n  color: var(--oss-bg);\n  font-size: 11px;\n  line-height: 16px;\n  text-transform: uppercase;\n  letter-spacing: 0.04em;\n}\n.oss-label {\n  font-size: 10px;\n  line-height: 14px;\n  letter-spacing: 0.04em;\n  text-transform: uppercase;\n  color: var(--oss-muted);\n}\n.oss-kv {\n  display: grid;\n  grid-template-columns: 72px minmax(0, 1fr);\n  column-gap: 8px;\n  row-gap: 4px;\n  align-items: baseline;\n}\n.oss-check {\n  display: grid;\n  grid-template-columns: 56px 96px minmax(0, 1fr);\n  column-gap: 8px;\n  align-items: center;\n  min-height: 32px;\n  border-bottom: 1px solid var(--oss-border);\n}\n.oss-anchors {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 4px 12px;\n}\n.oss-inline {\n  display: inline-flex;\n  align-items: center;\n  gap: 8px;\n  max-width: 100%;\n}\n.oss-inline .oss-mono {\n  min-width: 0;\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n.oss-absent {\n  color: var(--oss-dim);\n}\n.oss-anchor {\n  display: inline-flex;\n  align-items: baseline;\n  gap: 4px;\n}\n.oss-actions {\n  display: flex;\n  flex-wrap: wrap;\n  align-items: center;\n  gap: 8px;\n}\n\n/* The Graveyard. */\n.oss-page {\n  flex: 1 1 auto;\n  min-height: 0;\n  overflow-y: auto;\n}\n.oss-month {\n  padding: 12px var(--oss-gutter) 4px;\n  font-size: 11px;\n  line-height: 16px;\n  color: var(--oss-muted);\n}\n.oss-grave {\n  display: grid;\n  grid-template-columns: 112px minmax(0, 1fr);\n  column-gap: 12px;\n  align-items: start;\n  min-height: 44px;\n  padding: 8px var(--oss-gutter);\n  border-left: 2px solid transparent;\n  border-bottom: 1px solid var(--oss-border);\n  background: var(--oss-surface);\n  cursor: pointer;\n  list-style: none;\n}\n.oss-grave[aria-selected=\"true\"] {\n  background: var(--oss-raised);\n  border-left-color: var(--oss-accent);\n}\n.oss-grave .oss-text {\n  min-width: 0;\n  overflow-wrap: anywhere;\n}\n.oss-ul {\n  margin: 0;\n  padding: 0;\n}\n\n@media (prefers-reduced-motion: reduce) {\n  .oss-chip,\n  .oss-band {\n    transition-duration: 0ms;\n  }\n}\n";
// src/Surface.tsx
var Styles = () => /* @__PURE__ */ jsx("style", { children: ossuary_default });
function useRootClass() {
	return `oss-root${useTheme().mode === "light" ? " oss-light" : ""}`;
}
function Banner({ children, onRetry }) {
	return /* @__PURE__ */ jsxs("div", {
		className: "oss-banner",
		role: "alert",
		children: [/* @__PURE__ */ jsx("span", {
			className: "oss-grow",
			children
		}), onRetry ? /* @__PURE__ */ jsx(Btn, {
			onClick: onRetry,
			children: "Retry"
		}) : null]
	});
}
// src/Inspector.tsx
var NEUTRAL = [
	"MATCH",
	"RESOLVED",
	"PASSED"
];
var MISSING = [
	"FILE_ABSENT",
	"RECORDED_OBJECT_MISSING",
	"SYMBOL_NOT_FOUND",
	"TEST_NOT_FOUND"
];
var SCHEMA_ONLY = ["config_key", "external"];
var KINDS = [
	"path_blob",
	"symbol_span",
	"test_node",
	"config_key",
	"external"
];
var WORST = [
	"moved, deciding",
	"moved",
	"unchecked",
	"resolves"
];
function mark(a, f, decisive) {
	if (!f) return "unchecked";
	if (NEUTRAL.includes(f.verdict)) return "resolves";
	if (f.verdict === "CONTEXT") return "moved";
	return decisive.has(a.anchor_id) ? "moved, deciding" : "moved";
}
function kindMark(kind, anchors, findings, decisive) {
	if (SCHEMA_ONLY.includes(kind)) return null;
	const own = anchors.filter((a) => a.kind === kind);
	if (!own.length) return "not recorded";
	return own.map((a) => mark(a, findings.find((f) => f.anchor_id === a.anchor_id), decisive)).sort((x, y) => WORST.indexOf(x) - WORST.indexOf(y))[0];
}
function what(c) {
	const f = c.detail?.findings ?? [];
	const drift = f.find((x) => x.verdict === "DRIFT");
	if (c.outcome === "STALE" && drift) return `${drift.kind === "symbol_span" ? "span" : "blob"} ${hash4(drift.recorded)} → ${hash4(drift.current)}`;
	if (c.outcome === "VALID") return c.reran_tests ? "anchors resolved, tests passed" : "anchors resolved";
	if (c.outcome === "GONE") return `${f.find((x) => x.verdict === "GONE")?.path ?? "anchor"} absent`;
	if (c.outcome === "REFUTED") return `${f.find((x) => x.verdict === "REFUTED")?.test_node ?? "test"} failed`;
	return f.find((x) => x.verdict === "UNRESOLVED")?.reason ?? "";
}
function evidenceText(d, speaking) {
	const lines = [
		`${d.state} ${d.claim_id}`,
		d.recorded_text,
		`recorded at ${short(d.commit_sha)}`
	];
	if (speaking) lines.push(`checked at ${short(speaking.head_at_check)} on ${speaking.checked_at}`);
	for (const f of d.drift) {
		lines.push(`${f.kind} ${f.symbol ?? f.path ?? ""}: ${f.recorded ?? ""} -> ${f.current ?? ""}`);
		if (f.first_change?.commit) lines.push(`first change ${f.first_change.commit} ${f.first_change.committed_at ?? ""}`);
	}
	for (const c of d.checks) lines.push(`${short(c.head_at_check)} ${c.outcome} ${what(c)}`);
	return lines.join("\n");
}
function Inspector({ id, reloadKey, onBack, onChanged }) {
	const api = useAppApi();
	const apiRef = useRef(api);
	apiRef.current = api;
	const [data, setData] = useState(null);
	const [failed, setFailed] = useState(false);
	const [loading, setLoading] = useState(true);
	const [skeleton, setSkeleton] = useState(false);
	const [running, setRunning] = useState(null);
	const sectionRef = useRef(null);
	const alive = useRef(true);
	useEffect(() => {
		sectionRef.current?.querySelector("button")?.focus();
		alive.current = true;
		return () => {
			alive.current = false;
		};
	}, [id]);
	const [copied, setCopied] = useState(false);
	const [note, setNote] = useState(null);
	const runningRef = useRef(running);
	runningRef.current = running;
	const read = useCallback(async () => {
		const timer = setTimeout(() => setSkeleton(true), 120);
		try {
			const got = await getClaim(apiRef.current, id);
			setData(got);
			setFailed(false);
			const latest = [...got.checks].sort((a, b) => b.check_id.localeCompare(a.check_id))[0]?.check_id ?? null;
			const r = runningRef.current;
			if (r && latest !== r.before) {
				setRunning(null);
				onChanged();
			}
		} catch {
			setFailed(true);
		} finally {
			clearTimeout(timer);
			setSkeleton(false);
			setLoading(false);
		}
	}, [id, onChanged]);
	useEffect(() => {
		setData(null);
		setLoading(true);
		read();
	}, [id]);
	useEffect(() => {
		if (reloadKey > 0) read();
	}, [reloadKey]);
	const checks = data ? [...data.checks].sort((a, b) => b.check_id.localeCompare(a.check_id)) : [];
	const speaking = data ? checks.find((c) => c.check_id === data.check_id) ?? checks[0] ?? null : null;
	const findings = speaking?.detail?.findings ?? [];
	const decisive = new Set(speaking?.detail?.decisive ?? []);
	const startRecheck = async () => {
		if (!data) return;
		setNote(null);
		setRunning({ before: checks[0]?.check_id ?? null });
		try {
			const got = await recheck(apiRef.current, id);
			if (!got.job_id) {
				setRunning(null);
				await read();
				return;
			}
			setRunning({
				before: checks[0]?.check_id ?? null,
				job: got.job_id
			});
			for (let i = 0; i < 30; i++) {
				await new Promise((r) => setTimeout(r, 2e3));
				if (!alive.current) return;
				await read();
				if (!runningRef.current) return;
			}
			if (alive.current && runningRef.current) {
				setRunning(null);
				setNote("The re-check is still running; refresh to see it.");
			}
		} catch (e) {
			setRunning(null);
			setNote(reason(e).text);
		}
	};
	const copy = async () => {
		if (!data) return;
		try {
			await navigator.clipboard.writeText(evidenceText(data, speaking));
			setCopied(true);
			setTimeout(() => setCopied(false), 1500);
		} catch {
			setNote("The clipboard refused the copy.");
		}
	};
	return /* @__PURE__ */ jsxs("section", {
		className: "oss-inspector",
		"data-ossuary": "inspector",
		"aria-label": "Evidence",
		ref: sectionRef,
		children: [
			/* @__PURE__ */ jsxs("div", {
				className: "oss-ihead",
				children: [
					/* @__PURE__ */ jsx(Btn, {
						onClick: onBack,
						children: "Docket"
					}),
					/* @__PURE__ */ jsx("span", {
						className: "oss-label oss-grow",
						children: "Evidence"
					}),
					data ? /* @__PURE__ */ jsx(Chip, { state: data.state }) : null
				]
			}),
			failed ? /* @__PURE__ */ jsx(Banner, {
				onRetry: () => void read(),
				children: BANNER
			}) : null,
			failed && data ? /* @__PURE__ */ jsxs("div", {
				className: "oss-meta",
				children: [
					"Last computed ",
					data.state,
					speaking ? ` at ${speaking.checked_at}` : ` since ${data.since ?? data.written_at}`,
					"."
				]
			}) : null,
			loading && !data && skeleton ? /* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" }) : null,
			data ? /* @__PURE__ */ jsxs(Fragment, { children: [
				/* @__PURE__ */ jsx("div", {
					className: "oss-claim",
					children: data.recorded_text
				}),
				/* @__PURE__ */ jsx(Band, {
					data,
					speaking,
					findings,
					decisive,
					never: checks.length === 0
				}),
				/* @__PURE__ */ jsxs("section", {
					"aria-label": "Checks",
					children: [/* @__PURE__ */ jsx("div", {
						className: "oss-label",
						children: "Checks"
					}), checks.map((c) => /* @__PURE__ */ jsxs("div", {
						className: "oss-check",
						title: c.checked_at,
						children: [
							/* @__PURE__ */ jsx("span", {
								className: "oss-mono",
								children: short(c.head_at_check)
							}),
							/* @__PURE__ */ jsx(Chip, { state: c.outcome }),
							/* @__PURE__ */ jsxs("span", {
								className: "oss-meta",
								children: [
									what(c),
									" · ",
									ago(c.checked_at)
								]
							})
						]
					}, c.check_id))]
				}),
				/* @__PURE__ */ jsxs("section", {
					"aria-label": "Anchors",
					children: [/* @__PURE__ */ jsx("div", {
						className: "oss-label",
						children: "Anchors"
					}), /* @__PURE__ */ jsx("div", {
						className: "oss-anchors",
						children: KINDS.map((kind) => {
							const words = kindMark(kind, data.anchors, findings, decisive);
							if (words === null) return null;
							return /* @__PURE__ */ jsxs("span", {
								className: `oss-anchor${words === "not recorded" ? " oss-absent" : ""}`,
								children: [
									/* @__PURE__ */ jsx("span", {
										className: "oss-mono",
										children: kind
									}),
									" ",
									words
								]
							}, kind);
						})
					})]
				}),
				/* @__PURE__ */ jsxs("div", {
					className: "oss-actions",
					children: [/* @__PURE__ */ jsxs("span", {
						className: "oss-inline",
						children: [/* @__PURE__ */ jsx(Btn, {
							primary: true,
							onClick: () => void startRecheck(),
							disabled: running !== null,
							children: running ? "Checking…" : "Re-check"
						}), running?.job ? /* @__PURE__ */ jsx("span", {
							className: "oss-mono",
							title: "job id",
							children: running.job
						}) : null]
					}), /* @__PURE__ */ jsx(Btn, {
						onClick: () => void copy(),
						children: copied ? "Copied" : "Copy evidence"
					})]
				}),
				note ? /* @__PURE__ */ jsx("div", {
					className: "oss-meta",
					role: "status",
					children: note
				}) : null
			] }) : null
		]
	});
}
function Hash({ label, hash, commit }) {
	return /* @__PURE__ */ jsxs("div", {
		className: "oss-hashcard",
		children: [
			/* @__PURE__ */ jsx("div", {
				className: "oss-label",
				children: label
			}),
			/* @__PURE__ */ jsx("div", {
				className: "oss-mono",
				children: hash4(hash)
			}),
			/* @__PURE__ */ jsx("div", {
				className: "oss-meta",
				children: commit
			})
		]
	});
}
function Band({ data, speaking, findings, decisive, never }) {
	if (never) return /* @__PURE__ */ jsx("div", {
		className: "oss-meta",
		children: NEVER_CHECKED(short(data.commit_sha))
	});
	const head = short(speaking?.head_at_check);
	const drift = findings.find((f) => f.verdict === "DRIFT" && decisive.has(f.anchor_id)) ?? findings.find((f) => f.verdict === "DRIFT");
	if (data.state === "STALE" && drift) {
		const blob = findings.find((f) => f.verdict === "CONTEXT" && f.kind === "path_blob" && f.path === drift.path);
		const fc = drift.first_change;
		return /* @__PURE__ */ jsxs("section", {
			"aria-label": "Drift",
			children: [
				/* @__PURE__ */ jsx("div", {
					className: "oss-mono",
					children: drift.kind === "symbol_span" ? `${drift.symbol}, symbol span` : `${drift.path}, file blob`
				}),
				/* @__PURE__ */ jsxs("div", {
					className: "oss-band",
					children: [
						/* @__PURE__ */ jsx(Hash, {
							label: "Recorded",
							hash: drift.recorded,
							commit: `at ${short(data.commit_sha)}`
						}),
						/* @__PURE__ */ jsx("div", {
							className: "oss-drift",
							children: "drift"
						}),
						/* @__PURE__ */ jsxs("div", {
							className: "oss-hashcard oss-cur",
							children: [
								/* @__PURE__ */ jsx("div", {
									className: "oss-label",
									children: "Current"
								}),
								/* @__PURE__ */ jsx("div", {
									className: "oss-mono",
									children: hash4(drift.current)
								}),
								/* @__PURE__ */ jsxs("div", {
									className: "oss-meta",
									children: ["at HEAD ", head]
								})
							]
						})
					]
				}),
				/* @__PURE__ */ jsxs("div", {
					className: "oss-kv",
					children: [/* @__PURE__ */ jsx("span", {
						className: "oss-label",
						children: "First change"
					}), /* @__PURE__ */ jsx("span", {
						className: "oss-mono",
						children: fc?.commit ? `${short(fc.commit)} · ${localTime(fc.committed_at)}` : `unavailable${fc?.unavailable ? ` (${fc.unavailable})` : ""}`
					})]
				}),
				blob ? /* @__PURE__ */ jsxs("div", {
					className: "oss-meta",
					children: [
						"file blob ",
						hash4(blob.recorded),
						" ",
						hash4(blob.current),
						", context only"
					]
				}) : null
			]
		});
	}
	const bad = findings.find((f) => f.verdict === "UNRESOLVED" || f.verdict === "GONE" || f.verdict === "REFUTED");
	if (bad && [
		"UNVERIFIABLE",
		"GONE",
		"REFUTED"
	].includes(data.state)) {
		const anchor = data.anchors.find((a) => a.anchor_id === bad.anchor_id);
		const recorded = anchor?.span_sha ?? anchor?.blob_sha ?? null;
		const line = data.state === "UNVERIFIABLE" ? bad.reason && !MISSING.includes(bad.reason) ? `Anchor cannot be resolved at ${head} (${bad.reason}). UNVERIFIABLE, not valid.` : UNRESOLVABLE(head) : data.state === "GONE" ? `${bad.path ?? "The anchored path"} is absent at ${head}. GONE.` : `${bad.test_node ?? "The cited test"} failed at ${head}. REFUTED.`;
		return /* @__PURE__ */ jsxs("section", {
			"aria-label": "Drift",
			children: [/* @__PURE__ */ jsxs("div", {
				className: "oss-band one",
				children: [
					/* @__PURE__ */ jsx(Hash, {
						label: "Recorded",
						hash: recorded,
						commit: `at ${short(data.commit_sha)}`
					}),
					/* @__PURE__ */ jsx("div", {
						className: "oss-drift",
						"aria-hidden": "true"
					}),
					/* @__PURE__ */ jsx("div", {
						className: "oss-hashcard oss-cur",
						"aria-hidden": "true"
					})
				]
			}), /* @__PURE__ */ jsx("div", {
				className: "oss-meta",
				children: line
			})]
		});
	}
	if (data.state === "SUPERSEDED") {
		const by = data.superseded_by.map((s) => s.recorded_text).join("; ");
		return /* @__PURE__ */ jsxs("div", {
			className: "oss-meta",
			children: [
				"Replaced by: ",
				by || "a newer claim",
				". SUPERSEDED, history only."
			]
		});
	}
	if (data.state === "CONTRADICTED") return /* @__PURE__ */ jsx("div", {
		className: "oss-meta",
		children: "Another claim records a different object for the same subject and predicate. CONTRADICTED, neither is current."
	});
	if (data.state === "QUARANTINED") return /* @__PURE__ */ jsx("div", {
		className: "oss-meta",
		children: "No anchor of this claim resolves in v1. QUARANTINED."
	});
	return /* @__PURE__ */ jsxs("div", {
		className: "oss-meta",
		children: [
			"All anchors resolve at ",
			head,
			"."
		]
	});
}
// src/RepoPicker.tsx
var KEY = "ossuary.repo";
function rememberedRepo() {
	try {
		return localStorage.getItem(KEY);
	} catch {
		return null;
	}
}
function remember(repo) {
	try {
		if (repo) localStorage.setItem(KEY, repo);
		else localStorage.removeItem(KEY);
	} catch {}
}
var shortName = (repo) => repo.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || repo;
function RepoPicker({ api, value, onChange }) {
	const [repos, setRepos] = useState([]);
	useEffect(() => {
		getRepos(api).then((r) => setRepos(r.repos)).catch(() => setRepos([]));
	}, [api]);
	if (repos.length < 2) return null;
	return /* @__PURE__ */ jsxs("label", {
		className: "oss-repo",
		children: [/* @__PURE__ */ jsx("span", {
			className: "oss-meta",
			children: REPO_LABEL
		}), /* @__PURE__ */ jsxs("select", {
			className: "oss-repo-select",
			value: value ?? "",
			onChange: (e) => {
				const next = e.target.value || null;
				remember(next);
				onChange(next);
			},
			children: [/* @__PURE__ */ jsx("option", {
				value: "",
				children: REPO_DEFAULT
			}), repos.map((r) => /* @__PURE__ */ jsxs("option", {
				value: r.repo_id,
				title: r.repo_id,
				children: [
					shortName(r.repo_id),
					" (",
					r.claims,
					")"
				]
			}, r.repo_id))]
		})]
	});
}
// src/Docket.tsx
var SEGMENTS = Object.keys(FILTERS).map((key) => ({
	key,
	label: FILTERS[key]
}));
function Docket() {
	const api = useAppApi();
	const info = useAppInfo();
	const apiRef = useRef(api);
	apiRef.current = api;
	const active = info.active !== false;
	const rootClass = useRootClass();
	const [claims, setClaims] = useState([]);
	const [loaded, setLoaded] = useState(false);
	const [failed, setFailed] = useState(false);
	const [review, setReview] = useState(null);
	const [filter, setFilter] = useState("all");
	const [selected, setSelected] = useState(null);
	const [open, setOpen] = useState(null);
	const [reloadKey, setReloadKey] = useState(0);
	const [yolo, setYolo] = useState(false);
	const [scope, setScope] = useState(null);
	const [repo, setRepo] = useState(rememberedRepo());
	const [announce, setAnnounce] = useState("");
	const [indexing, setIndexing] = useState(false);
	const [note, setNote] = useState("");
	const scopeRef = useRef(null);
	const repoRef = useRef(repo);
	const seen = useRef(/* @__PURE__ */ new Map());
	const started = useRef(false);
	const statusRead = useRef(false);
	const load = useCallback(async (path) => {
		try {
			const named = repoRef.current ?? void 0;
			const [list, n] = await Promise.all([listClaims(apiRef.current, {
				scope: path ?? void 0,
				repo: named
			}), countReview(apiRef.current, named)]);
			const rows = list.claims;
			const changed = rows.filter((c) => seen.current.has(c.claim_id) && seen.current.get(c.claim_id) !== c.state);
			if (changed.length) setAnnounce(changed.map((c) => `${c.state}: ${c.recorded_text}`).join(". "));
			seen.current = new Map(rows.map((c) => [c.claim_id, c.state]));
			setClaims(rows);
			setReview(n);
			setFailed(false);
			setReloadKey((k) => k + 1);
			return rows;
		} catch {
			setFailed(true);
			return null;
		} finally {
			setLoaded(true);
		}
	}, []);
	const index = useCallback(async () => {
		setIndexing(true);
		try {
			const r = await indexRepo(apiRef.current, repoRef.current ?? void 0);
			setNote(r.recorded ? INDEX_DONE(r.files, r.recorded) : INDEX_EMPTY);
		} catch {
			setNote(INDEX_FAILED);
		} finally {
			setIndexing(false);
		}
		await load(scopeRef.current);
	}, [load]);
	useEffect(() => {
		if (!active) return;
		if (started.current) {
			load(scopeRef.current);
			return;
		}
		started.current = true;
		(async () => {
			let path = null;
			try {
				path = (await pendingFilter(apiRef.current)).path;
			} catch {
				path = null;
			}
			scopeRef.current = path;
			setScope(path);
			if (!(await load(path))?.length && !path) await index();
		})();
	}, [
		active,
		load,
		index
	]);
	useEffect(() => {
		if (statusRead.current) return;
		statusRead.current = true;
		hostStatus(apiRef.current).then((s) => setYolo(s?.yolo === true)).catch(() => setYolo(false));
	}, []);
	const rows = claims.filter((c) => filter === "review" ? needsReview(c.state) : filter === "valid" ? c.state === "VALID" : true);
	const clearScope = () => {
		scopeRef.current = null;
		setScope(null);
		load(null);
	};
	const chooseRepo = (next) => {
		repoRef.current = next;
		setRepo(next);
		load(scopeRef.current);
	};
	return /* @__PURE__ */ jsxs("div", {
		className: rootClass,
		"data-ossuary": "docket",
		children: [
			/* @__PURE__ */ jsx(Styles, {}),
			/* @__PURE__ */ jsx("div", {
				className: "oss-sr",
				role: "status",
				"aria-live": "polite",
				children: announce
			}),
			open ? /* @__PURE__ */ jsx(Inspector, {
				id: open,
				reloadKey,
				onBack: () => setOpen(null),
				onChanged: () => void load(scopeRef.current)
			}) : /* @__PURE__ */ jsxs(Fragment, { children: [
				/* @__PURE__ */ jsx(PageHeader, {
					title: "Ossuary",
					actions: claims.length ? /* @__PURE__ */ jsxs("span", {
						className: "oss-meta",
						children: [review ?? 0, " need review"]
					}) : void 0
				}),
				/* @__PURE__ */ jsx("p", {
					className: "oss-tagline",
					children: "Memory that knows when the code moved."
				}),
				/* @__PURE__ */ jsxs("div", {
					className: "oss-bar",
					children: [
						/* @__PURE__ */ jsx(SegmentedControl, {
							segments: SEGMENTS,
							value: filter,
							onChange: (k) => setFilter(k),
							ariaLabel: "Filter claims"
						}),
						/* @__PURE__ */ jsx("span", { className: "oss-grow" }),
						/* @__PURE__ */ jsx(RepoPicker, {
							api,
							value: repo,
							onChange: chooseRepo
						}),
						/* @__PURE__ */ jsx(Btn, {
							onClick: () => void load(scopeRef.current),
							children: "Refresh"
						})
					]
				}),
				yolo ? /* @__PURE__ */ jsx("div", {
					className: "oss-filterline",
					children: /* @__PURE__ */ jsx(Badge, {
						variant: "warn",
						title: YOLO_TIP,
						children: YOLO_LABEL
					})
				}) : null,
				scope ? /* @__PURE__ */ jsxs("div", {
					className: "oss-filterline",
					children: [/* @__PURE__ */ jsx("span", {
						className: "oss-mono",
						children: scope
					}), /* @__PURE__ */ jsx(Btn, {
						onClick: clearScope,
						children: "Show all"
					})]
				}) : null,
				note ? /* @__PURE__ */ jsx("div", {
					className: "oss-filterline",
					children: /* @__PURE__ */ jsx("span", {
						className: "oss-meta",
						children: note
					})
				}) : null,
				failed ? /* @__PURE__ */ jsx(Banner, {
					onRetry: () => void load(scopeRef.current),
					children: BANNER
				}) : null,
				!loaded && !claims.length ? /* @__PURE__ */ jsxs("div", {
					"aria-label": "Loading",
					children: [
						/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" }),
						/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" }),
						/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" })
					]
				}) : loaded && !failed && !claims.length ? /* @__PURE__ */ jsxs(Fragment, { children: [/* @__PURE__ */ jsxs("div", {
					className: "oss-bar",
					children: [/* @__PURE__ */ jsx("span", {
						className: "oss-grow oss-meta",
						children: EMPTY_DOCKET
					}), /* @__PURE__ */ jsx(Btn, {
						onClick: () => void index(),
						disabled: indexing,
						children: indexing ? INDEXING : INDEX_REPO
					})]
				}), /* @__PURE__ */ jsx("div", {
					className: "oss-filterline",
					children: /* @__PURE__ */ jsx("span", {
						className: "oss-meta",
						children: EMPTY_DOCKET_HINT
					})
				})] }) : /* @__PURE__ */ jsx(ClaimList, {
					rows,
					selectedId: selected,
					onSelect: setSelected,
					onOpen: setOpen
				})
			] })
		]
	});
}
export { Docket as default };
