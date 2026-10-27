"""Find-and-serve study runner (docs/prereg/find_serve.md; search.py). One process, deterministic, resumable, sharded.

    python search_exp.py run --cells base --pilots S0,S1,FS,SL,S2,B0c,B6pos,B6true --seeds 0-4 --tag dev
    python search_exp.py run ... --part 0/2            # every 2nd task (run the other half elsewhere)
    python search_exp.py report --tag dev               # tables, the feasibility gate, paired SDs (DEVELOPMENT label)
    python search_exp.py tune-s0 --seeds 0-9            # S0* grid (altitude x spacing x orientation) on dev seeds
    python search_exp.py tune-b0c --seeds 0-19          # B0c altitude on dev seeds
    python search_exp.py picture --seed 0 --pilot FS --out ../docs/prereg/find_serve_dev.png

Seeds: development ONLY on search.seeds_dev (0-19). Any other seed needs --allow-eval AND a pre-registration that is no
longer marked DRAFT (the runner reads docs/prereg/find_serve.md); in Phase A the evaluation seeds are never run.
Scoring (the only place the truth is used): every second, a switched-on phone counts as served when it is ATTACHED
(heard by the drone's uplink this second) and the access scheme gives it its class's min rate; the attached phones share
the scenario's carrier (env.sc bandwidth = all people x 50 kHz) through make_dataset.access_rates (noma_opt, and oma_opt
on the same flight: NOMA stays visible). Coverage = served phone-seconds / (switched-on phones x T). Localisation is
scored every 10 s: correctly located = located (the tracker's own flag) AND estimate within search.score_error_m.
Outputs in results/search/<tag>/ (not committed): episodes_<part>.csv, timeline_<part>.csv.
"""
import argparse
import time
from pathlib import Path

import numpy as np
import pandas as pd

import make_dataset as md
import search as S
from uav_env import UAVEnv

HERE = Path(__file__).parent
OUT = HERE / "results" / "search"
PREREG = HERE.parent / "docs" / "prereg" / "find_serve.md"
PROFILE = "search_static_900"            # primary; search_static_300 = the 300 s arm
DEFAULT_PILOTS = "S0,S1,FS,SL,S2,B0c,B6pos,B6true"
EVERY = 10                                          # localisation scored every 10 s


def apply_cell(profile, cell):
    """The profile, then the cell's overrides (search.cells)."""
    md.apply_profile(profile)
    over = md.CFG["search"]["cells"][cell]
    md.deep_update(md.CFG, over)


