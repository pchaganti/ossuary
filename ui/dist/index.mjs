import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as sdk from "@kirocrew/app-sdk";
import { useAppApi, useAppInfo, useNavBadge, useTheme } from "@kirocrew/app-sdk";
import { Btn, EmptyState, PageHeader, Skeleton } from "@kirocrew/app-sdk/ui";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";
// src/copy.ts
var BANNER = "Cannot reach the Ossuary routes. Last known states are shown with their timestamps.";
var EMPTY_DOCKET_HINT = "Just enabled? Restart the gateway so the two hooks load. Until they do, writes are not gated.";
var EMPTY_GRAVEYARD = "Nothing has died here yet.";
var EMPTY_GRAVEYARD_TIP = "Open the Docket in the side panel of a chat and choose Index repository. This page fills as the claims it writes are retired.";
var REPO_LABEL = "Repository";
var REPO_DEFAULT = "Configured repository";
var API = "/api/apps/ossuary";
var AUDIT_PROMPT = (claim) => `Use recall_claims for ${claim} and show me the docket state before we rely on it.`;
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
// src/api.ts
var qs = (o) => Object.entries(o).filter(([, v]) => v !== void 0 && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
var getRepos = (api) => api.get(`${API}/repos`);
var countReview = async (api, repo) => (await api.get(`${API}/claims?${qs({
	state: NEEDS_REVIEW.join(","),
	limit: 1,
	repo
})}`)).total;
function failingTest(d) {
	const checks = [...d.checks].sort((a, b) => b.check_id.localeCompare(a.check_id));
	return (checks.find((c) => c.check_id === d.check_id) ?? checks[0])?.detail?.findings.find((f) => f.verdict === "REFUTED" && f.test_node)?.test_node ?? null;
}
var getClaim = (api, id) => api.get(`${API}/claims/${encodeURIComponent(id)}`);
var getObituary = (api, repo) => api.get(`${API}/obituary${repo ? `?${qs({ repo })}` : ""}`);
var getGraveyard = (api, repo) => api.get(`${API}/graveyard${repo ? `?${qs({ repo })}` : ""}`);
var startSweep = (api) => api.post(`${API}/sweep`, {});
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
// src/format.ts
var short = (sha) => sha ? sha.slice(0, 7) : "";
function month(iso) {
	const d = iso ? new Date(iso) : null;
	if (!d || Number.isNaN(d.getTime())) return "Undated";
	return d.toLocaleString(void 0, {
		month: "long",
		year: "numeric"
	});
}
// src/Graveyard.tsx
var NODE_READS = 25;
function settled(r, node) {
	const c = short(r.settled_commit);
	if (r.state === "SUPERSEDED" && r.replaced_by) return `→ ${r.replaced_by.predicate} ${r.replaced_by.object}${c ? ` · ${c}` : ""}`;
	if (r.state === "GONE") return `anchor missing${c ? ` at ${c}` : ""}`;
	if (r.state === "REFUTED") return `${node ? `failed ${node}` : "test failed"}${c ? ` · ${c}` : ""}`;
	if (r.state === "CONTRADICTED") return `disagrees with a live claim${c ? ` · ${c}` : ""}`;
	if (r.state === "STALE") return `drifted${c ? ` at ${c}` : ""}`;
	if (r.state === "UNVERIFIABLE") return `cannot be resolved${c ? ` at ${c}` : ""}`;
	return c;
}
function flatIds(groups) {
	const out = [];
	for (const g of groups) for (const r of g.rows) out.push([r.claim_id, out.length]);
	return out;
}
function AuditButton({ row }) {
	const { openChat } = sdk.useChatLauncher();
	return /* @__PURE__ */ jsx(Btn, {
		disabled: !row,
		onClick: () => row && openChat({
			message: AUDIT_PROMPT(row.recorded_text),
			autoSend: false,
			agent: "auditor"
		}),
		children: "Audit a claim"
	});
}
function Graveyard() {
	const api = useAppApi();
	const info = useAppInfo();
	const setBadge = useNavBadge();
	const apiRef = useRef(api);
	apiRef.current = api;
	const badgeRef = useRef(setBadge);
	badgeRef.current = setBadge;
	const rootClass = useRootClass();
	const active = info.active !== false;
	const [rows, setRows] = useState([]);
	const [loaded, setLoaded] = useState(false);
	const [failed, setFailed] = useState(false);
	const [selected, setSelected] = useState(null);
	const [sweep, setSweep] = useState(null);
	const [nodes, setNodes] = useState({});
	const [overnight, setOvernight] = useState([]);
	const [repo, setRepo] = useState(rememberedRepo());
	const repoRef = useRef(repo);
	const load = useCallback(async () => {
		try {
			const named = repoRef.current ?? void 0;
			const [grave, n] = await Promise.all([getGraveyard(apiRef.current, named), countReview(apiRef.current, named)]);
			setRows(grave.claims);
			setFailed(false);
			const refuted = grave.claims.filter((r) => r.state === "REFUTED").slice(0, NODE_READS);
			const found = await Promise.all(refuted.map((r) => getClaim(apiRef.current, r.claim_id).then((d) => [r.claim_id, failingTest(d)]).catch(() => [r.claim_id, null])));
			setNodes(Object.fromEntries(found.filter((f) => f[1] !== null)));
			setOvernight(await getObituary(apiRef.current, named).catch(() => []));
			badgeRef.current(Math.min(n, 99));
		} catch {
			setFailed(true);
		} finally {
			setLoaded(true);
		}
	}, []);
	useEffect(() => {
		if (active) load();
	}, [active, load]);
	const chooseRepo = (next) => {
		repoRef.current = next;
		setRepo(next);
		load();
	};
	const runSweep = async () => {
		try {
			const got = await startSweep(apiRef.current);
			setSweep(`Sweep started, job ${got.job_id}.`);
		} catch (e) {
			const r = reason(e);
			setSweep(r.status === 409 ? r.text : `Sweep failed: ${r.text}`);
		}
		load();
	};
	const groups = useMemo(() => {
		const out = [];
		for (const r of rows) {
			const m = month(r.settled_at);
			const last = out[out.length - 1];
			if (last && last.month === m) last.rows.push(r);
			else out.push({
				month: m,
				rows: [r]
			});
		}
		return out;
	}, [rows]);
	const current = rows.find((r) => r.claim_id === selected) ?? rows[0] ?? null;
	const pos = useMemo(() => new Map(flatIds(groups)), [groups]);
	const launcher = typeof sdk.useChatLauncher === "function";
	return /* @__PURE__ */ jsxs("div", {
		className: rootClass,
		"data-ossuary": "graveyard",
		children: [
			/* @__PURE__ */ jsx(Styles, {}),
			/* @__PURE__ */ jsx(PageHeader, {
				title: "Graveyard",
				actions: rows.length ? /* @__PURE__ */ jsxs("span", {
					className: "oss-meta",
					children: [rows.length, " dead"]
				}) : void 0
			}),
			/* @__PURE__ */ jsxs("div", {
				className: "oss-bar",
				children: [
					/* @__PURE__ */ jsx(RepoPicker, {
						api,
						value: repo,
						onChange: chooseRepo
					}),
					/* @__PURE__ */ jsx(Btn, {
						onClick: () => void runSweep(),
						children: "Run sweep now"
					}),
					launcher ? /* @__PURE__ */ jsx(AuditButton, { row: current }) : null,
					sweep ? /* @__PURE__ */ jsx("span", {
						className: "oss-meta oss-grow",
						role: "status",
						children: sweep
					}) : null
				]
			}),
			failed ? /* @__PURE__ */ jsx(Banner, {
				onRetry: () => void load(),
				children: BANNER
			}) : null,
			!loaded && !rows.length ? /* @__PURE__ */ jsxs("div", {
				role: "status",
				"aria-label": "Loading",
				children: [
					/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" }),
					/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" }),
					/* @__PURE__ */ jsx(Skeleton, { className: "oss-skel" })
				]
			}) : loaded && !failed && !rows.length ? /* @__PURE__ */ jsxs(Fragment, { children: [/* @__PURE__ */ jsx(EmptyState, {
				icon: null,
				title: EMPTY_GRAVEYARD,
				subtitle: EMPTY_GRAVEYARD_TIP
			}), /* @__PURE__ */ jsx("div", {
				className: "oss-empty-note oss-meta",
				children: EMPTY_DOCKET_HINT
			})] }) : /* @__PURE__ */ jsxs("div", {
				className: "oss-page",
				children: [overnight.length ? /* @__PURE__ */ jsxs("section", {
					"aria-label": "Died overnight",
					children: [/* @__PURE__ */ jsx("div", {
						className: "oss-month",
						children: "Died overnight"
					}), /* @__PURE__ */ jsx("ul", {
						className: "oss-ul",
						role: "list",
						"aria-label": "Died overnight",
						children: overnight.map((d) => /* @__PURE__ */ jsxs("li", {
							className: "oss-grave",
							role: "listitem",
							children: [/* @__PURE__ */ jsx(Chip, { state: d.state }), /* @__PURE__ */ jsxs("div", {
								className: "oss-text",
								children: [/* @__PURE__ */ jsx("div", { children: d.recorded_text }), /* @__PURE__ */ jsxs("div", {
									className: "oss-meta",
									children: [d.reason, d.killed_by ? ` · ${short(d.killed_by)}` : ""]
								})]
							})]
						}, d.claim_id))
					})]
				}) : null, groups.map((g) => /* @__PURE__ */ jsxs("section", {
					"aria-label": g.month,
					children: [/* @__PURE__ */ jsx("div", {
						className: "oss-month",
						children: g.month
					}), /* @__PURE__ */ jsx("ul", {
						className: "oss-ul",
						role: "listbox",
						"aria-label": g.month,
						children: g.rows.map((r) => {
							const on = current?.claim_id === r.claim_id;
							const i = pos.get(r.claim_id) ?? 0;
							return /* @__PURE__ */ jsxs("li", {
								id: `grave-${r.claim_id}`,
								className: "oss-grave",
								role: "option",
								"aria-selected": on,
								"aria-setsize": rows.length,
								"aria-posinset": i + 1,
								tabIndex: on ? 0 : -1,
								onClick: () => setSelected(r.claim_id),
								onKeyDown: (e) => {
									if (e.key === "Enter" || e.key === " ") e.preventDefault(), setSelected(r.claim_id);
									else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
										e.preventDefault();
										const ids = [...pos.keys()];
										const j = e.key === "ArrowDown" ? Math.min(ids.length - 1, i + 1) : Math.max(0, i - 1);
										setSelected(ids[j]);
										document.getElementById(`grave-${ids[j]}`)?.focus();
									}
								},
								children: [/* @__PURE__ */ jsx(Chip, { state: r.state }), /* @__PURE__ */ jsxs("div", {
									className: "oss-text",
									children: [/* @__PURE__ */ jsx("div", { children: r.recorded_text }), /* @__PURE__ */ jsx("div", {
										className: "oss-meta",
										children: settled(r, nodes[r.claim_id])
									})]
								})]
							}, r.claim_id);
						})
					})]
				}, g.month))]
			})
		]
	});
}
export { Graveyard as default };
