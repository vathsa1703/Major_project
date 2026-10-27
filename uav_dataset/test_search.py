"""Tests of the find-and-serve machinery (search.py, search_exp.py). Small scenarios, profile search_static_900."""
import copy
import math
from pathlib import Path

import numpy as np
import pytest

import make_dataset as md
import search as S
import search_exp as X
from uav_env import UAVEnv

SMALL = {"n_users": 100}
HERE = Path(__file__).parent


@pytest.fixture(autouse=True)
def _restore_profile():
    yield
    md.apply_profile(None)


def fresh(cell="base", seed=3, overrides=SMALL):
    X.apply_cell("search_static_900", cell)
    env = UAVEnv(scenario_overrides=overrides)
    env.reset(seed=seed)
    world = S.prepare_env(env)
    return env, world


# ---------------------------------------------------------------- maths helpers
def test_log_ndtr_matches_erfc():
    z = np.concatenate([np.linspace(-37, 8, 400), [0.0]])
    ref = np.array([math.log(0.5 * math.erfc(-v / math.sqrt(2))) for v in z])
    got = S.log_ndtr(z)
    assert np.allclose(got, ref, rtol=1e-6, atol=1e-9)


def test_dpl_dr_matches_finite_difference():
    md.apply_profile("search_static_900")
    r = np.array([20.0, 100.0, 300.0, 900.0])
    for h in (50.0, 120.0):
        def pl(rr, h=h):
            return -10 * np.log10(md.channel_gain(np.atleast_1d(rr), np.zeros(1), np.zeros(1), np.zeros(1),
                                                  np.array([h]))[0])

        fd = np.array([(pl(x + 0.01) - pl(x - 0.01))[0] / 0.02 for x in r])
        assert np.allclose(S.dpl_dr(r, h), fd, rtol=1e-4, atol=1e-6)


# ---------------------------------------------------------------- the truth side
def test_rss_equals_downlink_path_loss_plus_23_dbm_when_noise_is_off():
    env, world = fresh("c1_clean")
    assert world.los_f is None and world.link_f is None and world.ff is None and not world.ground.any()
    sensor = S.UplinkSensor(world)
    for x, y, h in ((1000.0, 1000.0, 150.0), (300.0, 1700.0, 60.0)):
        env.x, env.y, env.h = x, y, h
        m = sensor.measure(env)
        g = md.channel_gain(world.xy[m.ids, 0], world.xy[m.ids, 1], np.array([x]), np.array([y]), np.array([h]),
                            env.true_boxes)[0]
        assert np.allclose(m.rss, 23.0 + 10 * np.log10(g), atol=1e-4)
        # with every part off the world IS the textbook channel of the true buildings, bit for bit
        on = world.transmitting(env)
        gw = world.gains(world.xy[on, 0], world.xy[on, 1], np.array([x]), np.array([y]), np.array([h]))
        gc = md.channel_gain(world.xy[on, 0], world.xy[on, 1], np.array([x]), np.array([y]), np.array([h]),
                             env.true_boxes)
        assert np.array_equal(gw, gc)


def test_detection_threshold():
    env, world = fresh("base")
    sensor = S.UplinkSensor(world)
    assert sensor.thr == pytest.approx(-174 + 10 * np.log10(1.08e6) + 7 + 0)
    env.x, env.y, env.h = 200.0, 200.0, 50.0
    m = sensor.measure(env)
    idx = world.transmitting(env)
    pl, _, _ = world.link(idx, env.x, env.y, env.h)
    rss = 23.0 - pl[0] + world.sigma_ff * world.ff[env.t, idx]
    assert set(m.ids.tolist()) == set(idx[rss >= sensor.thr].tolist())
    assert 0 < len(m.ids) <= len(idx)


