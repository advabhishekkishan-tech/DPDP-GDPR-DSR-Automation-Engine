from pathlib import Path
import re
import shutil
import subprocess
import pytest


@pytest.mark.parametrize("name", ["index.html", "grc.html"])
def test_dashboard_script_parses(name, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    html = (Path(__file__).resolve().parents[1] / "static" / name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S)
    assert scripts
    for i, script in enumerate(scripts):
        path = tmp_path / f"script-{i}.js"
        path.write_text(script, encoding="utf-8")
        subprocess.run([node, "--check", str(path)], check=True, capture_output=True, text=True)
