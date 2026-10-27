"""Find-and-serve (docs/prereg/find_serve.md): the drone must LOCATE the survivors before it can SERVE them.

Plain words. After a disaster the drone is the only cell tower, so every switched-on phone connects to it and
transmits. A phone that sounds loud is probably close; walls, rubble and the way the signal bounces make the loudness
vary. One measurement only says "somewhere on a thick ring around me"; measurements from several drone spots intersect
(like GPS). So the drone has to SEARCH (fly to spots that teach it the most) and then SERVE (park where the people it
found get the best NOMA service). The pilots never see the true positions; the score is computed on the truth.

Pieces (pure NumPy; config section `search:`):
  SearchWorld    TRUTH: one large-scale channel per (phone, drone position) shared by the uplink measurements AND the
                 downlink service (installed as env.truth_hook, so env.step serves through the same walls the phone's
                 uplink sees). Free-space loss + a LoS/NLoS STATE per link (Al-Hourani's P_LoS as the probability,
                 spatially consistent: correlated in the angle seen from the phone) + the known and hidden buildings +
                 static shadowing of the phone's surroundings (make_dataset.ShadowField) + link shadowing correlated in
                 angle + (exploratory) rubble loss. Everything is a deterministic function of the seeds: coming back to
                 a spot gives the same value, and every pilot meets the same world (common random numbers).
  UplinkSensor   what the receiver hears each second: RSS = 23 dBm - true loss + fast-fading residual; heard (=
                 attached, can be served) when the SNR clears the threshold.
  PhoneTracker   ESTIMATOR: per heard phone a Bayesian posterior on a 20 m grid. It knows only the TEXTBOOK model
                 (two-state Al-Hourani + the KNOWN buildings) and fixed nuisance constants; an unknown per-phone offset
                 is marginalised (so in effect it works on RSS differences); seconds within one spot are averaged first.
  SearchView     the ONLY window a search pilot has on the world (whitelist): own flight state, clock, limits, the
                 known map, a measurements() stream and evaluate_belief() on the pilot's OWN believed users.
  ReplayView     the same interface from a recorded log, without any env (record-and-replay leakage test).
  Pilots         S0 lawnmower, S1 informative search, FS find-and-serve, SL serve-and-listen, S2 fixed cross, plus the
                 references B0c (best fixed centre spot) and B6pos (B6 on the true positions, nominal channel).
Scoring (truth only) lives in search_exp.py.
"""
from collections import namedtuple

import numpy as np

import make_dataset as md
from baselines import (
    BCFG,
    B0Fixed,
    B6GridAltitude,
    B6True,
    Policy,
    _grid,
    explicit_classes,
    go_to,
    make_policy,
    refine_spot,
)

Measurement = namedtuple("Measurement", "t x y h ids rss ta")
SQRT3 = np.sqrt(3.0)
GH3_NODES = np.array([-SQRT3, 0.0, SQRT3])          # 3-point Gauss-Hermite rule for a standard normal:
GH3_LOGW = np.log(np.array([1 / 6, 2 / 3, 1 / 6]))   # exact for polynomials up to degree 5


def scfg():
    return md.CFG["search"]


# ---------------------------------------------------------------- small maths helpers
def log_ndtr(z):
    """log Phi(z) (standard normal CDF), vectorised and accurate in both tails, without scipy: the Chebyshev fit of
    erfc from Numerical Recipes (erfcc; fractional error < 1.2e-7 for every x >= 0), taken in log form so that the
    far lower tail does not underflow."""
    z = np.asarray(z, dtype=np.float64)
    x = np.abs(z) / np.sqrt(2.0)
    t = 1.0 / (1.0 + 0.5 * x)
    poly = -1.26551223 + t * (1.00002368 + t * (0.37409196 + t * (0.09678418 + t * (
        -0.18628806 + t * (0.27886807 + t * (-1.13520398 + t * (1.48851587 + t * (-0.82215223 + t * 0.17087277))))))))
    lo = np.log(0.5) + np.log(t) - x * x + poly          # log(0.5 erfc(|z| / sqrt 2)) = log Phi(-|z|)
    return np.where(z <= 0, lo, np.log1p(-np.exp(lo)))


def ndtr(z):
    return np.exp(log_ndtr(z))


def threshold_dbm(c=None):
    """Detection threshold: noise -174 dBm/Hz + 10 log10(B_meas) + NF, plus the required SNR."""
    c = c or scfg()
    return md.CFG["noise_density_dbm_hz"] + 10 * np.log10(c["b_meas_hz"]) + c["nf_db"] + c["snr_detect_db"]


def ff_residual_db(c=None):
    """Std (dB) of the fast-fading residual after averaging K samples: sigma_ff / sqrt(K)."""
    c = c or scfg()
    return float(c["sigma_ff_db"]) / np.sqrt(float(c["ff_samples"]))


def dpl_dr(r, h):
    """Slope (dB/m) of the textbook MEAN path loss versus horizontal distance r at drone height h (analytic derivative
    of FSPL + P_LoS eta_LoS + (1 - P_LoS) eta_NLoS). Used by S1's Fisher information."""
    a2g = md.CFG["a2g"]
    r = np.maximum(np.asarray(r, dtype=float), 1e-6)
    d2 = r * r + h * h
    d = np.sqrt(d2)
    theta = np.degrees(np.arcsin(h / d))
    e = np.exp(-a2g["b"] * (theta - a2g["a"]))
    p = 1.0 / (1.0 + a2g["a"] * e)
    dp_dtheta = a2g["a"] * a2g["b"] * e * p * p
    dtheta_dr = -(180.0 / np.pi) * h / d2
    return (20.0 / np.log(10.0)) * r / d2 + (a2g["eta_los_db"] - a2g["eta_nlos_db"]) * dp_dtheta * dtheta_dr


class SlopeTable:
    """dpl_dr tabulated every metre of horizontal range and drone height (SPEED for S1; the slope is smooth, so the
    nearest-metre value differs from the analytic one by < 1e-3 dB/m: test_slope_table_matches_dpl_dr)."""

    def __init__(self, r_max, h_max):
        self.r_max, self.h_max = int(np.ceil(r_max)) + 1, int(np.ceil(h_max)) + 1
        r = np.arange(self.r_max + 1, dtype=float)
        h = np.arange(self.h_max + 1, dtype=float)
        self.T = dpl_dr(r[None, :], np.maximum(h[:, None], 1.0)).astype(np.float32).ravel()
        self.nr = self.r_max + 1

    def __call__(self, r, h):
        ir = np.minimum(np.rint(r), self.r_max).astype(np.int32)
        ih = np.minimum(np.rint(h), self.h_max).astype(np.int32)
        return np.take(self.T, ih * self.nr + ir)


