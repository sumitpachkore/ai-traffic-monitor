"""Analyse the sample clip with its standard setup and save the result where the server finds it at once.

Run at image build time (see the Dockerfile) so a small demo server doesn't spend minutes on the first visitor's click.
It is the same analysis the server would run; only when it runs is different. Usage: python -m app.precompute
"""

from __future__ import annotations

import json

from app import analyze, jobs

if __name__ == "__main__":
    if not jobs.SAMPLE.exists():
        raise SystemExit("No sample clip. Run python -m app.get_sample first.")
    setup = analyze.clean_setup(jobs.SAMPLE_SETUP)
    result = analyze.run(str(jobs.SAMPLE), setup)
    jobs.PRECOMPUTED.mkdir(parents=True, exist_ok=True)
    out = jobs.PRECOMPUTED / f"{jobs.result_key('sample', setup)}.json"
    out.write_text(json.dumps(result, separators=(",", ":")), "utf-8")
    t = result["totals"]
    print(f"Saved {out.name}: {t['vehicles']} vehicles, {t['by_direction']}, in {result['meta']['seconds']} s")
