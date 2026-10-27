"""Estimator calibration on recorded measurement streams (find-and-serve; DEVELOPMENT seeds only).

The lawnmower S0* flies the same path whatever the estimator believes (until its sweep ends), so its uplink
measurements can be recorded once per scenario and replayed through trackers with different estimator constants
(config `search.est`), without the env. Scoring uses the recorded truth (positions of the switched-on phones).

    python search_calib.py record --seeds 0-9                  # results/search/calib/stream_<profile>_<seed>.pkl
    python search_calib.py eval --seeds 0-9 --set '{"temperature": 0.5}'   # calibration, false-located, errors
Every eval prints one line per seed and the mean, at the times in --times (default 300, 600, 900 s).
"""
import argparse
import json
import pickle
import time
from pathlib import Path

import numpy as np

import make_dataset as md
import search as S
import search_exp as X
from uav_env import UAVEnv

OUT = Path(__file__).parent / "results" / "search" / "calib"


def stream_path(profile, seed):
    return OUT / f"stream_{profile}_{seed}.pkl"


def record(a):
    seeds = X.parse_seeds(a.seeds)
    X.check_seeds(seeds, False)
    OUT.mkdir(parents=True, exist_ok=True)
    for seed in seeds:
        t0 = time.time()
        X.apply_cell(a.profile, a.cell)
        md.CFG["search"]["est"]["track_every"] = a.track_every
        env = UAVEnv(access="noma")                      # the cheap fixed scheme: only the flight matters here
        env.reset(seed=seed)
        world = S.prepare_env(env)
        p = S.make_pilot(a.pilot)
        p.reset(env)
        done = False
        while not done:
            _, _, term, trunc, _ = env.step(p.act(env))
            done = term or trunc
        p.view.measurements()
        steps = [st["meas"][0] for st in p.view.log["steps"]]
        if a.track_every > 1:
            steps = [m._replace(ids=m.ids[m.ids % a.track_every == 0], rss=m.rss[m.ids % a.track_every == 0])
                     for m in steps]
        on = np.flatnonzero(world.on)
        on = on[on % a.track_every == 0]
        rec = dict(seed=seed, profile=a.profile, cell=a.cell, pilot=a.pilot, L=env.L, boxes=env.boxes.copy(),
                   xy=world.xy.copy(), on=on, rescue=env.rescue.copy(), steps=steps, track_every=a.track_every)
        with open(stream_path(a.profile, seed), "wb") as f:
            pickle.dump(rec, f)
        print(f"seed {seed}: {len(steps)} s recorded, {len(on)} phones on (tracked), {time.time() - t0:.0f} s",
              flush=True)


def score(tr, rec):
    s = tr.summary()
    ids = s["ids"]
    if not len(ids):
        return {}
    xy = rec["xy"][ids]
    err = np.hypot(*(s["est"] - xy).T)
    n_on = max(1, len(rec["on"]))
    loc = s["located"]
    c50 = loc & (err <= 50)
    loc100 = (s["area"] <= np.pi * 100 ** 2) & s["one_mode"]
    return dict(calib=float(tr.hpd_contains(xy).mean()), med_err=float(np.median(err)),
                located=float(loc.sum() / n_on), correct50=float(c50.sum() / n_on),
                false_located=float((loc & ~c50).sum() / max(1, loc.sum())),
                correct100=float((loc100 & (err <= 100)).sum() / n_on),
                false100=float((loc100 & (err > 100)).sum() / max(1, loc100.sum())))


def evaluate(a):
    seeds = X.parse_seeds(a.seeds)
    X.check_seeds(seeds, False)
    over = json.loads(a.set) if a.set else {}
    times = [int(t) for t in a.times.split(",")]
    rows = []
    for seed in seeds:
        with open(stream_path(a.profile, seed), "rb") as f:
            rec = pickle.load(f)
        X.apply_cell(a.profile, rec["cell"])
        md.deep_update(md.CFG["search"]["est"], over)
        t0 = time.time()
        tr = S.PhoneTracker(rec["L"], rec["boxes"])
        for m in rec["steps"]:
            tr.ingest(m)
            if m.t in times or m.t == rec["steps"][-1].t:
                r = score(tr, rec)
                if r:
                    rows.append(dict(seed=seed, t=m.t, **r))
        last = rows[-1]
        print(f"seed {seed} t {last['t']}: calib {last['calib']:.2f} false {last['false_located']:.2f} "
              f"located {last['located']:.3f} correct50 {last['correct50']:.3f} correct100 {last['correct100']:.3f} "
              f"false100 {last['false100']:.2f} med_err {last['med_err']:.0f} ({time.time() - t0:.0f} s)", flush=True)
    import pandas as pd
    df = pd.DataFrame(rows)
    print(f"MEAN {json.dumps(over)}")
    print(df.groupby("t").mean(numeric_only=True).drop(columns="seed").round(3).to_string())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--profile", default=X.PROFILE)
    r.add_argument("--cell", default="base")
    r.add_argument("--pilot", default="S0")
    r.add_argument("--seeds", default="0-9")
    r.add_argument("--track-every", type=int, default=2)
    r.set_defaults(fn=record)
    e = sub.add_parser("eval")
    e.add_argument("--profile", default=X.PROFILE)
    e.add_argument("--seeds", default="0-9")
    e.add_argument("--set", default="")
    e.add_argument("--times", default="300,600,900")
    e.set_defaults(fn=evaluate)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