class DirectionalField:
    """One unit-variance random field per phone over a D-dimensional input (here the unit vector from the phone to the
    drone), with correlation exp(-|a - b| / scale) (the exponential model; for unit vectors |a - b| ~ the angle in rad).
    Spectral (random-Fourier) method: s(a) = sqrt(2/M) sum_m cos(k_m . a + phi_m), wave vectors from the D-dimensional
    Cauchy distribution of scale 1/scale (k = z / (scale |w|), z ~ N(0, I), w ~ N(0, 1)), whose characteristic function
    is exactly exp(-|r| / scale), phases uniform. Deterministic given the rng; with finite M close to (not exactly)
    Gaussian. Different phones are independent."""

    def __init__(self, n, dim, scale, n_features, rng):
        M = int(n_features)
        z = rng.standard_normal((n, M, dim))
        w = np.abs(rng.standard_normal((n, M)))
        self.k = z / (float(scale) * np.maximum(w, 1e-12))[..., None]
        self.phi = rng.uniform(0.0, 2 * np.pi, size=(n, M))
        self.amp = np.sqrt(2.0 / M)

    def at(self, idx, *coords, block=2_000_000):
        """Field values (P, N) of phones idx (N,) at inputs coords = D arrays of shape (P, N). Blocked over P."""
        k, phi = self.k[idx], self.phi[idx]
        P, N = coords[0].shape
        M = k.shape[1]
        out = np.empty((P, N))
        step = max(1, block // max(1, N * M))
        for a in range(0, P, step):
            arg = np.repeat(phi[None], len(coords[0][a:a + step]), axis=0)
            for dim, cd in enumerate(coords):
                arg += cd[a:a + step, :, None] * k[None, :, :, dim]
            out[a:a + step] = self.amp * np.cos(arg).sum(axis=-1)
        return out


# ---------------------------------------------------------------- the truth side
def phones_on(seed, n, p_on, rep=0):
    """Which people have a switched-on phone (bool (n,)): on iff U < p_on, U uniform seeded by (scenario,
    search.rng_stream, rep, 0), so the phones on at a smaller p_on are a subset of those at a larger one."""
    c = scfg()
    return np.random.default_rng([int(seed), int(c["rng_stream"]), int(rep), 0]).uniform(size=n) < float(p_on)


def _central_cluster(env, radius, key):
    """Control C3: move everybody into one cluster of `radius` at the map centre (truncated Gaussian, std radius/2)."""
    rng = np.random.default_rng(key + [7])
    n = env.P.shape[1]
    pts = np.zeros((0, 2))
    while len(pts) < n:
        p = rng.normal(0.0, radius / 2, size=(n, 2))
        pts = np.vstack([pts, p[np.hypot(p[:, 0], p[:, 1]) <= radius]])
    xy = env.L / 2 + pts[:n]
    env.P[:] = xy[None]
    env.users["x"], env.users["y"] = xy[:, 0], xy[:, 1]


class SearchWorld:
    """The TRUE large-scale channel of a find-and-serve scenario (config `search:`). Built by prepare_env after
    env.reset(); env.truth_hook = self.gains then makes env.step and env.evaluate(model="true") use it, and the
    UplinkSensor uses it for the measurements. Path loss (dB) of the link drone (X, Y, H) -> phone u:
        FSPL(d) + eta(state) + excess x blocked(known + hidden buildings) + sigma_ground z_u + sigma_link s_u(dir)
        + rubble_u
    state = LoS iff Phi(f_u(dir)) < P_LoS(theta) (Al-Hourani), f_u a unit-variance field over the direction from the
    phone to the drone (DirectionalField, scale los_corr_rad): the marginal LoS probability is exactly P_LoS and nearby
    directions share the state. los_state false: eta = the mean P_LoS eta_LoS + (1 - P_LoS) eta_NLoS (textbook curve).
    z_u = make_dataset.ShadowField (the mismatch study's ground field, own draw id) at the phone; s_u = DirectionalField
    (scale link_corr_rad). With every part off this equals make_dataset.channel_gain with the true buildings, bit for
    bit. People must stand still (static mobility: the lookup by position needs fixed positions)."""

    def __init__(self, env, rep=0):
        if getattr(env, "place_links", None) is not None:
            raise NotImplementedError("find-and-serve on a real-place scenario is not built")
        c = scfg()
        self.c = c
        self.seed, self.rep = int(env.scenario_seed), int(rep)
        key = [self.seed, int(c["rng_stream"]), self.rep]
        self.key = key
        n = env.P.shape[1]
        if c.get("central_cluster_m"):
            _central_cluster(env, float(c["central_cluster_m"]), key)
        assert np.all(env.P == env.P[0][None]), "find-and-serve needs still people (mobility `static`)"
        self.xy = env.P[0].copy()
        self.lookup = {}
        for i, (x, y) in enumerate(self.xy.tolist()):
            self.lookup.setdefault((x, y), []).append(i)
        self.on = phones_on(self.seed, n, c["p_on"], rep)
        M = int(c["field_features"])
        sg = float(c["sigma_ground_db"])
        self.ground = (sg * md.ShadowField(self.seed, env.L, c["ground_corr_m"], 0.25,
                                           draw=int(c["rng_stream"]) + self.rep).at(self.xy[:, 0], self.xy[:, 1])
                       if sg > 0 else np.zeros(n))
        self.los_f = (DirectionalField(n, 3, c["los_corr_rad"], M, np.random.default_rng(key + [1]))
                      if c["los_state"] else None)
        self.sigma_link = float(c["sigma_link_db"])
        self.link_f = (DirectionalField(n, 3, c["link_corr_rad"], M, np.random.default_rng(key + [2]))
                       if self.sigma_link > 0 else None)
        self.sigma_ff = ff_residual_db(c)
        self.ff = (np.random.default_rng(key + [3]).standard_normal((env.P.shape[0], n)).astype(np.float32)
                   if self.sigma_ff > 0 else None)
        self.rubble = np.zeros(n)
        rb = c["rubble"]
        if rb["enabled"]:
            trapped = env.users["class"].isin(rb["classes"]).values
            lo, hi = rb["loss_db_range"]
            self.rubble[trapped] = np.random.default_rng(key + [4]).uniform(lo, hi, size=n)[trapped]
        self.ta_bias = (np.random.default_rng(key + [5]).exponential(float(c["ta"]["nlos_bias_mean_m"]), size=n)
                        if c["ta"]["enabled"] else None)
        self.boxes = env.true_boxes
        self.excess = md.CFG["obstacles"]["excess_loss_db"] if env.true_excess_db is None else env.true_excess_db

    def index(self, ux, uy):
        """Phone indices of the given positions (exact match; repeated positions are taken in index order)."""
        used = {}
        out = np.empty(len(ux), dtype=int)
        for k, key in enumerate(zip(np.asarray(ux, float).tolist(), np.asarray(uy, float).tolist(), strict=True)):
            lst = self.lookup.get(key)
            if lst is None:
                raise KeyError("SearchWorld.gains got a position that is not a person (believed users must use the "
                               "nominal model)")
            j = used.get(key, 0)
            out[k] = lst[min(j, len(lst) - 1)]
            used[key] = j + 1
        return out

    def link(self, idx, X, Y, H):
        """(path loss dB (P, N), LoS state (P, N) bool or None, 3-D distance (P, N)) of phones idx to drones X, Y, H."""
        a2g = md.CFG["a2g"]
        X, Y, H = (np.atleast_1d(np.asarray(a, dtype=float)) for a in (X, Y, H))
        px, py = self.xy[idx, 0], self.xy[idx, 1]
        dx = X[:, None] - px[None, :]
        dy = Y[:, None] - py[None, :]
        dz = np.broadcast_to(H[:, None], dx.shape)
        d = np.sqrt(dx**2 + dy**2 + dz**2)
        theta = np.degrees(np.arcsin(dz / d))
        p_los = md.p_los_al_hourani(theta)
        fspl = md.fspl_db(d)
        los = None
        if self.los_f is not None:
            los = ndtr(self.los_f.at(idx, dx / d, dy / d, dz / d)) < p_los
            pl = fspl + np.where(los, a2g["eta_los_db"], a2g["eta_nlos_db"])
        else:
            pl = fspl + p_los * a2g["eta_los_db"] + (1 - p_los) * a2g["eta_nlos_db"]
        if self.boxes is not None and len(self.boxes):
            pl = pl + self.excess * md.link_blocked(px, py, X, Y, self.boxes)
        pl = pl + self.ground[idx][None, :] + self.rubble[idx][None, :]
        if self.link_f is not None:
            pl = pl + self.sigma_link * self.link_f.at(idx, dx / d, dy / d, dz / d)
        return pl, los, d

    def gains(self, ux, uy, X, Y, H, rng=None, fading=None):
        """env.truth_hook: linear power gains (P, N), the same large-scale truth as the uplink. Optional small-scale
        fading (off in these profiles) follows channel_gain, with the link's own LoS state."""
        idx = self.index(ux, uy)
        pl, los, d = self.link(idx, X, Y, H)
        fade = 1.0
        if rng is not None and (md.CFG["fading"]["enabled"] if fading is None else fading):
            if los is None:
                theta = np.degrees(np.arcsin(np.broadcast_to(np.atleast_1d(H)[:, None], d.shape) / d))
                los = rng.uniform(size=d.shape) < md.p_los_al_hourani(theta)
            K = 10 ** (md.CFG["fading"]["rician_k_db"] / 10)
            cn = (rng.normal(size=d.shape) + 1j * rng.normal(size=d.shape)) / np.sqrt(2)
            fade = np.where(los, np.abs(np.sqrt(K / (K + 1)) + cn / np.sqrt(K + 1)) ** 2, np.abs(cn) ** 2)
        return 10 ** (-pl / 10) * fade

    def transmitting(self, env):
        """Indices of the phones that transmit now: switched on (and counting now, if the env has another mask)."""
        ok = self.on.copy()
        m = env.active_mask()
        if m is not None:
            ok &= m
        return np.flatnonzero(ok)


def prepare_env(env, rep=0):
    """Call right after env.reset() and BEFORE the pilot's reset. Builds the SearchWorld, installs it as the env's
    true channel (env.truth_hook) and restricts the env's users to the switched-on phones (activity mask: the network
    serves phones; an existing mask is kept). Returns the world (also env.search_world)."""
    world = SearchWorld(env, rep)
    mask = np.repeat(world.on[None, :], env.P.shape[0], axis=0)
    env.active = mask if env.active is None else (env.active & mask)
    env.truth_hook = world.gains
    env.search_world = world
    return world


class UplinkSensor:
    """What the drone's receiver hears each second (TRUTH side). For every transmitting phone: RSS (dBm) =
    ue_power_dbm - SearchWorld path loss + fast-fading residual (Gaussian in dB, std sigma_ff / sqrt(K), independent per
    (second, phone), drawn up front). Heard = RSS >= threshold_dbm; heard = attached (only attached phones can be
    served). Each heard measurement carries the phone's temporary ID; with search.ta enabled also a timing-advance
    index floor((d + NLoS bias) / step). Control C2 (search.placebo) shuffles the RSS (and TA) across the heard IDs."""

    def __init__(self, world):
        c = scfg()
        self.w, self.c = world, c
        self.thr = threshold_dbm(c)
        self.p_ue = float(c["ue_power_dbm"])

    def measure(self, env):
        w = self.w
        t = min(int(env.t), env.P.shape[0] - 1)
        idx = w.transmitting(env)
        pl, los, d = w.link(idx, env.x, env.y, env.h)
        rss = self.p_ue - pl[0]
        if w.ff is not None:
            rss = rss + w.sigma_ff * w.ff[t, idx]
        heard = rss >= self.thr
        ids, r = idx[heard], rss[heard]
        ta = None
        if w.ta_bias is not None:
            nlos = ~los[0][heard] if los is not None else np.zeros(len(ids), bool)
            ta = np.floor((d[0][heard] + nlos * w.ta_bias[ids]) / float(self.c["ta"]["step_m"])).astype(np.int32)
        if self.c["placebo"] and len(ids) > 1:
            perm = np.random.default_rng(w.key + [6, t]).permutation(len(ids))
            r = r[perm]
            ta = None if ta is None else ta[perm]
        return Measurement(int(env.t), float(env.x), float(env.y), float(env.h), ids, r.astype(np.float32), ta)


# ---------------------------------------------------------------- the estimator
def _component(mask, seed):
    """8-connected component of a small bool array `mask` that contains the cell `seed` (row, col)."""
    comp = np.zeros_like(mask)
    comp[seed] = True
    while True:
        g = comp.copy()
        g[1:] |= comp[:-1]; g[:-1] |= comp[1:]
        h = g.copy()
        h[:, 1:] |= g[:, :-1]; h[:, :-1] |= g[:, 1:]
        h &= mask
        if np.array_equal(h, comp):
            return comp
        comp = h


class _Block:
    """est.chunk rows of log-posterior terms (k, 3 offset nodes, cells) float32."""
    __slots__ = ("lp", "rows")

    def __init__(self, k, ncell):
        self.lp = np.zeros((k, 3, ncell), np.float32)
        self.rows = np.full(k, -1, dtype=int)


class _LikTable:
    """The spot log-likelihood tabulated once per noise std s (SPEED; est.lik_table): for a given s it depends only on
    the standardised residual a = (r - b - mu_LoS) / s and on P_LoS, so ll(a, P_LoS) is stored on a grid (a every
    0.01 over +/- 25, P_LoS every 0.005) and gathered (nearest). Agrees with the exact formula within ~0.003 nats on
    average and 0.1 at most (test_likelihood_table_matches_the_exact_formula). Needs the outlier floor (it fixes the
    tails beyond +/- 25 s)."""
    A, DA, NP = 25.0, 0.01, 201

    def __init__(self, tracker, s):
        a = np.arange(-self.A, self.A + self.DA / 2, self.DA)
        p = np.linspace(0.0, 1.0, self.NP if tracker.mixture else 1)
        phi = np.exp(-0.5 * a * a) / np.sqrt(2 * np.pi)
        if tracker.mixture:
            phin = np.exp(-0.5 * (a + tracker.delta / s) ** 2) / np.sqrt(2 * np.pi)
            f = p[None, :] * phi[:, None] + (1 - p[None, :]) * phin[:, None]
        else:
            f = phi[:, None] + 0 * p[None, :]
        pb = tracker.p_blk
        if pb > 0:                                   # unknown building: everything db lower (a shifts by +db/s)
            sh = tracker.blk_db / s
            phib = np.exp(-0.5 * (a + sh) ** 2) / np.sqrt(2 * np.pi)
            if tracker.mixture:
                phibn = np.exp(-0.5 * (a + sh + tracker.delta / s) ** 2) / np.sqrt(2 * np.pi)
                fb = p[None, :] * phib[:, None] + (1 - p[None, :]) * phibn[:, None]
            else:
                fb = phib[:, None] + 0 * p[None, :]
            f = (1 - pb) * f + pb * fb
        e = tracker.eps_out
        self.T = np.log((1 - e) * f / s + e / float(tracker.e["outlier_window_db"])).astype(np.float32).ravel()
        self.na, self.np_ = len(a), len(p)
        self.inv, self.off = np.float32(1.0 / (s * self.DA)), np.float32(self.A / self.DA)

    def __call__(self, r, mu, ip):
        """r (h, 3, 1) residual-free RSS minus offset; mu (cells,) or (h, 1, cells); ip (cells,) P_LoS bins."""
        ia = np.rint((r - mu) * self.inv + self.off)
        np.clip(ia, 0, self.na - 1, out=ia)
        idx = ia.astype(np.int32)
        if self.np_ > 1:
            idx *= self.np_
            idx += ip
        return np.take(self.T, idx)


class PhoneTracker:
    """Grid Bayesian localisation of every heard phone (ESTIMATOR: never sees the truth; config `search.est`).

    Grid of est.grid_m cells (x index major), uniform prior. Textbook model for a drone at (x, y, h) and a cell:
    mu_LoS = 23 dBm - FSPL - eta_LoS - excess x blocked(KNOWN buildings), mu_NLoS = mu_LoS - (eta_NLoS - eta_LoS),
    P_LoS from Al-Hourani. A measured RSS r of a phone with unknown offset b (static shadowing, UE power tolerance, body
    loss; b ~ N(0, est.sigma_offset_db^2), marginalised on 3 Gauss-Hermite nodes, so only DIFFERENCES between spots
    locate the phone) has likelihood P_LoS N(r - b; mu_LoS, s^2) + (1 - P_LoS) N(r - b; mu_NLoS, s^2) (est.likelihood
    mixture) or N(r - b; mean curve, s^2) (gaussian), plus an outlier floor (est.outlier_prob, est.outlier_window_db).
    Spots: seconds measured within est.spot_m of the spot's first position are averaged (mean RSS of the seconds the
    phone was heard; s^2 = sigma_link^2 + sigma_ff_res^2 / n_heard) with the model at the spot's mean drone position.
    A spot enters the posterior when it CLOSES (the drone leaves it); a summary force-closes a hover that lasted
    est.hover_close_s, and later seconds at the same hover location never count a phone that was already counted
    there (the shadowing is the same). Revisiting an old spot later counts again (a mild overcount, documented). A phone
    seen before but not heard in a spot adds log(eps + (1 - eps) P(not heard)) (negative information only for
    already-seen IDs, floored). Each spot's terms are multiplied by the angle weight (est.angle_corr_rad) and by the
    power-posterior temperature est.temperature (a misspecification correction, tuned on development seeds).
    With search.ta enabled each spot also adds the timing-advance likelihood.
    Speed (no change to the model): spots enter only when they close; the spot likelihood is tabulated per noise std
    (_LikTable, est.lik_table). Storage: 64-row blocks of rows x 3 nodes x cells float32 (600 phones on the 40 m grid:
    18 MB)."""

    def __init__(self, L, known_boxes=None, unheard_extra_db=None):
        c = scfg()
        e = c["est"]
        self.c, self.e, self.L = c, e, float(L)
        self.nx = max(1, int(round(self.L / float(e["grid_m"]))))
        self.cell = self.L / self.nx
        g = (np.arange(self.nx) + 0.5) * self.cell
        X, Y = np.meshgrid(g, g, indexing="ij")
        self.cx, self.cy = X.ravel(), Y.ravel()
        self.C = len(self.cx)
        self.boxes = known_boxes if known_boxes is not None and len(known_boxes) else None
        self.p_ue = float(c["ue_power_dbm"])
        self.thr = threshold_dbm(c)
        self.var_link = float(e["sigma_link_db"]) ** 2
        self.var_ff = ff_residual_db(c) ** 2              # a property of the drone's own receiver (known)
        assert self.var_link + self.var_ff > 0, "the estimator needs some noise (search.est.sigma_link_db > 0)"
        self.b = float(e["sigma_offset_db"]) * GH3_NODES
        a2g = md.CFG["a2g"]
        self.eta_los, self.delta = a2g["eta_los_db"], a2g["eta_nlos_db"] - a2g["eta_los_db"]
        self.mixture = e["likelihood"] == "mixture"
        assert e["likelihood"] in ("mixture", "gaussian"), "search.est.likelihood must be mixture or gaussian"
        self.eps = float(e["miss_floor"])
        self.eps_out = float(e.get("outlier_prob") or 0.0)
        self.log_out = np.log(self.eps_out / float(e["outlier_window_db"])) if self.eps_out > 0 else None
        self.temp = float(e.get("temperature") or 1.0)
        self.p_blk = float(e.get("blocked_prob") or 0.0)
        self.blk_db = float(md.CFG["obstacles"]["excess_loss_db"])
        self.spot_m = float(e["spot_m"])
        self.angle_corr = None if e.get("angle_corr_rad") is None else float(e["angle_corr_rad"])
        self.ta_on = bool(c["ta"]["enabled"])
        self.chunk = int(e["chunk"])
        self.track_every = int(e.get("track_every") or 1)
        self.hover_s = int(e.get("hover_close_s") or 1)
        self.use_table = bool(e.get("lik_table", True)) and self.eps_out > 0
        self._tables = {}
        self.full = []                                       # _Block list
        self.n = 0
        self.row, self.ids = {}, []
        self.spots = []                                      # first position (x, y, h) of every spot
        self.n_meas = 0
        self._open = None
        self._hover = None                                   # (anchor, rows already counted there) after a force-close
        self._cache = (None, None)
        self.unheard_extra = unheard_extra_db               # S1d only: map of where an unheard trapped phone could be
        self.unheard = np.zeros(self.C, np.float64) if unheard_extra_db is not None else None

    # -- model
    def model(self, x, y, h):
        """Textbook model at every cell for a drone at (x, y, h): mu_LoS, mean-curve mu, log P_LoS, log(1 - P_LoS),
        P_LoS and the 3-D distance (all (C,))."""
        dx, dy = self.cx - x, self.cy - y
        d = np.sqrt(dx * dx + dy * dy + h * h)
        theta = np.degrees(np.arcsin(h / d))
        pl = md.p_los_al_hourani(theta)
        base = self.p_ue - md.fspl_db(d)
        if self.boxes is not None:
            base = base - md.CFG["obstacles"]["excess_loss_db"] * md.link_blocked(
                self.cx, self.cy, np.array([x]), np.array([y]), self.boxes)[0]
        mu_los = base - self.eta_los
        return dict(mu_los=mu_los.astype(np.float32), mu=(mu_los - (1 - pl) * self.delta).astype(np.float32),
                    lpl=np.log(np.maximum(pl, 1e-12)).astype(np.float32),
                    l1pl=np.log(np.maximum(1 - pl, 1e-12)).astype(np.float32), pl=pl, d=d)

    def _miss(self, m):
        """log P(not heard) per offset node, floored: maps m of shape (..., cells) -> (..., 3, cells)."""
        s1 = np.sqrt(self.var_link + self.var_ff)
        b = self.b[:, None]
        def miss_at(extra):
            if self.mixture:
                z = (self.thr - m["mu_los"][..., None, :].astype(np.float64) + extra - b) / s1
                pl = m["pl"][..., None, :]
                return pl * ndtr(z) + (1 - pl) * ndtr(z + self.delta / s1)
            return ndtr((self.thr - m["mu"][..., None, :].astype(np.float64) + extra - b) / s1)

        p = miss_at(0.0)
        if self.p_blk > 0:
            p = (1 - self.p_blk) * p + self.p_blk * miss_at(self.blk_db)
        return np.log(self.eps + (1 - self.eps) * p).astype(np.float32)

    def _loglik(self, m, rbar, s):
        """(h, 3, cells) log-likelihood of mean RSS rbar (h,) with noise std s (h,) at every node and cell (maps m of
        shape (cells,) shared, or (h, cells) per row), with the outlier floor log((1 - eps_o) f(r) + eps_o / W) (f =
        mixture or Gaussian density, W = est.outlier_window_db): one spot that the textbook cannot explain (an unknown
        building, a deep shadow) costs at most log(W / eps_o) more than a perfect fit."""
        r = (rbar[:, None] - self.b[None, :]).astype(np.float32)[:, :, None]            # (h, 3, 1)
        s = s.astype(np.float32)[:, None, None]
        norm = -np.log(s * np.float32(np.sqrt(2 * np.pi)))

        def mp(k):
            a = m[k]
            return a[None, None, :] if a.ndim == 1 else a[:, None, :]

        def mix(shift):
            if not self.mixture:
                A = (r - mp("mu") + shift) / s
                return norm - 0.5 * A * A
            A = (r - mp("mu_los") + shift) / s
            dl = np.float32(self.delta) / s
            lpl = mp("lpl")
            return norm + lpl - 0.5 * A * A + np.logaddexp(np.float32(0.0), (mp("l1pl") - lpl) - 0.5 * dl * dl - dl * A)

        ll = mix(np.float32(0.0))
        if self.p_blk > 0:
            ll = np.logaddexp(ll + np.float32(np.log1p(-self.p_blk)),
                              mix(np.float32(self.blk_db)) + np.float32(np.log(self.p_blk)))
        if self.eps_out > 0:
            ll = np.logaddexp(ll + np.float32(np.log1p(-self.eps_out)), np.float32(self.log_out))
        return ll

    def _ta_loglik(self, m, k):
        """(h, cells) log-likelihood of timing-advance indices k (h,) (maps (cells,) or (h, cells))."""
        step = float(self.c["ta"]["step_m"])
        beta = float(self.c["ta"]["nlos_bias_mean_m"])
        d = m["d"] if m["d"].ndim == 2 else m["d"][None, :]
        pl = m["pl"] if m["pl"].ndim == 2 else m["pl"][None, :]
        k = np.asarray(k, float)[:, None]
        los = (np.floor(d / step) == k).astype(float)
        nlos = np.exp(-np.maximum(0.0, k * step - d) / beta) - np.exp(-np.maximum(0.0, (k + 1) * step - d) / beta)
        return np.log(self.eps + (1 - self.eps) * (pl * los + (1 - pl) * nlos)).astype(np.float32)

    # -- rows
    def _new_rows(self, ids):
        for i in ids:
            if not self.full or (self.full[-1].rows >= 0).all():
                self.full.append(_Block(self.chunk, self.C))
            blk = self.full[-1]
            slot = int(np.argmax(blk.rows < 0))
            blk.rows[slot] = self.n
            blk.lp[slot] = 0.0
            self.row[int(i)] = self.n
            self.ids.append(int(i))
            self.n += 1

    @property
    def blocks(self):
        """The storage arrays (for the memory test)."""
        return [b.lp for b in self.full]

    # -- ingest
    def ingest(self, m):
        """Add one second of measurements (a Measurement)."""
        self._cache = (None, None)
        if self.track_every > 1:                               # S0* tuning only: follow a fixed subset of IDs
            keep = m.ids % self.track_every == 0
            m = m._replace(ids=m.ids[keep], rss=m.rss[keep], ta=None if m.ta is None else m.ta[keep])
        if self._open is not None:
            ax, ay, ah = self._open["anchor"]
            if np.sqrt((m.x - ax) ** 2 + (m.y - ay) ** 2 + (m.h - ah) ** 2) > self.spot_m:
                self._close()
        if self._hover is not None:
            ax, ay, ah = self._hover[0]
            if np.sqrt((m.x - ax) ** 2 + (m.y - ay) ** 2 + (m.h - ah) ** 2) > self.spot_m:
                self._hover = None
        new = [int(i) for i in m.ids if int(i) not in self.row]
        if new:
            self._new_rows(new)
        if self._open is None:
            counted = self._hover[1] if self._hover is not None else frozenset()
            anchor = self._hover[0] if self._hover is not None else (m.x, m.y, m.h)
            self._open = dict(anchor=anchor, pos=np.zeros(3), k=0, sum={}, cnt={}, ta={}, model=None, counted=counted)
            if self._hover is None:
                self.spots.append((m.x, m.y, m.h))
        o = self._open
        o["pos"] += (m.x, m.y, m.h)
        o["k"] += 1
        o["model"] = None
        for j, i in enumerate(m.ids.tolist()):
            r = self.row[int(i)]
            o["sum"][r] = o["sum"].get(r, 0.0) + float(m.rss[j])
            o["cnt"][r] = o["cnt"].get(r, 0) + 1
            if m.ta is not None:
                o["ta"][r] = o["ta"].get(r, 0) + int(m.ta[j])
        self.n_meas += 1

    def _spot_model(self, o):
        if o["model"] is None:
            x, y, h = o["pos"] / o["k"]
            o["model"] = self.model(x, y, h)
            o["miss"] = self._miss(o["model"])
            o.pop("curve", None)
        return o["model"], o["miss"]

    def _add_block(self, o, blk):
        """Add spot o's tempered terms to every live row of one block (in place)."""
        m, miss = self._spot_model(o)
        live = blk.rows >= 0
        if o["counted"]:
            live &= ~np.isin(blk.rows, list(o["counted"]))
        if not live.any():
            return
        t = np.float32(self.temp)
        if live.all():
            blk.lp += t * miss[None]
        else:
            blk.lp[live] += t * miss[None]
        slots = np.array([s for s in np.flatnonzero(live) if int(blk.rows[s]) in o["cnt"]], dtype=int)
        if not len(slots):
            return
        rows = blk.rows[slots]
        cnt = np.array([o["cnt"][int(r)] for r in rows], dtype=float)
        rbar = np.array([o["sum"][int(r)] for r in rows]) / cnt
        s = np.sqrt(self.var_link + self.var_ff / cnt)
        ll = self._spot_loglik(m, rbar, s)
        if self.ta_on and o["ta"]:
            k = np.round(np.array([o["ta"].get(int(r), 0) for r in rows]) / cnt)
            ll += self._ta_loglik(m, k)[:, None, :]
        if self.angle_corr is not None:
            ll *= self.spot_weight(o, rbar)[:, None, None]
        ll -= miss[None]
        ll *= t
        blk.lp[slots] += ll

    def _spot_loglik(self, m, rbar, s):
        """(h, 3, C) spot log-likelihood: the tabulated one (est.lik_table, grouped by noise std) or the exact one."""
        if not self.use_table:
            return self._loglik(m, rbar, s)
        if "ip" not in m:
            m["ip"] = np.rint(m["pl"] * (_LikTable.NP - 1)).astype(np.int32)
        mu = m["mu_los"] if self.mixture else m["mu"]
        out = np.empty((len(rbar), 3, self.C), np.float32)
        for sv in np.unique(np.round(s, 6)):
            g = np.flatnonzero(np.isclose(np.round(s, 6), sv))
            tab = self._tables.get(sv)
            if tab is None:
                tab = self._tables[sv] = _LikTable(self, float(sv))
            r = (rbar[g, None] - self.b[None, :]).astype(np.float32)[:, :, None]
            out[g] = tab(r, mu[None, None, :], m["ip"])
        return out

    def spot_weight(self, o, rbar):
        """Angle-aware tempering (est.angle_corr_rad): the channel is correlated in the ANGLE seen from the phone, so
        one spot is worth only w = min(1, spot_m / (angle_corr x R)) independent looks for a phone at horizontal range
        R (two spots spot_m apart differ by spot_m / R rad as seen from the phone). R is read off the textbook mean
        curve at the spot's altitude from the phone's mean RSS (no buildings; an NLoS or blocked phone looks farther,
        which only lowers its weight). A heuristic (composite likelihood), documented in the pre-registration."""
        if "curve" not in o:
            h = (o["pos"] / o["k"])[2]
            r = np.arange(0.0, 3.0 * self.L, 5.0)
            d = np.sqrt(r * r + h * h)
            pl = md.p_los_al_hourani(np.degrees(np.arcsin(h / d)))
            a2g = md.CFG["a2g"]
            o["curve"] = (r, self.p_ue - md.fspl_db(d) - (pl * a2g["eta_los_db"] + (1 - pl) * a2g["eta_nlos_db"]))
        r, rss = o["curve"]
        R = np.interp(rbar, rss[::-1], r[::-1])
        return np.clip(self.spot_m / (self.angle_corr * np.maximum(R, 1.0)), 0.0, 1.0).astype(np.float32)

    def _close(self):
        o, self._open = self._open, None
        for blk in self.full:
            self._add_block(o, blk)
        if self.unheard is not None:
            m, _ = self._spot_model(o)
            s1 = np.sqrt(self.var_link + self.var_ff)
            p = ndtr((self.thr - (m["mu"].astype(np.float64) - float(self.unheard_extra))) / s1)
            self.unheard += self.temp * np.log(self.eps + (1 - self.eps) * p)
        return o

    def _force_close_hover(self):
        """A summary during a long hover: close the open spot now; later seconds at this hover location do not count
        the phones that were already counted there again."""
        o = self._open
        if o is None or o["k"] < self.hover_s:
            return
        self._close()
        self._hover = (o["anchor"], frozenset(o["counted"]) | frozenset(range(self.n)))

    # -- summaries
    def _log_post(self, blk):
        """(k, cells) offset-marginalised log-posterior of a block, normalised to max 0 per row."""
        L = blk.lp + GH3_LOGW.astype(np.float32)[None, :, None]           # float32 throughout (speed)
        mx = L.max(axis=1)
        L -= mx[:, None, :]
        np.exp(L, out=L)
        L = mx + np.log(L.sum(axis=1))
        return L - L.max(axis=1, keepdims=True)

    def summary(self, samples=None):
        """Posterior summary of every heard phone (cached until the next ingest). Per phone (rows in the order first
        heard): ids; est (n, 2) point estimate = mean of the MAIN MODE (the 8-connected part of the 90% HPD region that
        holds the most probable cell; for a phone whose region is larger than 64 cells: the posterior mean within
        est.mode_radius_m of the most probable cell); mean, cov (n, 2), (n, 2, 2) of the whole posterior; area (n,)
        of the HPD region (m^2; compact ones refined on an est.refine_m grid by interpolating the log-posterior);
        one_mode (n,); located = area <= pi locate_radius^2 and one_mode; samples (n, S, 2) (systematic resampling at
        (k + 0.5) / S, cell centres; S = search.s1.samples unless given). Uses the CLOSED spots (a hover that lasted
        est.hover_close_s is closed first)."""
        S = int(self.c["s1"]["samples"] if samples is None else samples)
        key = (self.n_meas, S)
        if self._cache[0] == key:
            return self._cache[1]
        self._force_close_hover()
        e, n = self.e, self.n
        hpd = float(e["hpd"])
        a_loc = np.pi * float(e["locate_radius_m"]) ** 2
        est, mean = np.zeros((n, 2)), np.zeros((n, 2))
        cov, area = np.zeros((n, 2, 2)), np.zeros(n)
        one = np.zeros(n, bool)
        smp = np.zeros((n, S, 2))
        self._post = {}                                      # row -> (p, thr, idx or None) for hpd_contains
        for blk in self.full:
            live = np.flatnonzero(blk.rows >= 0)
            if not len(live):
                continue
            L = self._log_post(blk)[live]
            p = np.exp(L)
            p /= p.sum(axis=1, keepdims=True)
            rows = blk.rows[live]
            CX, CY = self.cx[None, :], self.cy[None, :]
            mx, my = p @ self.cx, p @ self.cy
            mean[rows] = np.column_stack([mx, my])
            exx, eyy, exy = p @ (self.cx * self.cx), p @ (self.cy * self.cy), p @ (self.cx * self.cy)
            cov[rows, 0, 0] = np.maximum(exx - mx * mx, 0.0)
            cov[rows, 1, 1] = np.maximum(eyy - my * my, 0.0)
            cov[rows, 0, 1] = cov[rows, 1, 0] = exy - mx * my
            srt = -np.sort(-p, axis=1)
            cnt = np.minimum(np.argmax(np.cumsum(srt, axis=1) >= hpd - 1e-12, axis=1) + 1, p.shape[1])
            thr = srt[np.arange(len(live)), cnt - 1]
            for k, r in enumerate(rows):
                est[r], area[r], one[r] = self._mode(L[k].reshape(self.nx, self.nx), p[k].reshape(self.nx, self.nx),
                                                     0, 0, thr[k], int(cnt[k]), a_loc, hpd)
                self._post[int(r)] = (p[k], thr[k])
            if S:
                cdf = np.cumsum(p, axis=1)
                cdf[:, -1] = 1.0
                k = len(live)
                off = np.arange(k)[:, None]
                q = (off + (np.arange(S)[None, :] + 0.5) / S).ravel()
                j = np.searchsorted((cdf + off).ravel(), q) - np.repeat(np.arange(k) * p.shape[1], S)
                j = np.clip(j, 0, p.shape[1] - 1).reshape(k, S)
                gx = np.take_along_axis(np.broadcast_to(CX, p.shape), j, axis=1)
                gy = np.take_along_axis(np.broadcast_to(CY, p.shape), j, axis=1)
                smp[rows, :, 0], smp[rows, :, 1] = gx, gy
        out = dict(ids=np.array(self.ids, dtype=int), est=est, mean=mean, cov=cov, area=area, one_mode=one,
                   located=(area <= a_loc + 1e-9) & one)
        if S:
            out["samples"] = smp
        self._cache = (key, out)
        return out

    def _mode(self, L2, p2, i0, j0, thr, count, a_loc, hpd):
        """(point estimate, HPD area, one connected mode) of one phone (see summary). L2, p2: its (side, side) window
        of grid cells starting at grid index (i0, j0) (the full grid: (0, 0))."""
        cell = self.cell
        ja, jb = np.unravel_index(int(np.argmax(p2)), p2.shape)
        gx_all = (i0 + np.arange(p2.shape[0]) + 0.5) * cell
        gy_all = (j0 + np.arange(p2.shape[1]) + 0.5) * cell
        if count > 64:
            R = float(self.e["mode_radius_m"])
            near = (gx_all[:, None] - gx_all[ja]) ** 2 + (gy_all[None, :] - gy_all[jb]) ** 2 <= R * R
            w = p2 * near
            return np.array([w.sum(1) @ gx_all, w.sum(0) @ gy_all]) / w.sum(), count * cell * cell, False
        ix, iy = np.nonzero(p2 >= thr)
        a0, a1 = max(ix.min() - 1, 0), min(ix.max() + 1, p2.shape[0] - 1)
        b0, b1 = max(iy.min() - 1, 0), min(iy.max() + 1, p2.shape[1] - 1)
        P2, L2 = p2[a0:a1 + 1, b0:b1 + 1], L2[a0:a1 + 1, b0:b1 + 1]
        mask = P2 >= thr
        comp = _component(mask, (ja - a0, jb - b0))
        w = P2 * comp
        gx, gy = gx_all[a0:a1 + 1], gy_all[b0:b1 + 1]
        est = np.array([w.sum(1) @ gx, w.sum(0) @ gy]) / w.sum()
        a_c, one_c = count * cell * cell, bool(comp.sum() == mask.sum())
        f = int(round(cell / float(self.e["refine_m"])))
        mass_w = P2.sum()
        if f <= 1 or a_c > 4 * a_loc or mass_w < hpd:
            return est, a_c, one_c
        # refinement: bilinear interpolation of the log-posterior at the fine cell centres of the window
        wi, wj = P2.shape
        u = np.clip((np.arange(wi * f) + 0.5) / f - 0.5, 0, wi - 1)
        v = np.clip((np.arange(wj * f) + 0.5) / f - 0.5, 0, wj - 1)
        u0, v0 = np.minimum(u.astype(int), wi - 2 if wi > 1 else 0), np.minimum(v.astype(int), wj - 2 if wj > 1 else 0)
        tu, tv = (u - u0)[:, None], (v - v0)[None, :]
        u1, v1 = np.minimum(u0 + 1, wi - 1), np.minimum(v0 + 1, wj - 1)
        Lf = ((1 - tu) * (1 - tv) * L2[u0][:, v0] + tu * (1 - tv) * L2[u1][:, v0]
              + (1 - tu) * tv * L2[u0][:, v1] + tu * tv * L2[u1][:, v1])
        pf = np.exp(Lf - Lf.max())
        pf *= mass_w / pf.sum()
        srt = -np.sort(-pf.ravel())
        cf = min(int(np.argmax(np.cumsum(srt) >= hpd - 1e-12)) + 1, srt.size)
        mf = pf >= srt[cf - 1]
        jf = np.unravel_index(int(np.argmax(pf)), pf.shape)
        compf = _component(mf, jf)
        wf = pf * compf
        fx = (i0 + a0 + (np.arange(wi * f) + 0.5) / f) * cell
        fy = (j0 + b0 + (np.arange(wj * f) + 0.5) / f) * cell
        est_f = np.array([wf.sum(1) @ fx, wf.sum(0) @ fy]) / wf.sum()
        return est_f, mf.sum() * (cell / f) ** 2, bool(compf.sum() == mf.sum())

    def hpd_contains(self, xy):
        """SCORING ONLY (the scorer passes the truth): is each heard phone's point xy (n, 2) inside its 90% HPD region
        (coarse grid)? Uses the last summary."""
        self.summary()
        xy = np.asarray(xy, dtype=float)
        ix = np.clip((xy[:, 0] / self.cell).astype(int), 0, self.nx - 1)
        iy = np.clip((xy[:, 1] / self.cell).astype(int), 0, self.nx - 1)
        cell = ix * self.nx + iy
        return np.array([self._post[r][0][cell[r]] >= self._post[r][1] * (1 - 1e-5) for r in range(self.n)], bool)


# ---------------------------------------------------------------- what a search pilot may read
def class_mix():
    """(min rates, rescue flags) the planner gives n believed users: the config class mix (counts by largest
    remainder, interleaved; baselines.explicit_classes), never the true classes."""
    names = list(md.CFG["classes"])
    mix = np.array([md.CFG["classes"][k]["share"] for k in names], dtype=float)
    rate = np.array([md.CFG["classes"][k]["min_rate_bps"] for k in names], dtype=float)
    return mix / mix.sum(), rate, names.index("rescue")


def belief_coverage(xy, X, Y, H, p_w, boxes, radio):
    """Coverage a planner EXPECTS at candidates (X, Y, H) for its believed users xy (k, 2): the nominal channel
    (channel_gain with the KNOWN buildings), classes from the class mix, bandwidth = round(k / est.p_on_assumed) x
    bandwidth_per_user_hz (the people it believes are there; never the scenario's true bandwidth), the drone's own
    access scheme. Zeros if fewer than 2 believed users."""
    xy = np.asarray(xy, dtype=float)
    X, Y, H = (np.atleast_1d(np.asarray(a, dtype=float)) for a in (X, Y, H))
    k = len(xy)
    if k < 2:
        return np.zeros(len(X))
    mix, rate, ri = class_mix()
    cls = explicit_classes(np.tile(mix, (k, 1)))
    mr, rs = rate[cls], cls == ri
    B = round(k / float(scfg()["est"]["p_on_assumed"])) * md.CFG["bandwidth_per_user_hz"]
    G = md.channel_gain(xy[:, 0], xy[:, 1], X, Y, H, boxes)
    if radio["access"] in md.QOS_SCHEMES:
        return md.access_rates(G, p_w, radio["noise_psd"], B, mr, radio["access"], eps=radio["sic_eps"], rescue=rs,
                               rescue_first=radio["rescue_first"], return_info=True)[1]["served"].mean(axis=1)
    pick = 0 if radio["access"] == "noma" else 1
    rng = np.random.default_rng(0)
    return np.array([(md.noma_rates(g, p_w, radio["noise_psd"], B, md.CFG["pairing"], rng)[pick] >= mr).mean()
                     for g in G])


class SearchView:
    """The ONLY window a search pilot has on the world (whitelist, like baselines.MeasuredView): its own flight state,
    the clock, the limits, p_max_w, the known building map, bandwidth_per_user_hz, measurements() (this second's
    uplink measurements, once per second) and evaluate_belief() on the pilot's own believed users. Reading anything else
    raises AttributeError. Every step is recorded in `log` (for the record-and-replay test)."""
    _ALLOWED = ("x", "y", "h", "vx", "vy", "vz", "t", "dt", "L", "T", "uav", "p_max_w")
    _STATE = ("x", "y", "h", "vx", "vy", "vz", "t")

    def __init__(self, env, sensor):
        d = object.__getattribute__(self, "__dict__")
        d["_env"], d["_sensor"], d["_last_t"] = env, sensor, None
        d["known_boxes"] = None if getattr(env, "place_links", None) is not None else env.boxes.copy()
        d["bandwidth_per_user_hz"] = md.CFG["bandwidth_per_user_hz"]
        d["radio"] = dict(access=env.access, sic_eps=env.sic_eps, rescue_first=env.rescue_first,
                          noise_psd=env.noise_psd)
        d["log"] = dict(static={k: getattr(env, k) for k in ("dt", "L", "T", "uav", "p_max_w")}
                        | dict(known_boxes=d["known_boxes"], radio=d["radio"]), steps=[])

    @classmethod
    def of(cls, env):
        """The view of an env (builds the SearchWorld if prepare_env was not called after the last reset)."""
        world = env.search_world if env.truth_hook is not None else prepare_env(env)
        return cls(env, UplinkSensor(world))

    def __getattr__(self, k):
        if k in SearchView._ALLOWED:
            return getattr(object.__getattribute__(self, "_env"), k)
        raise AttributeError(f"a search pilot may not read env.{k}")

    def __setattr__(self, k, v):
        raise AttributeError("a search pilot may not change the env")

    def measurements(self):
        d = object.__getattribute__(self, "__dict__")
        env = d["_env"]
        if d["_last_t"] == env.t:
            return []
        d["_last_t"] = env.t
        m = d["_sensor"].measure(env)
        d["log"]["steps"].append(dict(state={k: getattr(env, k) for k in SearchView._STATE}, meas=[m]))
        return [m]

    def evaluate_belief(self, xy, X, Y, H, p_w):
        d = object.__getattribute__(self, "__dict__")
        return belief_coverage(xy, X, Y, H, p_w, d["known_boxes"], d["radio"])


class ReplayView:
    """A SearchView rebuilt from its log, with no env at all: goto(k) moves to recorded step k. A pilot driven through
    it must take exactly the same actions (the decision depends on nothing but the measurements and its own state)."""

    def __init__(self, log):
        self.static, self.steps, self.k = log["static"], log["steps"], -1
        self.known_boxes = self.static["known_boxes"]
        self.radio = self.static["radio"]
        self.bandwidth_per_user_hz = md.CFG["bandwidth_per_user_hz"]
        self._served = -1

    def goto(self, k):
        self.k = k

    def __getattr__(self, k):
        if k in ("dt", "L", "T", "uav", "p_max_w"):
            return self.static[k]
        if k in SearchView._STATE:
            return self.steps[self.k]["state"][k]
        raise AttributeError(k)

    def measurements(self):
        if self._served == self.k:
            return []
        self._served = self.k
        return list(self.steps[self.k]["meas"])

    def evaluate_belief(self, xy, X, Y, H, p_w):
        return belief_coverage(xy, X, Y, H, p_w, self.known_boxes, self.radio)


# ---------------------------------------------------------------- pilots
def _kw(args):
    """'h=80,s=700,o=x' -> {'h': '80', ...}."""
    return dict(a.split("=") for a in filter(None, args.split(",")))


class SearchPilot(B6GridAltitude):
    """Base of the search pilots. Each second: view.measurements() -> tracker.ingest; then decide(view). Everything a
    search pilot decides comes from the SearchView (or a ReplayView) and its tracker. Serving = B6's search (grid x
    altitude levels + 'stay', ties to the closest) scored by evaluate_belief on the point estimates of the heard
    phones."""
    name = "search"
    unheard_extra_db = None

    def reset(self, env):
        self.start(SearchView.of(env))

    def start(self, v):
        Policy.reset(self, v)
        self.c = scfg()
        self.view = v
        self.tracker = PhoneTracker(v.L, v.known_boxes, self.unheard_extra_db)
        self.h_s = float(np.clip(self.c["h_search_m"], v.uav["h_min_m"], v.uav["h_max_m"]))
        self.target = (v.x, v.y, self.h_s)
        self.mode, self.t_stop = "search", None

    def act(self, env):
        return self.step(self.view)

    def step(self, v):
        for m in v.measurements():
            self.tracker.ingest(m)
        return self.decide(v)

    def decide(self, v):
        if v.t % BCFG["replan_every_steps"] == 0:
            self.plan(v)
        return go_to(v, *self.target, self.power)

    def start_serving(self, v):
        self.mode, self.t_stop = "serve", int(v.t)

    def serve_values(self, v):
        """(candidates CX, CY, CH, believed coverage) of B6's candidates for the current estimates (None if < 2);
        screened (search.serve): candidates not scored this time get -inf."""
        s = self.tracker.summary()
        if len(s["ids"]) < 2:
            return None
        CX, CY, CH = self.candidates(v)
        p_w = v.p_max_w * self.power
        cov = screened_scores(self, v.t, len(CX),
                              lambda sel: v.evaluate_belief(s["est"], CX[sel], CY[sel], CH[sel], p_w))
        return CX, CY, CH, cov

    def serve_plan(self, v, values=None):
        r = values or self.serve_values(v)
        if r is None:
            self.target = (v.x, v.y, v.h)
            return
        CX, CY, CH, cov = r
        j = self.pick(v, cov, CX, CY, CH)
        self.target = (CX[j], CY[j], CH[j])

    def follow(self, v):
        """Waypoint following (S0, S2): pop reached waypoints; when none is left, serve from then on."""
        tol = float(self.c["arrive_tol_m"])
        while self.waypoints:
            x, y, h = self.waypoints[0]
            if abs(v.x - x) <= tol and abs(v.y - y) <= tol and abs(v.h - h) <= tol:
                self.waypoints.pop(0)
                continue
            break
        if self.waypoints:
            self.target = self.waypoints[0]
        else:
            self.start_serving(v)
            self.serve_plan(v)


class S0Lawnmower(SearchPilot):
    """S0*: a fixed boustrophedon sweep, then serve (B6 on the estimates, every K s). Lanes parallel to `orientation`
    (x or y), spacing_m apart (lanes at spacing/2, 3 spacing/2, ... inside the map), lane ends spacing/2 from the edge,
    at altitude_m; starts at the lane end nearest to the drone. Config search.s0 (tuned on dev seeds, then frozen) or
    the name 'S0:h=80,s=700,o=x'."""
    name = "S0"

    def __init__(self, h=None, s=None, o=None):
        self.args = dict(h=h, s=s, o=o)

    def start(self, v):
        super().start(v)
        c = self.c["s0"]
        h = float(self.args["h"] or c["altitude_m"])
        sp = float(self.args["s"] or c["spacing_m"])
        o = self.args["o"] or c["orientation"]
        h = float(np.clip(h, v.uav["h_min_m"], v.uav["h_max_m"]))
        L = v.L
        lanes = np.arange(sp / 2, L, sp)
        if not len(lanes):
            lanes = np.array([L / 2])
        lo, hi = min(sp / 2, L / 2), L - min(sp / 2, L / 2)
        pos_along = v.y if o == "y" else v.x
        ends = (lo, hi) if abs(pos_along - lo) <= abs(pos_along - hi) else (hi, lo)
        wps = []
        for i, c_ in enumerate(lanes):
            a, b = ends if i % 2 == 0 else ends[::-1]
            for along in (a, b):
                wps.append((float(c_), float(along), h) if o == "y" else (float(along), float(c_), h))
        self.waypoints = wps
        self.target = wps[0]
        self.h_s = h

    def decide(self, v):
        if self.mode == "search":
            self.follow(v)
        elif v.t % BCFG["replan_every_steps"] == 0:
            self.serve_plan(v)
        return go_to(v, *self.target, self.power)


class S2Cross(S0Lawnmower):
    """S2: the four corners of a search.s2.side_m square around the start at h_search_m (nearest corner first, then
    around), then serve. A cheap fixed geometry: is any spread of spots enough?"""
    name = "S2"

    def start(self, v):
        SearchPilot.start(self, v)
        a = float(self.c["s2"]["side_m"]) / 2
        corners = [(v.x - a, v.y - a), (v.x + a, v.y - a), (v.x + a, v.y + a), (v.x - a, v.y + a)]
        corners = [(float(np.clip(x, 0, v.L)), float(np.clip(y, 0, v.L))) for x, y in corners]
        k = int(np.argmin([np.hypot(x - v.x, y - v.y) for x, y in corners]))
        self.waypoints = [(*corners[(k + i) % 4], self.h_s) for i in range(4)]
        self.target = self.waypoints[0]


class SLServeListen(SearchPilot):
    """SL (control): serve from the start (B6 on the estimates, every K s) and only listen while serving; no dedicated
    search. FS must beat it for the search to be worth anything."""
    name = "SL"

    def plan(self, v):
        self.mode = "serve"
        self.serve_plan(v)


class S1Informative(SearchPilot):
    """S1: informative search (never serves on purpose). Every K s it scores B6's grid positions at the altitudes
    search.s1.altitudes_m by the information it would gather on the NEXT 10 s leg toward them:
        value(c) = sum over unlocated heard phones i of log det(I + Sigma_i F_i(c))   (+ S1d: new_phone_nats E_new(c))
      leg      the points the drone passes in the next K s flying toward c (go_to: v_max horizontally, vz_max
               vertically), every leg_step_m, plus the leg's end; each weighted by its novelty 1 - exp(-d_min/spot_m)
               (d_min = 3-D distance to the nearest spot already measured, or an earlier leg point)
      F_i(c)   sum over leg points q of w_q E_s[ g(r_qs, h_q)^2 u u^T ] / s^2: expected Fisher information about phone
               i's position over S posterior samples s (g = slope of the textbook mean loss, dpl_dr; u = unit vector
               q -> sample; s^2 = sigma_link^2 + fading residual^2)
      Sigma_i  covariance of i's posterior; log det(I + Sigma F) is the information gain of a Gaussian (D-optimal
               design): large when i is uncertain and the leg looks at it from a NEW direction.
    Ties: the closest candidate. If every value is 0: the candidate farthest from every spot measured.
    SPEED (2026-10-27): only the next K s matter, so a candidate farther than v_max x K is scored by the leg of its
    heading bin (s1.heading_bins equal bins, the representative leg flies the bin's centre direction for the full
    v_max x K) at its altitude; nearer candidates by their own leg. ~108 legs instead of 588 candidates."""
    name = "S1"

    def plan(self, v):
        self.search_plan(v)

    def leg_points(self, v, X, Y, H):
        """(P, Q, 3) leg points and (P, Q) validity for candidates X, Y, H."""
        u, K = v.uav, BCFG["replan_every_steps"]
        step = float(self.c["s1"]["leg_step_m"])
        dh = np.hypot(X - v.x, Y - v.y)
        reach = np.minimum(dh, u["v_max_mps"] * K)
        Q = int(np.floor(u["v_max_mps"] * K / step)) + 1
        frac = np.arange(1, Q + 1) * step                          # distance along the leg
        dist = np.minimum(frac[None, :], reach[:, None])            # (P, Q)
        dist[:, -1] = reach
        valid = np.ones_like(dist, bool)
        valid[:, :-1] = frac[None, :-1] < reach[:, None]
        with np.errstate(invalid="ignore", divide="ignore"):
            ux = np.where(dh > 0, (X - v.x) / dh, 0.0)
            uy = np.where(dh > 0, (Y - v.y) / dh, 0.0)
        tq = dist / u["v_max_mps"]
        hz = v.h + np.sign(H - v.h)[:, None] * np.minimum(np.abs(H - v.h)[:, None], u["vz_max_mps"] * tq)
        pts = np.stack([v.x + ux[:, None] * dist, v.y + uy[:, None] * dist, hz], axis=-1)
        return pts, valid

    def search_plan(self, v):
        c1 = self.c["s1"]
        X, Y = _grid(v)
        alts = np.clip(np.array(c1["altitudes_m"], float), v.uav["h_min_m"], v.uav["h_max_m"])
        X, Y, H = np.repeat(X, len(alts)), np.repeat(Y, len(alts)), np.tile(alts, len(X))
        tr = self.tracker
        S = int(c1["samples"])
        s = tr.summary(S)
        CX, CY, CH = X, Y, H                                         # the candidates; X, Y, H below = unique legs
        reach = v.uav["v_max_mps"] * BCFG["replan_every_steps"]
        nb = int(c1["heading_bins"])
        far = np.hypot(CX - v.x, CY - v.y) > reach
        hb = np.mod(np.rint(np.arctan2(CY - v.y, CX - v.x) / (2 * np.pi / nb)), nb).astype(int)
        key = np.where(far, hb, -1 - np.arange(len(CX)))             # near candidates keep their own leg
        legs, inv = np.unique(np.column_stack([key, CH]), axis=0, return_inverse=True)
        inv = inv.ravel()
        X, Y, H = np.empty(len(legs)), np.empty(len(legs)), legs[:, 1].astype(float)
        for li in range(len(legs)):
            k = int(legs[li, 0])
            if k >= 0:
                th = k * 2 * np.pi / nb
                X[li], Y[li] = v.x + (reach + 1.0) * np.cos(th), v.y + (reach + 1.0) * np.sin(th)
            else:
                X[li], Y[li] = CX[-1 - k], CY[-1 - k]
        pts, valid = self.leg_points(v, X, Y, H)                     # (legs, Q, 3)
        spots = np.array(tr.spots, dtype=float) if tr.spots else np.array([[v.x, v.y, v.h]])
        d2 = ((pts[:, :, None, :] - spots[None, None, :, :]) ** 2).sum(-1).min(axis=2)
        dmin = np.sqrt(d2)
        for q in range(1, pts.shape[1]):                             # earlier points of the same leg count as spots
            dq = np.sqrt(((pts[:, q:q + 1] - pts[:, :q]) ** 2).sum(-1)).min(axis=1)
            dmin[:, q] = np.minimum(dmin[:, q], dq)
        w = (1.0 - np.exp(-dmin / tr.spot_m)) * valid                # (P, Q)
        sig2 = tr.var_link + tr.var_ff
        if getattr(self, "_slope", None) is None:
            self._slope = SlopeTable(np.sqrt(2) * v.L + 10, v.uav["h_max_m"])
        gain = np.zeros(len(X))
        U = np.flatnonzero(~s["located"])
        ch = max(1, int(tr.chunk) // 2)
        P32 = pts.astype(np.float32)
        hq = np.broadcast_to(P32[:, :, None, None, 2], (len(X), pts.shape[1], 1, 1))
        wq = (w / (sig2 * S)).astype(np.float32)[:, :, None, None]   # mean over the S samples folded in
        for a in range(0, len(U), ch):
            u = U[a:a + ch]
            smp = s["samples"][u].astype(np.float32)                 # (u, S, 2)
            dx = smp[None, None, :, :, 0] - P32[:, :, None, None, 0]  # (P, Q, u, S) float32
            dy = smp[None, None, :, :, 1] - P32[:, :, None, None, 1]
            r2 = np.maximum(dx * dx + dy * dy, np.float32(1.0))
            g = self._slope(np.sqrt(r2), hq)
            B = g * g / r2 * wq                                      # g^2 w / (sig2 S r^2); F = sum B d d^T
            F11 = (B * dx * dx).sum(axis=(1, 3), dtype=np.float64)
            F12 = (B * dx * dy).sum(axis=(1, 3), dtype=np.float64)
            F22 = (B * dy * dy).sum(axis=(1, 3), dtype=np.float64)   # (P, u)
            cv = s["cov"][u]
            S11, S12, S22 = cv[:, 0, 0][None], cv[:, 0, 1][None], cv[:, 1, 1][None]
            A11, A12 = S11 * F11 + S12 * F12, S11 * F12 + S12 * F22
            A21, A22 = S12 * F11 + S22 * F12, S12 * F12 + S22 * F22
            gain += np.log(np.maximum((1 + A11) * (1 + A22) - A12 * A21, 1.0)).sum(axis=1)
        value = (gain + self.detect_value(v, X, Y, H, s))[inv]          # back to the candidates
        d = np.hypot(CX - v.x, CY - v.y)
        if value.max() <= 0:
            farthest = dmin.max(axis=1)[inv]
            best = np.flatnonzero(farthest >= farthest.max() - 1e-9)
        else:
            best = np.flatnonzero(value >= value.max() * (1 - 1e-12))
        j = best[np.argmin(d[best])]
        self.target = (float(CX[j]), float(CY[j]), float(CH[j]))
        self.last_value = dict(gain=gain[inv], value=value)

    def detect_value(self, v, X, Y, H, s):
        return 0.0


class S1Detect(S1Informative):
    """S1d (EXPLORATORY, rubble arm): S1 plus new_phone_nats x E_new(c), the expected number of NEW phones heard at c:
    rho_hat x sum over cells of q(cell) P(heard from c | cell), q = P(a trapped phone there, with the assumed extra loss
    s1.rubble_assumed_db, would still be unheard), rho_hat = heard phones / sum over cells (1 - q)."""
    name = "S1d"

    @property
    def unheard_extra_db(self):
        return float(scfg()["s1"]["rubble_assumed_db"])

    def detect_value(self, v, X, Y, H, s):
        tr = self.tracker
        q = np.exp(tr.unheard)
        heard_area = float((1.0 - q).sum())
        if heard_area <= 1e-9:
            return 0.0
        rho = len(s["ids"]) / heard_area
        s1 = np.sqrt(tr.var_link + tr.var_ff)
        e_new = np.zeros(len(X))
        for j in range(len(X)):
            m = tr.model(X[j], Y[j], H[j])
            e_new[j] = (ndtr((m["mu"] - self.unheard_extra_db - tr.thr) / s1) * q).sum()
        return float(self.c["s1"]["new_phone_nats"]) * rho * e_new


class FindServe(S1Informative):
    """FS: S1's informative search until the stopping rule (no truth used), then serve (B6 on the estimates, every
    K s) and keep listening. Stop at the first decision where (a) the share of the HEARD phones that are located >=
    fs.stop_located_share, or (b) the predicted gain of more search is smaller than what searching another K s costs:
    gain = (C_t(j_t) - C_t(j_old)) / (W / K) x (T - t - K) < loss = (C_t(j_t) - C_t(here)) x K, where C_t = believed
    serving coverage of B6's candidates under the CURRENT estimates, j_t its best candidate now and j_old the best one
    W = fs.value_window_s ago (so gain = what one decision of listening improved the serving plan on average over the
    last W s, assumed to repeat once and to pay for the rest of the mission; loss = what searching another K s costs
    against serving now; not before t = W), or (c) t >= fs.max_search_frac x T. Once serving, it never searches again
    (simple, documented). Development 2026-10-27: the first version compared with the plan 10 s ago and stopped at
    t = 10-20 s whenever an early plan stayed the same; W = 60 s."""
    name = "FS"

    def start(self, v):
        super().start(v)
        self.plan_hist = {}
        self.stop_reason = None

    def plan(self, v):
        f, K = self.c["fs"], BCFG["replan_every_steps"]
        values = None
        if self.mode == "search":
            s = self.tracker.summary()
            share = float(s["located"].mean()) if len(s["ids"]) else 0.0
            values = self.serve_values(v)
            reason = None
            if share >= f["stop_located_share"]:
                reason = "located"
            elif values is not None:
                cov = values[3][:-1]                                  # the grid candidates (fixed order); [-1] = here
                j = int(np.argmax(cov))
                W = int(f["value_window_s"])
                j_old = self.plan_hist.get(int(v.t) - W)
                if j_old is not None and np.isfinite(cov[j_old]):
                    gain = (cov[j] - cov[j_old]) / max(1.0, W / K) * max(0, v.T - v.t - K)
                    if gain < (cov[j] - float(values[3][-1])) * K:
                        reason = "value"
                self.plan_hist[int(v.t)] = j
            if reason is None and v.t >= float(f["max_search_frac"]) * v.T:
                reason = "time"
            if reason is not None:
                self.stop_reason = reason
                self.start_serving(v)
        if self.mode == "serve":
            self.serve_plan(v, values)
        else:
            self.search_plan(v)


class B0Centre(B0Fixed):
    """B0c: the best FIXED spot without any information: the map centre at search.b0c_altitude_m (tuned on dev seeds
    over baselines.altitude_levels_m), full power, forever."""
    name = "B0c"

    def __init__(self, h=None):
        self.h = h

    def reset(self, env):
        super().reset(env)
        self.target = (env.L / 2, env.L / 2, float(self.h or scfg()["b0c_altitude_m"]))


class B6Positions(B6GridAltitude):
    """B6pos (reference): B6 on the TRUE positions of the switched-on phones with the NOMINAL channel (what perfect
    localisation would give B6), with the same screened serving search as the search pilots (search.serve)."""
    name = "B6pos"

    def plan(self, env):
        CX, CY, CH = self.candidates(env)
        p_w = env.p_max_w * self.power
        cov = screened_scores(self, env.t, len(CX), lambda sel: env.evaluate(CX[sel], CY[sel], CH[sel], p_w))
        j = self.pick(env, cov, CX, CY, CH)
        self.target = (CX[j], CY[j], CH[j])


class B6TrueScreened(B6True):
    """B6trueS (reference, upper bound): baselines.B6True (true positions AND the true channel, then the off-grid
    pattern search refine_spot on the true channel) with the same screened grid search as B6pos and the search pilots
    (search.serve). SPEED for the evaluation: unscreened B6true costs ~750 s per 900 s flight on the largest dev
    scenario (the true channel of 981 candidates x 600 phones every 10 s)."""
    name = "B6trueS"

    def plan(self, env):
        CX, CY, CH = self.candidates(env)
        p_w = env.p_max_w * self.power
        cov = screened_scores(self, env.t, len(CX), lambda sel: env.evaluate(CX[sel], CY[sel], CH[sel], p_w,
                                                                                model="true"))
        j = self.pick(env, cov, CX, CY, CH)
        x, y, h, _ = refine_spot(env, CX[j], CY[j], CH[j], p_w, "true", value=float(cov[j]))
        self.target = (x, y, h)


def screened_scores(pilot, t, n, score):
    """Scores of n serving candidates (the last one = 'stay'), screened by search.serve: every full_every_s seconds
    score all of them and remember the screen_top best grid candidates; in between score only those and 'stay'
    (-inf for the rest). score(sel) returns the scores of the candidate indices sel."""
    c = scfg()["serve"]
    last = getattr(pilot, "_full_t", None)
    if last is None or t - last >= int(c["full_every_s"]) or getattr(pilot, "_top_n", None) != n:
        cov = np.asarray(score(np.arange(n)), dtype=float)
        pilot._top = np.argsort(-cov[:-1], kind="stable")[: int(c["screen_top"])]
        pilot._full_t, pilot._top_n = t, n
        return cov
    sel = np.append(pilot._top, n - 1)
    cov = np.full(n, -np.inf)
    cov[sel] = score(sel)
    return cov


class Listener:
    """A passive receiver + estimator for pilots that do not search (B0c, B6pos, B6true, B6rep): it never changes what
    the pilot does; it only measures how well the drone would locate people by listening on that flight."""

    def __init__(self, env):
        self.view = SearchView.of(env)
        self.tracker = PhoneTracker(env.L, self.view.known_boxes)

    def listen(self):
        for m in self.view.measurements():
            self.tracker.ingest(m)


SEARCH_PILOTS = {"S0": S0Lawnmower, "S1": S1Informative, "S1d": S1Detect, "FS": FindServe, "SL": SLServeListen,
                 "S2": S2Cross}


def make_pilot(name):
    """A pilot by name: S0[:h=..,s=..,o=..], S1, S1d, FS, SL, S2, B0c[:h=..], B6pos, B6trueS, or any baseline
    (baselines.make_policy, e.g. 'B6true', 'B6rep:f=0.5,sigma=10')."""
    base, _, args = name.partition(":")
    kw = _kw(args)
    if base in ("S0",):
        return S0Lawnmower(**kw)
    if base in SEARCH_PILOTS:
        assert not kw, f"{base} takes no parameters"
        return SEARCH_PILOTS[base]()
    if base == "B0c":
        return B0Centre(**kw)
    if base == "B6pos":
        return B6Positions()
    if base == "B6trueS":
        return B6TrueScreened()
    return make_policy(name)


def is_search_pilot(p):
    return isinstance(p, SearchPilot)