def test_uplink_and_downlink_share_one_truth():
    env, world = fresh("base")
    assert env.truth_hook is not None and len(env.true_boxes) == len(env.boxes) + 4
    xy, _, _ = env.users_now()
    X_, Y_, H_ = np.array([500.0, 1500.0]), np.array([700.0, 1200.0]), np.array([100.0, 250.0])
    g_env = env.gains(xy[:, 0], xy[:, 1], X_, Y_, H_, model="true")
    pl, _, _ = world.link(world.transmitting(env), X_, Y_, H_)
    assert np.allclose(g_env, 10 ** (-pl / 10))
    # a link blocked by a HIDDEN building only: the extra loss is in the truth, not in the planner's nominal model
    hidden = env.true_boxes[len(env.boxes):]
    on = world.transmitting(env)
    blk_h = md.link_blocked(world.xy[on, 0], world.xy[on, 1], X_[:1], Y_[:1], hidden)[0]
    blk_k = md.link_blocked(world.xy[on, 0], world.xy[on, 1], X_[:1], Y_[:1], env.boxes)[0]
    only = blk_h & ~blk_k
    if only.any():
        g_nom = env.gains(xy[:, 0], xy[:, 1], X_[:1], Y_[:1], H_[:1], model="nominal")[0]
        assert np.all(g_env[0][only] < g_nom[only] * 10 ** (-1.0))      # >= 10 dB below the textbook
    # people with the phone off are not in the env's users (the network serves phones)
    assert len(xy) == world.on.sum()


def test_directional_field_correlation_decays_with_angle():
    rng = np.random.default_rng(0)
    n, scale = 6000, 0.1
    f = S.DirectionalField(n, 3, scale, 64, rng)
    idx = np.arange(n)

    def at(theta):
        u = np.array([np.cos(theta), np.sin(theta), 0.0])
        return f.at(idx, *(np.full((1, n), c) for c in u))[0]

    a = at(0.0)
    assert np.var(a) == pytest.approx(1.0, abs=0.08)
    assert np.array_equal(a, at(0.0))                                       # the same direction: the same value
    for ang, tol in ((0.03, 0.05), (0.1, 0.05), (0.3, 0.05)):
        c = np.corrcoef(a, at(ang))[0, 1]
        assert c == pytest.approx(np.exp(-2 * np.sin(ang / 2) / scale), abs=tol)


def test_ground_shadowing_reuses_the_mismatch_shadow_field():
    env, world = fresh("base")
    c = md.CFG["search"]
    z = md.ShadowField(env.scenario_seed, env.L, c["ground_corr_m"], 0.25, draw=c["rng_stream"]).at(
        world.xy[:, 0], world.xy[:, 1])
    assert np.allclose(world.ground, c["sigma_ground_db"] * z)


def test_los_state_follows_al_hourani_and_is_consistent():
    env, world = fresh("base", overrides={"n_users": 1000})
    idx = world.transmitting(env)
    rng = np.random.default_rng(1)
    X_, Y_ = rng.uniform(0, env.L, 40), rng.uniform(0, env.L, 40)
    H_ = rng.uniform(50, 300, 40)
    _, los, d = world.link(idx, X_, Y_, H_)
    theta = np.degrees(np.arcsin(H_[:, None] / d))
    p = md.p_los_al_hourani(theta)
    assert abs(los.mean() - p.mean()) < 0.02
    for lo, hi in ((0, 10), (10, 30), (30, 90)):
        sel = (theta >= lo) & (theta < hi)
        assert abs(los[sel].mean() - p[sel].mean()) < 0.04
    pl1, los1, _ = world.link(idx, X_[:3], Y_[:3], H_[:3])
    pl2, los2, _ = world.link(idx, X_[:3], Y_[:3], H_[:3])
    assert np.array_equal(pl1, pl2) and np.array_equal(los1, los2)          # coming back: the same channel


def test_phones_on_are_nested_and_seeded():
    a = S.phones_on(5, 1000, 0.3)
    b = S.phones_on(5, 1000, 0.6)
    assert np.all(b[a]) and abs(b.mean() - 0.6) < 0.05
    assert np.array_equal(b, S.phones_on(5, 1000, 0.6))
    assert not np.array_equal(b, S.phones_on(6, 1000, 0.6))


def test_placebo_shuffles_rss_across_ids_only():
    env, world = fresh("base")
    env.x, env.y, env.h = 900.0, 900.0, 120.0
    m0 = S.UplinkSensor(world).measure(env)
    md.CFG["search"]["placebo"] = True
    m1 = S.UplinkSensor(world).measure(env)
    assert np.array_equal(m0.ids, m1.ids)
    assert np.array_equal(np.sort(m0.rss), np.sort(m1.rss)) and not np.array_equal(m0.rss, m1.rss)


