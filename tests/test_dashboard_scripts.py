from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess

import pytest


class ScriptCollector(HTMLParser):
    """Collect script bodies from trusted repository HTML for syntax tests."""

    def __init__(self):
        super().__init__()
        self.scripts = []
        self._body = None

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self._body = []

    def handle_data(self, data):
        if self._body is not None:
            self._body.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._body is not None:
            self.scripts.append("".join(self._body))
            self._body = None


def test_script_collector_recognizes_mixed_case_tags():
    parser = ScriptCollector()
    parser.feed("<SCRIPT>const value = 1;</SCRIPT>")
    parser.close()
    assert parser.scripts == ["const value = 1;"]


@pytest.mark.parametrize("name", ["index.html", "grc.html"])
def test_dashboard_script_parses(name, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    html = (Path(__file__).resolve().parents[1] / "static" / name).read_text(encoding="utf-8")
    parser = ScriptCollector()
    parser.feed(html)
    parser.close()
    assert parser.scripts
    for i, script in enumerate(parser.scripts):
        path = tmp_path / f"script-{i}.js"
        path.write_text(script, encoding="utf-8")
        subprocess.run([node, "--check", str(path)], check=True, capture_output=True, text=True)


@pytest.mark.parametrize("name", ["index.html", "grc.html"])
def test_audit_groups_preserve_every_occurrence(name, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    html = (Path(__file__).resolve().parents[1] / "static" / name).read_text(encoding="utf-8")
    parser = ScriptCollector()
    parser.feed(html)
    script = next(s for s in parser.scripts if "// BEGIN AUDIT GROUPING" in s)
    helper = script.split("// BEGIN AUDIT GROUPING", 1)[1].split("// END AUDIT GROUPING", 1)[0]
    assertion = """
const assert = require('node:assert/strict');
const events = [
    {event:'DISCOVERY', detail:{system:'PostgreSQL'}, event_hash:'a'},
    {event:'DISCOVERY', detail:{system:'Salesforce'}, event_hash:'b'},
    {event:'VERIFICATION', detail:{system:'PostgreSQL'}, event_hash:'c'},
    {event:'DISCOVERY', detail:{system:'PostgreSQL'}, event_hash:'d'}
];
const groups = auditGroups(events);
assert.equal(groups.length, 2);
assert.deepEqual(groups[0].systems, ['PostgreSQL', 'Salesforce']);
assert.deepEqual(groups[0].entries.map(x => x.index), [0, 1, 3]);
assert.equal(groups.reduce((sum,g) => sum+g.entries.length,0), events.length);
assert.equal(groups[0].entries[2].event.event_hash, 'd');
assert.deepEqual(auditGroups([]), []);
"""
    path = tmp_path / "audit-groups.js"
    path.write_text(helper + assertion, encoding="utf-8")
    subprocess.run([node, str(path)], check=True, capture_output=True, text=True)
