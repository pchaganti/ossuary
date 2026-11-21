"""scripts/verify_mcp_registration.py against synthetic agent configs. No gateway, no network."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "verify_mcp_registration.py"
FIVE = ["record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations"]
FAKE = """import json, sys
NAMES = {names!r}
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {{"protocolVersion": "2025-06-18"}} if m["method"] == "initialize" else {{"tools": [{{"name": n}} for n in NAMES]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
"""


def run(tmp_path, servers, *extra):
    cfg = tmp_path / "agent.json"
    cfg.write_text(json.dumps({"mcpServers": servers}))
    p = subprocess.run([sys.executable, str(SCRIPT), "--agents-file", str(cfg), "--skip-call", *extra],
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout


def entry(server):
    return {"command": sys.executable, "args": ["-s", str(server)]}


def test_the_real_server_passes(tmp_path):
    code, out = run(tmp_path, {"ossuary:ossuary": entry(ROOT / "mcp" / "server.py")}, "--allow-checkout")
    assert code == 0, out
    assert "PASS: tools/list returned" in out and '"command"' in out


def test_a_server_inside_this_checkout_is_refused_without_the_flag(tmp_path):
    code, out = run(tmp_path, {"ossuary:ossuary": entry(ROOT / "mcp" / "server.py")})
    assert code == 1 and "inside this checkout" in out


def test_no_entry_says_the_registration_is_gone(tmp_path):
    code, out = run(tmp_path, {"other:server": {"command": "x"}})
    assert code == 1 and "registration is gone" in out and "no ossuary:ossuary registration exists" in out


def test_missing_config_file_fails_with_the_path(tmp_path):
    p = subprocess.run([sys.executable, str(SCRIPT), "--agents-file", str(tmp_path / "none.json")],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 1 and "none.json" in p.stdout


@pytest.mark.parametrize("names,needle", [(FIVE[:4], "missing ['get_obligations']"),
                                          (FIVE + ["sixth_tool"], "extra ['sixth_tool']")])
def test_wrong_tool_set_lists_what_is_missing_or_extra(tmp_path, names, needle):
    app = tmp_path / "app"
    (app / "mcp").mkdir(parents=True)
    (app / "backend").mkdir()
    (app / "backend" / "trace_store.py").write_text("")
    (app / "mcp" / "server.py").write_text(FAKE.format(names=names))
    code, out = run(tmp_path, {"ossuary:ossuary": entry(app / "mcp" / "server.py")})
    assert code == 1 and needle in out


def test_a_second_ossuary_entry_is_refused(tmp_path):
    e = entry(ROOT / "mcp" / "server.py")
    code, out = run(tmp_path, {"ossuary:ossuary": e, "ossuary:extra": e}, "--allow-checkout")
    assert code == 1 and "exactly one entry" in out