def parse_seeds(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def prereg_is_draft():
    return (not PREREG.exists()) or ("DRAFT" in PREREG.read_text(encoding="utf-8").split("\n## ")[0])


def check_seeds(seeds, allow_eval):
    lo, hi = md.BASE_CFG["search"]["seeds_dev"]
    bad = [s for s in seeds if not lo <= s <= hi]
    if not bad:
        return
    if not allow_eval:
        raise SystemExit(f"seeds {bad[:5]}... are outside the development range {lo}-{hi}: refused (use --allow-eval "
                         "only after the pre-registration is frozen)")
    if prereg_is_draft():
        raise SystemExit("the pre-registration docs/prereg/find_serve.md is still a DRAFT: evaluation seeds refused")


# ---------------------------------------------------------------- scoring (truth side)
class Scorer:
    """Per-second service score on the truth (see the module docstring)."""

    def __init__(self, env, world):
        self.env, self.w = env, world
        self.sensor = S.UplinkSensor(world)
        self.B = env.sc["bandwidth_hz"]
        self.cov = {"noma_opt": [], "oma_opt": []}
        self.cov_env, self.att = [], []

    def served_share(self, env, p_w, info=None):
        """Served share per scheme and the attached share. With every switched-on phone attached, env.step has already
        served exactly this user set with these gains under env.access: its coverage is reused (SPEED; identical,
        test_scorer_reuses_env_service_exactly)."""
        w = self.w
        idx = w.transmitting(env)
        if not len(idx):
            return {k: 0.0 for k in self.cov}, 0.0
        att = np.isin(idx, self.sensor.measure(env).ids)
        pl, _, _ = w.link(idx[att], env.x, env.y, env.h)
        g = 10 ** (-pl[0] / 10)
        out = {}
        for scheme in self.cov:
            if not att.any():
                out[scheme] = 0.0
                continue
            if info is not None and att.all() and scheme == env.access:
                out[scheme] = float(info["coverage_access"])
                continue
            served = md.access_rates(g, p_w, env.noise_psd, self.B, env.min_rate[idx][att], scheme, eps=env.sic_eps,
                                     rescue=env.rescue[idx][att], rescue_first=env.rescue_first,
                                     return_info=True)[1]["served"]
            out[scheme] = float(served.sum()) / len(idx)
        return out, float(att.mean())

    def step(self, env, info):
        out, att = self.served_share(env, info["p_tx_w"], info)
        for k, v in out.items():
            self.cov[k].append(v)
        self.cov_env.append(info["coverage_access"])
        self.att.append(att)


def locate_row(tracker, env, world, t):
    """Localisation metrics at time t (truth side)."""
    s = tracker.summary()
    ids = s["ids"]
    on = world.transmitting(env)
    k = int(md.CFG["search"]["est"].get("track_every") or 1)
    on = on[on % k == 0]                                   # the tracked subset (k = 1: every phone)
    n_on = max(1, len(on))
    row = dict(t=int(t), heard=len(ids) / n_on)
    if not len(ids):
        return row | dict(located=0.0, correct=0.0, rescue_correct=0.0, med_err=np.nan, med_err_located=np.nan,
                          false_located=np.nan, calib=np.nan, **{f"correct_r{r}": 0.0 for r in SENS_RADII},
                          **{f"false_r{r}": np.nan for r in SENS_RADII})
    true = world.xy[ids]
    err = np.hypot(s["est"][:, 0] - true[:, 0], s["est"][:, 1] - true[:, 1])
    correct = s["located"] & (err <= float(md.CFG["search"]["score_error_m"]))
    n_resc = max(1, int(env.rescue[on].sum()))
    nl = int(s["located"].sum())
    return row | dict(located=nl / n_on, correct=float(correct.sum()) / n_on,
                      rescue_correct=float((correct & env.rescue[ids]).sum()) / n_resc,
                      med_err=float(np.median(err)),
                      med_err_located=float(np.median(err[s["located"]])) if nl else np.nan,
                      false_located=float((s["located"] & ~correct).sum()) / nl if nl else np.nan,
                      calib=float(tracker.hpd_contains(true).mean()),
                      **sensitivity(s, err, n_on))


SENS_RADII = (50, 75, 100)


def sensitivity(s, err, n_on):
    """Correctly located within r m (r = 50, 75, 100): the 90% HPD region is no larger than a circle of radius r, it is
    one connected mode, AND the estimate is within r m of the truth. r = 100 is the SECONDARY P1 metric (prereg
    section 12); 50 and 75 are reported without a pass mark. Also the false-located share at r (located at r but the
    estimate more than r m off, over the phones located at r)."""
    out = {}
    for r in SENS_RADII:
        loc = (s["area"] <= np.pi * r * r) & s["one_mode"]
        ok = loc & (err <= r)
        out[f"correct_r{r}"] = float(ok.sum()) / n_on
        out[f"false_r{r}"] = float((loc & ~ok).sum()) / int(loc.sum()) if loc.any() else np.nan
    return out


LOC_KEYS = (["t50", "t80", "auc", "final_correct", "final_located", "final_rescue_correct", "final_med_err",
             "final_calib", "final_false_located", "final_heard"]
            + [k for r in SENS_RADII for k in (f"final_correct_r{r}", f"final_false_r{r}", f"t80_r{r}", f"auc_r{r}")])


def first_time(tl, col, level):
    hit = tl[tl[col] >= level - 1e-12]
    return float(hit.t.iloc[0]) if len(hit) else np.nan


def run_episode(pilot_name, seed, listen=False, keep=False, score=True):
    """One episode under the CURRENT config (apply_cell first). Returns (row, timeline, extras).
    score=False (S0* tuning only): localisation metrics only; the env runs the cheap fixed NOMA scheme and no coverage
    is scored (the serving phase then plans with that scheme, so its spot may differ slightly)."""
    t0 = time.time()
    env = UAVEnv() if score else UAVEnv(access="noma")
    env.reset(seed=seed)
    world = S.prepare_env(env)
    pol = S.make_pilot(pilot_name)
    pol.reset(env)
    searching = S.is_search_pilot(pol)
    listener = S.Listener(env) if (listen and not searching) else None
    tracker = pol.tracker if searching else (listener.tracker if listener else None)
    scorer = Scorer(env, world)
    tl, path, done, info = [], [(env.x, env.y, env.h, "start")], False, {}
    while not done:
        if listener is not None:
            listener.listen()
        action = pol.act(env)
        if tracker is not None and env.t % EVERY == 0:
            tl.append(locate_row(tracker, env, world, env.t))
        _, _, term, trunc, info = env.step(action)
        if score:
            scorer.step(env, info)
        path.append((env.x, env.y, env.h, getattr(pol, "mode", "serve")))
        done = term or trunc
    if tracker is not None:                              # the last second's measurement, then the final score
        view = pol.view if searching else listener.view
        for m in view.measurements():
            tracker.ingest(m)
        tl.append(locate_row(tracker, env, world, env.t))
    T = env.T
    row = dict(seed=seed, pilot=pilot_name, T=int(T), n_users=int(env.sc["n_users"]), n_on=int(world.on.sum()),
               steps=int(env.t), survived=bool(env.t >= T),
               coverage_noma=float(np.sum(scorer.cov["noma_opt"]) / T) if score else np.nan,
               coverage_oma=float(np.sum(scorer.cov["oma_opt"]) / T) if score else np.nan,
               coverage_env=float(np.sum(scorer.cov_env) / T) if score else np.nan,
               attached=float(np.mean(scorer.att)) if score else np.nan,
               energy_wh=env.energy_used_j / 3600.0, battery_left_wh=env.energy_left_j / 3600.0,
               t_stop=getattr(pol, "t_stop", None), stop_reason=getattr(pol, "stop_reason", None))
    tl = pd.DataFrame(tl)
    if len(tl):
        last = tl.iloc[-1]
        row |= dict(t50=first_time(tl, "correct", 0.5), t80=first_time(tl, "correct", 0.8),
                    auc=float(np.trapezoid(tl.correct, tl.t) / max(tl.t.max(), 1)),
                    final_correct=float(last.correct), final_located=float(last.located),
                    final_rescue_correct=float(last.rescue_correct), final_med_err=float(last.med_err),
                    final_calib=float(last.calib), final_false_located=float(last.false_located),
                    final_heard=float(last.heard))
        for r in SENS_RADII:                             # r100 = the secondary P1 metric; 50 / 75 reported only
            row |= {f"final_correct_r{r}": float(last[f"correct_r{r}"]),
                    f"final_false_r{r}": float(last[f"false_r{r}"]),
                    f"t80_r{r}": first_time(tl, f"correct_r{r}", 0.8),
                    f"auc_r{r}": float(np.trapezoid(tl[f"correct_r{r}"], tl.t) / max(tl.t.max(), 1))}
    if not len(tl):                                     # same columns for every pilot (one CSV header fits all rows)
        row |= {k: np.nan for k in LOC_KEYS}
    row["time_s"] = round(time.time() - t0, 1)
    extras = dict(path=path, env=env, world=world, tracker=tracker, pilot=pol) if keep else None
    return row, tl, extras


# ---------------------------------------------------------------- commands
def _out(tag):
    d = OUT / tag
    d.mkdir(parents=True, exist_ok=True)
    return d


def run(a):
    seeds = parse_seeds(a.seeds)
    check_seeds(seeds, a.allow_eval)
    cells, pilots = a.cells.split(","), a.pilots.split(",")
    tasks = [(c, p, s) for c in cells for s in seeds for p in pilots]
    i, n = (int(x) for x in a.part.split("/"))
    tasks = tasks[i::n]
    out = _out(a.tag)
    ep, tlf = out / f"episodes_{i}of{n}.csv", out / f"timeline_{i}of{n}.csv"
    done = set()                                     # resume across EVERY part file of this tag (other splits too)
    parts = sorted(out.glob("episodes_*.csv"))
    if parts:
        have = read_episodes(parts)
        done = set(zip(have.profile, have.cell, have.pilot, have.seed.astype(int), strict=True))
    tasks = [t for t in tasks if (a.profile, *t) not in done]
    print(f"{len(tasks)} episodes -> {ep}", flush=True)
    t0 = time.time()
    for k, (cell, pilot, seed) in enumerate(tasks, 1):
        apply_cell(a.profile, cell)
        row, tl, _ = run_episode(pilot, seed, listen=a.listen)
        row = dict(profile=a.profile, cell=cell, **row)
        pd.DataFrame([row]).to_csv(ep, mode="a", header=not ep.exists(), index=False)
        if len(tl):
            tl = tl.assign(profile=a.profile, cell=cell, pilot=pilot, seed=seed)
            tl.to_csv(tlf, mode="a", header=not tlf.exists(), index=False)
        print(f"  {k}/{len(tasks)} {cell} {pilot} seed {seed}: cov {row['coverage_noma']:.3f} "
              f"correct {row.get('final_correct', np.nan):.3f} t80 {row.get('t80', np.nan)} "
              f"({row['time_s']:.0f} s; total {(time.time() - t0) / 60:.1f} min)", flush=True)


def read_episodes(paths):
    """Every episodes CSV of a tag as one table. Files written before 2026-10-27 may mix row widths (a reference pilot
    first wrote a short header, search pilots then appended longer rows): each row is read with the header of ITS width
    (the key order is fixed by run_episode; the full header comes from any file whose first row was a search pilot)."""
    import csv
    heads = {}
    for f in paths:
        with open(f, newline="", encoding="utf-8") as fh:
            h = next(csv.reader(fh))
            heads.setdefault(len(h), h)
    rows = []
    for f in paths:
        with open(f, newline="", encoding="utf-8") as fh:
            r = csv.reader(fh)
            next(r)
            for line in r:
                h = heads.get(len(line))
                if h is None:
                    raise ValueError(f"{f}: a row with {len(line)} fields matches no known header")
                rows.append(dict(zip(h, line, strict=True)))
    df = pd.DataFrame(rows).replace("", np.nan)
    for c in df.columns:
        try:
            df[c] = pd.to_numeric(df[c])
        except (ValueError, TypeError):
            pass
    return df


def load(tag):
    d = OUT / tag
    eps = sorted(d.glob("episodes_*.csv"))
    if not eps:
        raise SystemExit(f"no episodes in {d}")
    df = read_episodes(eps).drop_duplicates(["profile", "cell", "pilot", "seed"])
    tls = sorted(d.glob("timeline_*.csv"))
    tl = pd.concat([pd.read_csv(p) for p in tls], ignore_index=True) if tls else pd.DataFrame()
    return df, tl


def ci(x):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 2:
        return (float(x.mean()) if len(x) else np.nan), np.nan
    return float(x.mean()), float(1.96 * x.std(ddof=1) / np.sqrt(len(x)))


def fmt(x, k=3):
    m, h = ci(x)
    return "n/a" if not np.isfinite(m) else (f"{m:.{k}f}" if not np.isfinite(h) else f"{m:.{k}f} +/- {h:.{k}f}")


def report(a):
    df, _ = load(a.tag)
    lo, hi = md.BASE_CFG["search"]["seeds_dev"]
    dev = df.seed.between(lo, hi).all()
    seeds = sorted(int(s) for s in df.seed.unique())
    lines = [f"# Find-and-serve {f'DEVELOPMENT runs (seeds {seeds}): NOT RESULTS' if dev else 'runs'}", ""]
    for (prof, cell), d in df.groupby(["profile", "cell"], sort=False):
        lines += [f"## {prof}, cell `{cell}` ({d.seed.nunique()} scenarios, T = {int(d['T'].iloc[0])} s)", "",
                  "| pilot | coverage NOMA | coverage OMA | correct 100 m (end) | false 100 m | AUC 100 m "
                  "| correct 50 m (end) | false-located | calibration | median error m | energy Wh | s/flight |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for p, e in d.groupby("pilot", sort=False):
            g = lambda k, e=e: e[k] if k in e else pd.Series(dtype=float)  # noqa: E731
            lines.append(f"| {p} | {fmt(e.coverage_noma)} | {fmt(e.coverage_oma)} | {fmt(g('final_correct_r100'))} "
                         f"| {fmt(g('final_false_r100'), 2)} | {fmt(g('auc_r100'))} | {fmt(g('final_correct'))} "
                         f"| {fmt(g('final_false_located'), 2)} | {fmt(g('final_calib'), 2)} "
                         f"| {fmt(g('final_med_err'), 0)} | {fmt(e.energy_wh, 1)} | {e.time_s.mean():.0f} |")
        lines += [""] + paired_block(d, float(d["T"].iloc[0])) + [""]
    text = "\n".join(lines)
    print(text)
    (OUT / a.tag / "report.md").write_text(text, encoding="utf-8")


def n_for_bound(mean, sd, bound, alpha_z=1.645, power_z=0.84):
    """Scenarios needed so that the one-sided 95% lower bound of a mean is above `bound` with 80% power, if the true
    mean and SD are the development ones (normal approximation): n = ((z_a + z_b) SD / (mean - bound))^2."""
    if not (np.isfinite(mean) and np.isfinite(sd)) or mean <= bound:
        return np.inf
    return int(np.ceil(((alpha_z + power_z) * sd / (mean - bound)) ** 2))


def paired_block(d, T):
    """Pre-registration quantities on these runs (development: the gate, paired SDs and the n they imply)."""
    piv = d.pivot_table(index="seed", columns="pilot", values="coverage_noma")
    t80 = d.pivot_table(index="seed", columns="pilot", values="t80", dropna=False)
    t50 = d.pivot_table(index="seed", columns="pilot", values="t50", dropna=False)
    out = []
    if "S0" in t80:
        reach = np.isfinite(t80["S0"]).mean()
        reach50 = np.isfinite(t50["S0"]).mean()
        out.append(f"- feasibility gate (50 m standard): S0 reaches 80% correctly located within {T:.0f} s in "
                   f"{reach:.0%} of scenarios (gate >= ~70%); 50% in {reach50:.0%}")
    if "auc_r100" in d and {"S0", "S1"} <= set(d.pilot):
        auc = d.pivot_table(index="seed", columns="pilot", values="auc_r100")
        r = auc["S1"] - auc["S0"]
        out.append(f"- P1 (secondary): AUC of correctly-located-within-100 m, S1 - S0: mean {r.mean():+.3f}, "
                   f"SD {r.std(ddof=1):.3f}; S1 {auc['S1'].mean():.3f} vs S0 {auc['S0'].mean():.3f}; "
                   f"ratio of means {auc['S1'].mean() / max(auc['S0'].mean(), 1e-9):.2f} (n {len(r)})")
        for bound in (0.0, 0.02):
            out.append(f"  - n for a lower 95% bound of S1 - S0 > {bound:+.2f} with 80% power: "
                       f"{n_for_bound(r.mean(), r.std(ddof=1), bound)}")
        if "auc_r50" in d:
            a50 = d.pivot_table(index="seed", columns="pilot", values="auc_r50")
            r50 = a50["S1"] - a50["S0"]
            out.append(f"  - (50 m, no pass mark) S1 - S0: mean {r50.mean():+.3f}, SD {r50.std(ddof=1):.3f}")
    if {"FS", "B0c", "B6pos"} <= set(piv):
        den = piv["B6pos"] - piv["B0c"]
        G = (piv["FS"] - piv["B0c"]) / den.where(den.abs() > 1e-9)
        out.append(f"- P2 (PRIMARY) gap closure G = (FS - B0c) / (B6pos - B0c): mean {G.mean():.3f}, "
                   f"SD {G.std(ddof=1):.3f}, min {G.min():.3f} (B6pos - B0c mean {den.mean():.3f}; "
                   f"n {G.notna().sum()})")
        for bound in (0.25, 0.5, 0.6):
            out.append(f"  - n for a lower 95% bound of G > {bound:.2f} with 80% power: "
                       f"{n_for_bound(G.mean(), G.std(ddof=1), bound)}")
        num, dd = (piv["FS"] - piv["B0c"]).to_numpy(), den.to_numpy()
        ok = np.isfinite(num) & np.isfinite(dd)
        num, dd = num[ok], dd[ok]
        Gp = num.sum() / dd.sum()
        rng = np.random.default_rng(0)
        b = rng.integers(0, len(num), size=(10000, len(num)))
        with np.errstate(divide="ignore", invalid="ignore"):     # a resample can have no gap at all (control C3)
            boot = num[b].sum(1) / dd[b].sum(1)
        out.append(f"- P2 pooled gap closure sum(FS - B0c) / sum(B6pos - B0c): {Gp:.3f}, bootstrap 5% quantile "
                   f"{np.quantile(boot, 0.05):.3f}, 95% {np.quantile(boot, 0.95):.3f} (n {len(num)}; 10,000 resamples)")
        for nn in (40, 80):                          # what the bound would be with nn scenarios like these
            bb = rng.integers(0, len(num), size=(10000, nn))
            with np.errstate(divide="ignore", invalid="ignore"):
                q = np.quantile(num[bb].sum(1) / dd[bb].sum(1), 0.05)
            out.append(f"  - with n = {nn} scenarios like these: expected 5% bootstrap bound ~{q:.3f}")
        for x, y in (("FS", "B0c"), ("FS", "B6pos"), ("FS", "SL"), ("FS", "S2"), ("FS", "S0"), ("B6true", "B6pos")):
            if {x, y} <= set(piv):
                dd = piv[x] - piv[y]
                out.append(f"- coverage {x} - {y}: mean {dd.mean():+.4f}, SD {dd.std(ddof=1):.4f}")
    if {"coverage_noma", "coverage_oma"} <= set(d):
        for pl, e in d.groupby("pilot", sort=False):
            dd = e.coverage_noma - e.coverage_oma
            out.append(f"- NOMA - OMA (same flights), {pl}: mean {dd.mean():+.4f}, SD {dd.std(ddof=1):.4f}")
    return out


def tune_s0(a):
    seeds = parse_seeds(a.seeds)
    check_seeds(seeds, False)
    out = _out(a.tag)
    f = out / f"tune_s0_{a.profile}.csv"
    have = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=["pilot", "seed"])
    done = set(zip(have.pilot, have.seed, strict=True))
    names = a.variants.split(";") if a.variants else [f"S0:h={h},s={sp},o={o}" for h in (50, 80, 120)
                                                      for sp in (400, 700, 1000) for o in ("x", "y")]
    for name in names:
        for seed in seeds:
            if (name, seed) in done:
                continue
            apply_cell(a.profile, "base")
            md.CFG["search"]["est"]["track_every"] = a.track_every
            row, _, _ = run_episode(name, seed, score=False)
            pd.DataFrame([row]).to_csv(f, mode="a", header=not f.exists(), index=False)
            print(f"  {name} seed {seed}: auc {row['auc']:.3f} correct {row['final_correct']:.3f} "
                  f"t80 {row['t80']} t50 {row['t50']} ({row['time_s']:.0f} s)", flush=True)
    df = pd.read_csv(f)
    g = df.groupby("pilot").agg(auc=("auc", "mean"), correct=("final_correct", "mean"),
                                reach50=("t50", lambda x: np.isfinite(x).mean()),
                                reach80=("t80", lambda x: np.isfinite(x).mean()), n=("seed", "count"))
    print(g.sort_values(["auc", "correct"], ascending=False).to_string())


def tune_b0c(a):
    seeds = parse_seeds(a.seeds)
    check_seeds(seeds, False)
    out = _out(a.tag)
    f = out / f"tune_b0c_{a.profile}.csv"
    have = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=["pilot", "seed"])
    done = set(zip(have.pilot, have.seed, strict=True))
    for h in md.BASE_CFG["baselines"]["altitude_levels_m"]:
        name = f"B0c:h={h}"
        for seed in seeds:
            if (name, seed) in done:
                continue
            apply_cell(a.profile, "base")
            row, _, _ = run_episode(name, seed)
            pd.DataFrame([row]).to_csv(f, mode="a", header=not f.exists(), index=False)
    df = pd.read_csv(f)
    print(df.groupby("pilot").coverage_noma.agg(["mean", "std", "count"]).sort_values("mean").to_string())