# ---------------------------------------------------------------- the estimator
def synthetic(tracker, xy, spots, boxes=None):
    """Feed noiseless textbook measurements of phones xy (k, 2) from drone spots (x, y, h)."""
    for t, (x, y, h) in enumerate(spots):
        g = md.channel_gain(xy[:, 0], xy[:, 1], np.array([x]), np.array([y]), np.array([h]), boxes)[0]
        rss = (23.0 + 10 * np.log10(g)).astype(np.float32)
        tracker.ingest(S.Measurement(t, x, y, h, np.arange(len(xy)), rss, None))


def test_noise_off_three_spots_locate_within_one_grid_cell():
    """The pure maths: textbook truth, a near-noiseless Gaussian estimator, no tempering / outlier floor, three spots
    around the phone (not on one line): the estimate lands within one grid cell."""
    md.apply_profile("search_static_900")
    e = md.CFG["search"]["est"]
    e.update(likelihood="gaussian", sigma_link_db=0.3, sigma_offset_db=0.3, angle_corr_rad=None, outlier_prob=0.0,
             temperature=1.0, blocked_prob=0.0)
    md.CFG["search"]["sigma_ff_db"] = 0.0
    tr = S.PhoneTracker(2000.0)
    truth = np.array([[733.0, 1210.0]])
    synthetic(tr, truth, [(600.0, 1100.0, 60.0), (900.0, 1250.0, 60.0), (700.0, 1400.0, 60.0)])
    s = tr.summary()
    err = np.hypot(*(s["est"] - truth).T)
    assert np.all(err <= e["grid_m"]), err


def test_posterior_narrows_with_more_measurements():
    """Default (realistic) estimator, noiseless textbook data from spots on a circle around the phone: the 90% region
    and the spread shrink as spots are added."""
    md.apply_profile("search_static_900")
    tr = S.PhoneTracker(2000.0)
    truth = np.array([[800.0, 1100.0]])
    ang = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    path = [(900.0 + 350 * np.cos(a), 1000.0 + 350 * np.sin(a), 100.0) for a in ang]
    areas, traces = [], []
    for k in range(16):
        synthetic(tr, truth, path[k:k + 1])
        if k in (1, 3, 7, 15):
            s = tr.summary()
            areas.append(s["area"][0]); traces.append(np.trace(s["cov"][0]))
    assert traces[-1] < 0.5 * traces[0] and areas[-1] < 0.5 * areas[0], (traces, areas)
    assert traces[-1] <= min(traces) + 1e-9


def test_negative_information_only_for_seen_phones():
    md.apply_profile("search_static_900")
    tr = S.PhoneTracker(2000.0)
    tr.ingest(S.Measurement(0, 500.0, 500.0, 100.0, np.array([7]), np.array([-90.0], np.float32), None))
    tr.ingest(S.Measurement(1, 900.0, 500.0, 100.0, np.array([], int), np.array([], np.float32), None))
    assert tr.ids == [7]                                    # an ID never heard gets no row
    s = tr.summary()
    assert s["area"][0] > 0


def test_tracker_memory_budget():
    md.apply_profile("search_static_900")
    tr = S.PhoneTracker(2000.0)
    tr._new_rows(list(range(600)))
    mb = sum(b.nbytes for b in tr.blocks) / 1e6
    assert mb <= 80, mb


def _noisy_case(lik_table):
    md.apply_profile("search_static_900")
    md.CFG["search"]["est"]["lik_table"] = lik_table
    rng = np.random.default_rng(4)
    truth = rng.uniform(300, 1700, size=(12, 2))
    ang = np.linspace(0, 4 * np.pi, 60)
    path = [(1000 + (200 + 8 * k) * np.cos(a), 1000 + (200 + 8 * k) * np.sin(a), 80.0) for k, a in enumerate(ang)]
    noise = rng.normal(0, 3.0, size=(len(path), len(truth))).astype(np.float32)
    tr = S.PhoneTracker(2000.0)
    for t, (x, y, h) in enumerate(path):
        g = md.channel_gain(truth[:, 0], truth[:, 1], np.array([x]), np.array([y]), np.array([h]))[0]
        rss = (23.0 + 10 * np.log10(g)).astype(np.float32) + noise[t]
        tr.ingest(S.Measurement(t, x, y, h, np.arange(len(truth)), rss, None))
        if t % 10 == 9:
            tr.summary()
    return tr.summary()


