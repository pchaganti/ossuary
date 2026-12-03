"""What a grep can hold about the three screens (prompt 08, docs/ui-spec.md, docs/ui-acceptance-checks.md).
No browser, no model, no network. It reads ui/src, ui/dist and backend/routes.py as text."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ui" / "src"
DIST = ROOT / "ui" / "dist"
CODE = {".ts", ".tsx", ".mjs"}
STYLE_OR_CODE = CODE | {".css"}
STATES = ["VALID", "UNVERIFIABLE", "STALE", "REFUTED", "CONTRADICTED", "SUPERSEDED", "GONE", "QUARANTINED"]
HOST_MODULES = {"react", "react-dom", "react/jsx-runtime", "@kirocrew/app-sdk", "@kirocrew/app-sdk/ui"}


def sources(suffixes=STYLE_OR_CODE):
    return {p: p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*")) if p.suffix in suffixes}


def joined(suffixes=STYLE_OR_CODE):
    return "\n".join(sources(suffixes).values())


def token_table():
    """The allowed colours, read from the A1 check itself so the two cannot drift."""
    text = (ROOT / "docs" / "ui-acceptance-checks.md").read_text(encoding="utf-8")
    block = text.split("allowed = {", 1)[1].split("}", 1)[0]
    return {m.upper() for m in re.findall(r"#[0-9A-Fa-f]{6}", block)}


def test_both_bundles_exist_at_the_manifest_paths():
    for name in ("index.mjs", "docket-panel.mjs"):
        assert (DIST / name).is_file() and (DIST / name).stat().st_size > 0, f"ui/dist/{name}"


def test_the_panel_bundle_carries_the_one_tagline_and_its_dim_rule():
    """The panel is where the tagline is read, and it has no subtitle prop to pass it through.

    The string is the same one `index.html`, the README and `app.json` use, so a change to it has to show up in all
    of them; the panel would otherwise keep the old sentence with nothing failing."""
    tagline = "Memory that knows when the code moved."
    panel = (DIST / "docket-panel.mjs").read_text(encoding="utf-8")
    assert panel.count(tagline) == 1
    assert f'className: "oss-tagline",\n\t\t\t\t\tchildren: "{tagline}"' in panel
    for name in ("index.mjs", "docket-panel.mjs"):
        assert "oss-tagline" in (DIST / name).read_text(encoding="utf-8"), name
    css = (SRC / "ossuary.css").read_text(encoding="utf-8")
    rule = css.split(".oss-tagline {", 1)[1].split("}", 1)[0]
    for decl in ("font-size: 12px", "color: var(--oss-dim)", "margin: 2px 0 12px", "padding: 0 var(--oss-gutter)"):
        assert decl in rule, decl
    # One gutter: the host PageHeader pads its title 24px, so the app's own bars and rows carry the same inset and
    # the tagline starts under the title instead of on the panel edge.
    assert "--oss-gutter: 24px" in css
    assert "max-width: 767px" in css and "--oss-gutter: 16px" in css.split("max-width: 767px", 1)[1].split("}", 1)[0]
    for cls in (".oss-bar", ".oss-row", ".oss-grave", ".oss-filterline", ".oss-inspector", ".oss-month"):
        block = css.split("\n" + cls + " {", 1)[1].split("}", 1)[0]
        assert "var(--oss-gutter)" in block, cls


def test_bundles_import_only_host_modules():
    for name in ("index.mjs", "docket-panel.mjs"):
        specs = set(re.findall(r'from\s+"([^"]+)"', (DIST / name).read_text(encoding="utf-8")))
        assert specs <= HOST_MODULES, (name, specs - HOST_MODULES)


def test_every_colour_literal_is_in_the_token_table():
    allowed = token_table()
    assert len(allowed) == 29
    found = {m.upper() for m in re.findall(r"#[0-9A-Fa-f]{6}", joined())}
    assert found - allowed == set()


def test_no_horizontal_scroller_anywhere_in_the_sources():
    assert not re.search(r"overflow-x\s*:\s*(auto|scroll)", joined())
    assert not re.search(r"overflowX", joined())


def test_data_ossuary_appears_exactly_three_times_with_the_three_values():
    found = re.findall(r'data-ossuary="([a-z]+)"', joined(CODE))
    assert sorted(found) == ["docket", "graveyard", "inspector"]
    assert joined().count("data-ossuary") == 3


def test_no_timer_that_repeats_in_either_bundle_or_its_source():
    for text in (joined(), (DIST / "index.mjs").read_text(), (DIST / "docket-panel.mjs").read_text()):
        assert "setInterval" not in text and "refetchInterval" not in text and "requestAnimationFrame" not in text


def test_nothing_decorative_and_no_spinner():
    banned = r"linear-gradient|radial-gradient|backdrop-filter|drop-shadow|animation\s*:[^;]*infinite|Spinner|animate-spin|loading-spinner"
    assert not re.search(banned, joined())
    assert not re.search(r"force-graph|d3-force|cytoscape|vis-network", joined())


def test_type_scale_and_spacing_stay_on_the_scale():
    ok_size = {"10px", "11px", "12px", "13px", "14px"}
    ok_space = {"0", "1px", "2px", "4px", "8px", "12px", "16px", "24px"}
    text = joined()
    assert {m for m in re.findall(r"font-size:\s*([0-9.]+px)", text)} <= ok_size
    spaces = {v for m in re.finditer(r"(?:padding|margin|gap)\s*:([^;{}]+)", text) for v in re.findall(r"[0-9]+px", m.group(1))}
    assert spaces <= ok_space, spaces - ok_space


def test_all_eight_states_exist_as_words_in_the_source():
    code = joined(CODE)
    assert [s for s in STATES if s not in code] == []


def test_reduced_motion_sets_both_durations_to_zero_and_the_defaults_are_the_spec_values():
    css = (SRC / "ossuary.css").read_text()
    assert "--oss-t-chip: 120ms" in css and "--oss-t-band: 180ms" in css
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "--oss-t-chip: 0ms" in reduced and "--oss-t-band: 0ms" in reduced


def test_row_heights_and_focus_ring_are_the_spec_values():
    css = (SRC / "ossuary.css").read_text()
    assert re.search(r"height:\s*44px", css) and re.search(r"min-height:\s*32px", css)
    assert re.search(r"outline:\s*2px solid color-mix\(in srgb, var\(--oss-valid\) 60%", css)
    assert re.search(r"border-left:\s*2px solid", css)


def test_chip_is_18_percent_tint_45_percent_border():
    css = (SRC / "ossuary.css").read_text()
    assert "color-mix(in srgb, var(--c) 18%, transparent)" in css
    assert "color-mix(in srgb, var(--c) 45%, transparent)" in css


def test_spec_sentences_are_in_the_copy_verbatim():
    copy = (SRC / "copy.ts").read_text()
    spec = (ROOT / "docs" / "ui-spec.md").read_text().replace("`", "")
    for const in ("BANNER", "EMPTY_DOCKET", "EMPTY_DOCKET_HINT", "EMPTY_GRAVEYARD", "EMPTY_GRAVEYARD_TIP", "YOLO_TIP"):
        value = re.search(rf"export const {const} = '([^']+)'", copy).group(1)
        assert value in spec, (const, value)


def test_every_request_targets_a_route_that_backend_routes_registers():
    routes = {(m, p) for m, p in re.findall(r'Route\("(GET|POST)", "([^"]+)"', (ROOT / "backend" / "routes.py").read_text())}
    api = (SRC / "api.ts").read_text()
    used = set()
    for verb, path in re.findall(r"api\.(get|post)<[^>]*(?:<[^>]*>)?[^>]*>\(`\$\{API\}(/[a-z-]+)", api):
        used.add((verb.upper(), path))
    assert used, "no request parsed"
    registered = {(m, re.sub(r"/\{[^}]+\}$", "", p)) for m, p in routes}
    assert used <= registered, used - registered
    # The only non-Ossuary read is the host's own status route.
    assert "'/api/status'" in api
    assert not re.search(r"fetch\(|XMLHttpRequest", joined(CODE))


def test_graveyard_sweep_handles_409_and_the_chat_button_is_gated_on_the_launcher():
    g = (SRC / "Graveyard.tsx").read_text()
    assert "409" in g
    assert "typeof sdk.useChatLauncher === 'function'" in g
    assert "autoSend: false" in g and "agent: AUDITOR_AGENT" in g


def test_pending_filter_is_read_once_and_the_badge_only_on_a_true_flag():
    d = (SRC / "Docket.tsx").read_text()
    assert d.count("pendingFilter(") == 1
    assert "s?.yolo === true" in d and ".catch(() => setYolo(false))" in d


def test_inspector_names_the_recorded_anchor_kinds_in_words():
    """The row was four marks that only meant something on hover (docs/ui-spec.md section 4, November 30)."""
    i = (SRC / "Inspector.tsx").read_text()
    assert "const KINDS = ['path_blob', 'symbol_span', 'test_node', 'config_key', 'external'] as const" in i
    assert "const SCHEMA_ONLY = ['config_key', 'external']" in i and "KINDS.map(" in i
    for word in ("'resolves'", "'moved, deciding'", "'moved'", "'not recorded'"):
        assert word in i, word
    assert "if (words === null) return null" in i          # the two schema-only kinds are not drawn
    for glyph in ("✓", "✗"):
        assert f"'{glyph}'" not in i, f"the {glyph} mark is words now"


def test_recheck_job_id_sits_in_the_same_inline_box_as_the_button():
    i = (SRC / "Inspector.tsx").read_text()
    box = i.split('<span className="oss-inline">', 1)[1].split("</span>\n", 1)[0]
    assert "Checking…" in box and "running?.job" in box
    assert "disabled={running !== null}" in box


def test_graveyard_contradicted_rows_carry_a_sentence_and_the_list_is_a_true_listbox():
    g = (SRC / "Graveyard.tsx").read_text()
    assert "disagrees with a live claim" in g
    assert 'tabIndex={on ? 0 : -1}' in g and "'ArrowDown'" in g and "'ArrowUp'" in g
    assert 'aria-setsize={rows.length}' in g and 'aria-posinset={i + 1}' in g
    assert 'role="status" aria-label="Loading"' in g


def test_graveyard_reads_the_failing_test_from_the_claim_route_and_keeps_a_fallback():
    g = (SRC / "Graveyard.tsx").read_text()
    assert "getClaim(apiRef.current, r.claim_id)" in g and "failingTest(d)" in g
    assert ".catch(() => [r.claim_id, null] as const)" in g
    assert "'test failed'" in g and "failed ${node}" in g
    assert "findings.find((f) => f.verdict === 'REFUTED' && f.test_node)" in (SRC / "api.ts").read_text()


def test_checks_page_selects_the_chip_by_class_and_carries_the_first_pass_marks():
    page = (ROOT / "docs" / "ui-acceptance-checks.md").read_text()
    assert "document.querySelector('[data-ossuary] .oss-chip')" in page
    assert "[data-state]');" not in page
    for check in [f"A{n}" for n in range(1, 8)] + [f"B{n}" for n in range(1, 5)]:
        assert re.search(rf"\| {check} \| (PASS|FAIL|BLOCKED) \|", page), check


def test_graveyard_died_overnight_reads_the_obituary_route_and_is_absent_when_empty():
    g = (SRC / "Graveyard.tsx").read_text()
    assert '<div className="oss-month">Died overnight</div>' in g
    assert "{overnight.length ? (" in g and "getObituary(apiRef.current, named)" in g
    assert "<Chip state={d.state} />" in g and 'className="oss-grave"' in g
    assert "api.get<DeathRow[]>(`${API}/obituary" in (SRC / "api.ts").read_text()


def test_recheck_polls_focus_moves_and_chips_stay_nonempty():
    inspector = (SRC / "Inspector.tsx").read_text()
    assert "setTimeout(r, 2000)" in inspector and "The re-check is still running" in inspector
    assert "sectionRef.current?.querySelector('button')?.focus()" in inspector
    claimlist = (SRC / "ClaimList.tsx").read_text()
    assert "(!selectedVisible && i === 0)" in claimlist
    chip = (SRC / "Chip.tsx").read_text()
    assert "if (!state) return null" in chip