def picture(a):
    check_seeds([a.seed], False)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Rectangle
    apply_cell(a.profile, a.cell)
    row, tl, ex = run_episode(a.pilot, a.seed, keep=True)
    env, world, tr = ex["env"], ex["world"], ex["tracker"]
    s = tr.summary()
    fig, ax = plt.subplots(figsize=(8.6, 8))
    L = env.L
    for x0, y0, x1, y1 in env.boxes:
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fc="#b9b9b9", ec="#7a7a7a", lw=0.8, zorder=1))
    for x0, y0, x1, y1 in env.true_boxes[len(env.boxes):]:
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fc="none", ec="#c0392b", ls="--", lw=1.2, zorder=1))
    off = ~world.on
    ax.scatter(world.xy[off, 0], world.xy[off, 1], s=4, c="#d5d5d5", lw=0, zorder=2, label="person, phone off")
    ax.scatter(world.xy[world.on, 0], world.xy[world.on, 1], s=5, c="#555555", lw=0, zorder=3,
               label="person, phone on (truth)")
    loc = s["located"]
    r = np.sqrt(s["area"] / np.pi)
    for (x, y), rr, ok in zip(s["est"], r, loc, strict=True):
        if ok or rr <= 150:
            ax.add_patch(Circle((x, y), rr, fc="none", ec="#1baf7a" if ok else "#eb6834", lw=0.6, alpha=0.8, zorder=4))
    ax.scatter(s["est"][~loc, 0], s["est"][~loc, 1], s=7, c="#eb6834", marker="x", lw=0.7, zorder=5,
               label="estimate, not located")
    ax.scatter(s["est"][loc, 0], s["est"][loc, 1], s=9, c="#1baf7a", zorder=6,
               label="estimate, located (circle = 90% region)")
    P = np.array([p[:3] for p in ex["path"]], dtype=float)
    modes = [p[3] for p in ex["path"]]
    srch = np.array([m == "search" for m in modes])
    ax.plot(P[:, 0], P[:, 1], c="#2a78d6", lw=1.6, zorder=7, label="drone path")
    if srch.any():
        k = int(np.flatnonzero(srch)[-1])
        ax.plot(P[k, 0], P[k, 1], "s", c="#2a78d6", ms=7, zorder=8, label=f"search ends (t = {k} s)")
    ax.plot(P[0, 0], P[0, 1], "o", c="#2a78d6", ms=7, zorder=8)
    ax.plot(P[-1, 0], P[-1, 1], "*", c="#08306b", ms=14, zorder=8, label="drone at the end")
    ax.set_xlim(0, L); ax.set_ylim(0, L); ax.set_aspect("equal")
    ax.set_xlabel("x (m)"); ax.set_ylabel("y (m)")
    ax.set_title(f"DEVELOPMENT run (not a result): {a.pilot}, seed {a.seed}, cell {a.cell}\n"
                 f"correctly located {row['final_correct']:.0%} of {row['n_on']} phones on, "
                 f"coverage NOMA {row['coverage_noma']:.3f} / OMA {row['coverage_oma']:.3f}", fontsize=10)
    ax.legend(loc="upper left", fontsize=7, framealpha=0.9)
    ax.text(0.99, 0.01, "grey boxes: known buildings; red dashed: hidden buildings (truth only)",
            transform=ax.transAxes, ha="right", va="bottom", fontsize=7, color="#555555")
    fig.tight_layout()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(a.out, dpi=150)
    print(f"saved {a.out}: {row}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--profile", default=PROFILE)
    r.add_argument("--cells", default="base")
    r.add_argument("--pilots", default=DEFAULT_PILOTS)
    r.add_argument("--seeds", default="0-4")
    r.add_argument("--part", default="0/1")
    r.add_argument("--tag", default="dev")
    r.add_argument("--listen", action="store_true", help="passive localisation metrics for non-search pilots")
    r.add_argument("--allow-eval", action="store_true")
    r.set_defaults(fn=run)
    q = sub.add_parser("report")
    q.add_argument("--tag", default="dev")
    q.set_defaults(fn=report)
    for name, fn, seeds in (("tune-s0", tune_s0, "0-9"), ("tune-b0c", tune_b0c, "0-19")):
        t = sub.add_parser(name)
        t.add_argument("--profile", default=PROFILE)
        t.add_argument("--seeds", default=seeds)
        t.add_argument("--tag", default="tune")
        t.add_argument("--track-every", type=int, default=4, help="tune-s0: follow every k-th phone ID only")
        t.add_argument("--variants", default="", help="tune-s0: pilot names separated by ;")
        t.set_defaults(fn=fn)
    p = sub.add_parser("picture")
    p.add_argument("--profile", default=PROFILE)
    p.add_argument("--cell", default="base")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--pilot", default="FS")
    p.add_argument("--out", default=str(HERE.parent / "docs" / "prereg" / "find_serve_dev.png"))
    p.set_defaults(fn=picture)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