def test_fast_path_matches_the_slow_path():
    """The tabulated spot likelihood (est.lik_table, the speed path) gives the same estimates, areas and located flags
    as the exact formula on a small noisy case."""
    fast, slow = _noisy_case(True), _noisy_case(False)
    dm = np.hypot(*(fast["mean"] - slow["mean"]).T)                 # the posterior means agree for every phone ...
    assert dm.max() < 2.0, dm
    d = np.hypot(*(fast["est"] - slow["est"]).T)                    # ... the mode estimate of a FLAT posterior may
    assert np.median(d) < 1.0 and np.all(d[slow["located"]] < 2.0)  # follow a peak cell that switches; located: same
    assert np.allclose(fast["area"], slow["area"], rtol=0.05, atol=400)
    assert np.array_equal(fast["located"], slow["located"])


def test_likelihood_table_matches_the_exact_formula():
    md.apply_profile("search_static_900")
    for lik, pb in (("mixture", 0.0), ("gaussian", 0.0), ("mixture", 0.2), ("gaussian", 0.2)):
        md.CFG["search"]["est"].update(likelihood=lik, blocked_prob=pb)
        tr = S.PhoneTracker(2000.0)
        m = tr.model(700.0, 1100.0, 120.0)
        rbar = np.array([-80.0, -95.0, -104.0])
        s = np.array([4.5, 4.9, 4.9])
        tr.use_table = False
        exact = tr._loglik(m, rbar, s)
        tr.use_table = True
        tab = tr._spot_loglik(m, rbar, s)
        d = np.abs(exact - tab)
        assert d.mean() < 0.01 and d.max() < 0.15, (lik, d.mean(), d.max())


def test_a_hover_location_is_counted_once():
    """Hovering longer does not make the posterior more confident about a phone already counted there."""
    md.apply_profile("search_static_900")
    md.CFG["search"]["sigma_ff_db"] = 0.0
    tr = S.PhoneTracker(2000.0)
    truth = np.array([[900.0, 1300.0]])
    synthetic(tr, truth, [(500.0, 500.0, 100.0), (1500.0, 600.0, 100.0)])
    synthetic(tr, truth, [(1000.0, 1000.0, 100.0)] * 5)
    a = tr.summary()["area"][0]
    synthetic(tr, truth, [(1000.0, 1000.0, 100.0)] * 20)
    assert tr.summary()["area"][0] == pytest.approx(a)


# ---------------------------------------------------------------- leakage guards
PILOTS = ("S0", "S1", "FS", "SL", "S2")


def drive(env, pilot, steps):
    acts = []
    for _ in range(steps):
        a = pilot.act(env)
        acts.append(a)
        env.step(a)
    return np.array(acts)


def test_search_view_is_a_whitelist():
    env, _ = fresh("base")
    v = S.SearchView.of(env)
    for k in ("P", "users", "min_rate", "rescue", "sc", "true_boxes", "evaluate", "evaluate_users", "gains",
              "search_world", "active"):
        with pytest.raises(AttributeError):
            getattr(v, k)
    assert v.x == env.x and v.L == env.L and np.array_equal(v.known_boxes, env.boxes)


@pytest.mark.parametrize("name", PILOTS)
def test_pilots_never_read_the_hidden_truth(name):
    """Scramble every true position (and the classes and bandwidth) right before a decision: the decision is the
    same as on an untouched copy, because a search pilot only reads its measurements."""
    env, world = fresh("base")
    p = S.make_pilot(name)
    p.reset(env)
    drive(env, p, 19)
    for m in p.view.measurements():                       # t = 19 measured
        p.tracker.ingest(m)
    env.step(p.decide(p.view))                            # now t = 20, a decision time
    twin = copy.deepcopy(p)                               # copies the env inside its view too (untouched)
    for m in p.view.measurements():
        p.tracker.ingest(m)
    for m in twin.view.measurements():
        twin.tracker.ingest(m)
    rng = np.random.default_rng(0)
    env.P[:] = rng.uniform(0, env.L, size=env.P.shape[1:])[None]
    env.min_rate = rng.permutation(env.min_rate)
    env.rescue = rng.permutation(env.rescue)
    env.sc["bandwidth_hz"] *= 7
    world.xy[:] = rng.uniform(0, env.L, size=world.xy.shape)
    a1, a2 = p.decide(p.view), twin.decide(twin.view)
    assert np.array_equal(a1, a2) and p.target == twin.target


