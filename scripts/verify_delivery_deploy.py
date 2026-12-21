"""Deploy a fresh release with the existing receipt helper and verify every file."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
delivery = Path(os.environ["JIURI_VERIFY_DELIVERY"]).resolve(strict=True)
target = Path(os.environ["JIURI_VERIFY_INSTALL_ROOT"]).absolute()
evidence = Path(os.environ["JIURI_VERIFY_LAB"]).resolve(strict=True)
assert not target.exists(), "Use a fresh dedicated installation directory"
assert target.parent.is_dir() and target.parent != target
assert not target.is_relative_to(delivery) and not delivery.is_relative_to(target)
assert target.name.startswith("j23-"), "Unexpected deployment target"
manifest = delivery / "payload-manifest.json"
payload = delivery / "payload.bin"
helper = ROOT / "packaging/extras/installer-payload.cjs"
env = dict(os.environ)
env.pop("NODE_OPTIONS", None)
env.pop("NODE_PATH", None)
report = {"ok": False, "target": str(target), "paidCalls": 0, "steps": []}
try:
    for mode in ("install", "verify"):
        args = [str(delivery / "node.exe"), str(helper), mode, "--root", str(target),
                "--manifest", str(manifest), "--result", str(evidence / ("deploy-" + mode + ".json"))]
        if mode == "install":
            args += ["--payload", str(payload)]
        print("Starting release helper " + mode, flush=True)
        result = subprocess.run(args, env=env, capture_output=True, timeout=1800,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        (evidence / ("deploy-" + mode + ".log")).write_bytes(result.stdout + result.stderr)
        assert result.returncode == 0, result.stderr[-1000:]
        state = json.loads((evidence / ("deploy-" + mode + ".json")).read_text(encoding="utf-8"))
        assert state["ok"], state
        report["steps"].append({"mode": mode, "exit": result.returncode, "result": state})
        print("Completed release helper " + mode, flush=True)
    report["receiptSha256"] = hashlib.sha256((target / ".installer/receipt.json").read_bytes()).hexdigest()
    report["ok"] = True
finally:
    (evidence / "deploy-status.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"ok": True, "steps": len(report["steps"])}))
