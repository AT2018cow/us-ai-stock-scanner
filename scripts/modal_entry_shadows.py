"""Read-only infi job, pinned data already in ai-scanner-research."""
import json
import os
from pathlib import Path
import sys
import modal

app = modal.App("entry-shadows-goal2")
volume = modal.Volume.from_name("ai-scanner-research",create_if_missing=False)
image = (modal.Image.debian_slim(python_version="3.12")
         .pip_install("pandas==2.3.0","numpy==2.0.2","scipy==1.15.3","requests==2.32.3","python-dotenv==1.0.1")
         .add_local_dir("src","/root/src",ignore=["**/__pycache__/**","**/*.pyc"])
         .add_local_file("scripts/evaluate_entry_shadows.py","/root/evaluate_entry_shadows.py"))


@app.function(image=image, volumes={"/data":volume}, cpu=1, memory=2048, timeout=900, max_containers=4)
def replay(name, identity, minimums, smoke):
    sys.path.insert(0,"/root/src")
    from evaluate_entry_shadows import run_file
    return run_file("/data/review_followup_20261106_v1",name,identity,minimums,smoke)


@app.local_entrypoint()
def main(output: str, smoke: bool = False):
    if os.environ.get("MODAL_PROFILE") != "infi":
        raise ValueError("select the infi profile")
    import pandas as pd
    from ai_value_scanner.config import load_config
    from ai_value_scanner.research.provenance import sha256_file
    out = Path(output).resolve()
    if out.is_relative_to(Path("outputs/decisions").resolve()):
        raise ValueError("production archive forbidden")
    manifest = Path("docs/momentum_watch_20261229/manifest.json")
    pinned = json.loads(manifest.read_text())
    identity = pinned["sources_and_cross_inputs"]
    config = "configs/config.production.json"
    if sha256_file(config) != identity[config]:
        raise ValueError("config mismatch")
    cfg = load_config(config)
    names = ["sip_2021_2026_v1","sip_bear_weekly_v1"] if smoke else sorted(pinned["ledgers"])
    files = [manifest,Path("scripts/evaluate_entry_shadows.py"),Path("scripts/modal_entry_shadows.py"),
             *sorted(Path("src/ai_value_scanner").rglob("*.py"))]
    spec = {str(f):sha256_file(f) for f in files}
    out.mkdir(parents=True)
    (out/"sources.json").write_text(json.dumps(spec,indent=2))
    jobs = [(n,identity,(cfg.min_price,cfg.min_dollar_volume),smoke) for n in names]
    hashes = {}
    for name, rows in zip(names, list(replay.starmap(jobs)), strict=True):
        dest = out/f"{name}.csv"
        pd.DataFrame(rows).to_csv(dest,index=False)
        hashes[name] = sha256_file(dest)
        print(name,len(rows)//5,"dates",flush=True)
    if spec != {str(f):sha256_file(f) for f in files}:
        raise ValueError("source mismatch during run")
    (out/"complete.json").write_text(json.dumps(hashes,indent=2))