@pytest.mark.parametrize("name", PILOTS)
def test_record_and_replay_gives_the_same_actions(name):
    env, _ = fresh("base")
    p = S.make_pilot(name)
    p.reset(env)
    acts = drive(env, p, 45)
    log = p.view.log
    rv = S.ReplayView(log)
    q = S.make_pilot(name)
    rv.goto(0)
    q.start(rv)
    for k in range(len(acts)):
        rv.goto(k)
        assert np.array_equal(q.step(rv), acts[k]), k


def test_belief_ignores_true_classes_and_bandwidth():
    env, _ = fresh("base")
    v = S.SearchView.of(env)
    xy = np.array([[500.0, 500.0], [520.0, 480.0], [1400.0, 1500.0], [1410.0, 1490.0]])
    X_, Y_, H_ = np.array([500.0, 1400.0]), np.array([500.0, 1500.0]), np.array([100.0, 100.0])
    c0 = v.evaluate_belief(xy, X_, Y_, H_, env.p_max_w)
    env.min_rate = env.min_rate[::-1].copy()
    env.sc["bandwidth_hz"] *= 3
    assert np.array_equal(c0, v.evaluate_belief(xy, X_, Y_, H_, env.p_max_w))


def test_determinism_by_seed():
    runs = []
    for _ in range(2):
        env, _ = fresh("base")
        p = S.make_pilot("FS")
        p.reset(env)
        acts = drive(env, p, 25)
        runs.append((acts, p.tracker.summary()["est"]))
    assert np.array_equal(runs[0][0], runs[1][0]) and np.array_equal(runs[0][1], runs[1][1])


# ---------------------------------------------------------------- scoring and the runner
def test_scorer_equals_env_coverage_when_every_phone_is_attached():
    env, world = fresh("c1_clean")
    sc = X.Scorer(env, world)
    env.x, env.y, env.h = 1000.0, 1000.0, 300.0
    out, att = sc.served_share(env, env.p_max_w)
    if att == 1.0:
        xy, mr, rs = env.users_now()
        g = env.gains(xy[:, 0], xy[:, 1], np.array([env.x]), np.array([env.y]), np.array([env.h]), "true")[0]
        served = env.access_rates(g, env.p_max_w, return_info=True, min_rate=mr, rescue=rs)[1]["served"]
        assert out["noma_opt"] == pytest.approx(served.mean())
    else:
        pytest.skip("not every phone attached from this spot")


def test_screened_b6_references_agree_with_the_unscreened_ones_on_a_full_evaluation():
    """At a full evaluation (t = 0) the screened references choose exactly what B6 / B6true choose."""
    import baselines as bl
    for screened, plain in ((S.B6Positions(), bl.B6GridAltitude()), (S.B6TrueScreened(), bl.B6True())):
        env, _ = fresh("base")
        screened.reset(env)
        plain.reset(env)
        screened.plan(env)
        plain.plan(env)
        assert np.allclose(screened.target, plain.target)


def test_scorer_reuses_env_service_exactly():
    env, world = fresh("c1_clean", seed=5, overrides={"n_users": 20})
    p = S.make_pilot("B0c")
    p.reset(env)
    for _ in range(3):
        _, _, _, _, info = env.step(p.act(env))
        a, att = X.Scorer(env, world).served_share(env, info["p_tx_w"], info)
        b, _ = X.Scorer(env, world).served_share(env, info["p_tx_w"])
        assert att == 1.0                                    # the clean control hears every phone from the centre
        assert a["noma_opt"] == pytest.approx(b["noma_opt"], abs=1e-12) and a["oma_opt"] == b["oma_opt"]


def test_report_reads_part_files_with_mixed_row_widths(tmp_path):
    """Old part files: a reference pilot wrote a short header first, search pilots appended longer rows."""
    (tmp_path / "episodes_0of2.csv").write_text("a,b,time_s\n1,2,3.0\n4,5,6,7,8.0\n", encoding="utf-8")
    (tmp_path / "episodes_1of2.csv").write_text("a,b,c,d,time_s\n9,10,11,12,13.0\n", encoding="utf-8")
    df = X.read_episodes(sorted(tmp_path.glob("episodes_*.csv")))
    assert len(df) == 3 and list(df.c.fillna(-1)) == [-1, 6, 11] and list(df.time_s) == [3.0, 8.0, 13.0]


