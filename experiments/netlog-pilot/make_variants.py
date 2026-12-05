#!/usr/bin/env python3
"""Write one copy of the probe task per network condition into <out>/tasks."""
import shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LLM = ["api.anthropic.com"]
REG = ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "deb.debian.org"]
CONDITIONS = {
    "public": 'network_mode = "public"',
    "nonet": 'network_mode = "no-network"',
    "llm": f'network_mode = "allowlist"\nallowed_hosts = {LLM!r}'.replace("'", '"'),
    "llmreg": f'network_mode = "allowlist"\nallowed_hosts = {LLM + REG!r}'.replace("'", '"'),
}
ALLOWED = {"public": None, "nonet": [], "llm": LLM, "llmreg": LLM + REG}


def main(out, ca):
    out = Path(out)
    for cond, net in CONDITIONS.items():
        d = out / "tasks" / f"netprobe-{cond}"
        if d.exists():
            shutil.rmtree(d)
        shutil.copytree(HERE / "task-src", d)
        tmpl = (d / "task.toml.tmpl").read_text()
        (d / "task.toml.tmpl").unlink()
        (d / "task.toml").write_text(tmpl.replace("@COND@", cond).replace("@AGENT_NET@", net))
        shutil.copy(ca, d / "environment" / "probe" / "ca.crt")
    print("wrote", ", ".join(CONDITIONS))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