def test_evaluation_seeds_are_refused_while_the_preregistration_is_a_draft():
    with pytest.raises(SystemExit):
        X.check_seeds([3000], allow_eval=False)
    if X.prereg_is_draft():
        with pytest.raises(SystemExit):
            X.check_seeds([3000], allow_eval=True)
    X.check_seeds([0, 19], allow_eval=False)


def test_no_ui_or_rl_imports():
    for f in ("search.py", "search_exp.py"):
        src = (HERE / f).read_text(encoding="utf-8")
        for bad in ("streamlit", "torch", "stable_baselines3", "scipy"):
            assert f"import {bad}" not in src and f"from {bad}" not in src, (f, bad)


def test_truth_hook_is_off_unless_installed():
    md.apply_profile("search_static_900")
    env = UAVEnv(scenario_overrides=SMALL)
    env.reset(seed=3)
    assert env.truth_hook is None
    xy, _, _ = env.users_now()
    a = env.gains(xy[:, 0], xy[:, 1], np.array([900.0]), np.array([900.0]), np.array([100.0]), "true")
    b = md.channel_gain(xy[:, 0], xy[:, 1], np.array([900.0]), np.array([900.0]), np.array([100.0]), env.true_boxes)
    assert np.array_equal(a, b)


def test_timing_advance_arm_quantises_the_slant_range():
    env, world = fresh("ta")
    world.los_f = None                                     # no LoS state -> no NLoS bias in this check
    env.x, env.y, env.h = 800.0, 1200.0, 100.0
    m = S.UplinkSensor(world).measure(env)
    _, _, d = world.link(m.ids, env.x, env.y, env.h)
    assert np.array_equal(m.ta, np.floor(d[0] / md.CFG["search"]["ta"]["step_m"]).astype(np.int32))


def test_rubble_arm_adds_static_loss_to_trapped_phones_only():
    env, world = fresh("rubble")
    trapped = env.users["class"].isin(md.CFG["search"]["rubble"]["classes"]).values
    assert trapped.any() and np.all(world.rubble[~trapped] == 0)
    assert np.all((world.rubble[trapped] >= 10) & (world.rubble[trapped] <= 30))


def test_mission_length_is_honoured():
    """Primary 900 s / 48 Wh, secondary 300 s / 16 Wh: env truncation, the pre-drawn fading and the FS cap follow T."""
    for prof, T, wh in (("search_static_900", 900, 48), ("search_static_300", 300, 16)):
        X.apply_cell(prof, "base")
        env = UAVEnv(scenario_overrides=SMALL)
        env.reset(seed=3)
        world = S.prepare_env(env)
        assert env.T == T and env.battery_j == wh * 3600 and world.ff.shape[0] == T + 1 and env.P.shape[0] == T + 1
        assert float(md.CFG["search"]["fs"]["max_search_frac"]) * env.T == 0.4 * T


def test_slope_table_matches_dpl_dr():
    md.apply_profile("search_static_900")
    tab = S.SlopeTable(2900.0, 300.0)
    rng = np.random.default_rng(0)
    r, h = rng.uniform(1, 2800, 5000), rng.uniform(50, 300, 5000)
    assert np.abs(tab(r, h) - S.dpl_dr(r, h)).max() < 2e-3


def test_calibration_score_uses_the_recorded_truth_only_for_scoring():
    import search_calib as C
    md.apply_profile("search_static_900")
    tr = S.PhoneTracker(2000.0)
    truth = np.array([[800.0, 1100.0], [1400.0, 500.0]])
    ang = np.linspace(0, 2 * np.pi, 12, endpoint=False)
    synthetic(tr, truth, [(1100.0 + 400 * np.cos(a), 800.0 + 400 * np.sin(a), 80.0) for a in ang])
    r = C.score(tr, dict(xy=truth, on=np.arange(2)))
    assert 0.0 <= r["calib"] <= 1.0 and r["correct100"] <= 1.0 and r["med_err"] < 200
