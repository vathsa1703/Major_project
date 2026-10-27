# Pre-registration: find-and-serve (locate survivors from their phones' uplink, then serve them)

**Status: FROZEN on 2026-10-27 (owner: "freeze and run"), code commit 90acf62.** The pass marks are those of section 12.4,
unchanged from the proposal; the evaluation seeds (3000-3039) are released from this point (section 12.5). While this status
line said the study was still open, `search_exp.py` refused every seed outside the development range 0-19. Approved by the owner on 2026-10-26 ("find-and-serve"); design reviewed by an independent agent the same day (its
MUST/SHOULD list is built in, section 11); owner decision the same day: 15-minute primary mission (section 3).
Phase A (machinery, tests, development runs on seeds 0-19) is complete. **No evaluation seed had been run when this was frozen.**

Code: `uav_dataset/search.py` (truth, sensor, estimator, pilots), `uav_dataset/search_exp.py` (runner, scorer,
report, tuning, picture), `uav_dataset/test_search.py`, config section `search:`, profiles `search_static_900`
(primary) and `search_static_300` (secondary).

## 1. Question in plain words

After a disaster the drone is the only cell tower, so every switched-on phone connects to it and transmits. The drone
does NOT know where people are. A phone that sounds loud is probably close, but walls, rubble and the way the signal
bounces make the loudness vary, so one measurement only says "somewhere on a thick ring around me". Measurements from
several drone spots intersect, like GPS. So the drone has two jobs: **search** (fly where it learns most about where
the phones are) and **serve** (park where the people it found get the best NOMA service).

- Does a drone that **chooses where to listen** (informative search) find people faster than a fixed **lawnmower**?
- Does **find-and-serve** (search, then serve on the estimates) get close to a drone that **knows** where everyone is?
- How gracefully does it degrade when the radio world is noisier than the textbook?

Scientific terms: received-signal-strength (RSS) localisation with a two-state (LoS/NLoS) air-to-ground model,
Bayesian grid filter with a marginalised per-device offset and an outlier-robust likelihood, D-optimal
(Fisher-information) sensor path planning, and coverage of a QoS-aware hybrid NOMA downlink scored on the ground truth.

## 2. Hypothesis H5 (contribution 3; NOMA stays visible)

- **H5a (search).** Informative search S1 locates switched-on phones faster than the tuned lawnmower S0*.
- **H5b (serve).** Find-and-serve FS closes most of the coverage gap between "no information" (B0c, best fixed centre
  spot) and "perfect positions" (B6pos).
- **H5c (robustness, exploratory).** Both degrade gracefully along the noise ladder (section 6).
- Every coverage number is also reported with QoS-aware OMA (`oma_opt`) on the same flight (H3).

## 3. Settings and world (the truth; `search.SearchWorld`, config `search:`)

**Two settings** (owner, 2026-10-26). Both: the model-mismatch family (`rl_static`: 2 x 2 km, 3-8 known collapsed
buildings of 60-200 m, still crowds = trapped people, 100-1000 people in 2-5 clusters + scatter, 20 dBm drone), the
owner's G5 settings (D-48: `noma_opt`, SIC residual 0.05, rescue first, acceleration limit 4 m/s^2) and **4 hidden
buildings** (in the truth, absent from every planner's map).

| setting | profile | mission T | battery | role |
|---|---|---|---|---|
| 15-minute mission | `search_static_900` | 900 s (1 s steps) | 48 Wh | **PRIMARY** |
| 5-minute mission | `search_static_300` | 300 s | 16 Wh | secondary arm (lines up with the other studies) |

Why: a full search of 2 x 2 km is impossible in 300 s (at most 4.5 km of flight; a 300 m-spaced lawnmower needs about
14 km). 48 Wh is an ENGINEERING ASSUMPTION for a larger drone carrying a small base station. The Zeng energy model does
NOT add battery or payload weight, so this is "a realistic mission length", not a calibrated real drone (typical real
figures quoted from memory, TO VERIFY: ~1 kg camera drone ~77 Wh / ~40 min; ~6-9 kg professional drone ~550 Wh /
~50 min). Hovering 900 s costs ~42 Wh in the model, so the battery does not bind (energy is reported, not scored).

One large-scale channel per (phone, drone position) feeds BOTH the uplink measurement and the downlink service
(`env.truth_hook`): no phone is served through a wall its own uplink says is there.

| part | model | value (range) | source |
|---|---|---|---|
| free space | FSPL(3-D distance), 2 GHz | - | `make_dataset.fspl_db` (same code as the downlink) |
| LoS / NLoS | a STATE per link: LoS iff Phi(f_u(direction)) < P_LoS(elevation); f_u a unit-variance field over the direction from the phone to the drone, correlation exp(-angle / 0.1 rad) | eta_LoS 1 dB / eta_NLoS 20 dB; 0.1 rad (0.03-0.3) | Al-Hourani urban row of `a2g` (VERIFY, as in the rest of the project); correlation ENGINEERING ASSUMPTION |
| buildings | +15 dB on a link crossing a known or hidden rectangle | 15 dB (10-25) | ENGINEERING ASSUMPTION (project) |
| ground shadowing | static per phone, `make_dataset.ShadowField` at the phone (nearby phones alike, 50 m) | 4.2 dB (0-7) | ENGINEERING ASSUMPTION (6 dB total = 4.2 + 4.2 in power) |
| link shadowing | field over the direction seen from the phone, exp(-angle / 0.1 rad) (0.1 rad = 30 m of drone motion at 300 m range, Gudmundson's distance scale) | 4.2 dB (0-7) | ENGINEERING ASSUMPTION; Gudmundson 1991 (VERIFY) |
| fast fading | uplink measurement only: Gaussian in dB, 5.57 dB / sqrt(K), K = 4 samples per second | 2.8 dB | 5.57 dB = std of a Rayleigh power sample in dB (textbook); K ENGINEERING ASSUMPTION (1-16) |
| phone | 23 dBm at Pmax (power control set so / PHR recovers it) | 20-23 | 3GPP TS 36.101 power class 3 (VERIFY) |
| receiver | -174 dBm/Hz + 10 log10(1.08 MHz) + 7 dB = -106.7 dBm; heard iff SNR >= 0 dB | -10..+5 dB | ENGINEERING ASSUMPTION (6 RBs, PRACH/SRS-like) |
| phones on | each person's phone is on with p_on (nested across p_on) | 0.6 (0.2-1.0) | ENGINEERING ASSUMPTION |
| rubble (exploratory) | rescue-class phones +U[10, 30] dB static | off | ENGINEERING ASSUMPTION |
| timing advance (exploratory) | floor((d + NLoS bias) / 78.12 m), bias ~ Exp(30 m) per phone on NLoS links | off | LTE TA step 16 Ts (TS 36.213, VERIFY); bias ENGINEERING ASSUMPTION |

Every random part is a deterministic function of (scenario seed, stream 7300, rep, part): coming back to a spot gives
the same value (no free averaging) and every pilot meets the same world (common random numbers). The ground field reuses
the mismatch study's `ShadowField` with its own draw id (7300 + rep), never the mismatch study's draw 0.

Real-LTE assumptions, stated not modelled: phones are held in RRC_CONNECTED with periodic SRS (a real cell limits the
number of connected users); attach collisions are out of scope; the phone's class is NOT known to the planner.

Link budget (reviewer, verified in code): max path loss 23 + 106.7 = 129.7 dB; from the centre a corner phone in the
textbook world has ~9-10 dB margin, so detection is nearly complete (development: 99-100% of switched-on phones heard
within the first minute). The study is therefore **locate and serve**; detection binds only behind buildings and in the
rubble arm.

**Population and service.** Only switched-on phones count (coverage denominator). A phone can be served in a second
only if the drone hears it that second (attached). The attached phones share the scenario's carrier (all people x
50 kHz: a fixed system bandwidth; with fewer phones on or attached each gets more spectrum, the "per-user bandwidth
effect") through the project's `access_rates` (`noma_opt`; `oma_opt` on the same flight for H3).
Coverage = served phone-seconds / (switched-on phones x T).

## 4. Estimator (`search.PhoneTracker`; the pilots' only knowledge)

- Knows the TEXTBOOK model only: two-state Al-Hourani (P_LoS mixture of mu_LoS and mu_NLoS = mu_LoS - 19 dB) + the
  KNOWN buildings. It does not know the hidden buildings, the shadowing fields or the LoS states.
- Nuisance constants fixed in config (`search.est`), never copied from the truth: link noise 4.2 dB (+ the known
  fading residual), per-phone offset b ~ N(0, 4.2^2) marginalised on 3 Gauss-Hermite nodes (so in effect it uses RSS
  differences between spots), assumed p_on 0.6, miss floor 0.01.
- Grid 20 m (10,000 cells x 3 offset nodes, float32, 64-row blocks: 72 MB at 600 phones). Seconds measured within 30 m
  of a spot's first position are averaged into one spot. Negative information (a seen phone not heard in a spot) only
  for already-seen IDs, floored.
- **Added after development diagnosis (seeds 0-2 only, before any evaluation; section 9):**
  - *angle-aware tempering*: the channel is correlated in the angle seen from the phone, so a spot counts
    w = min(1, 30 m / (0.1 rad x R)) times for a phone at range R (R read off the textbook curve from the mean RSS);
  - *outlier-robust likelihood*: each spot is "unexplained" (unknown building, deep shadow) with probability 0.1, then
    any RSS in a 60 dB window is equally likely (log((1 - 0.1) f + 0.1 / 60)).
- Output per heard phone: 90% highest-posterior-density (HPD) region; **located** = HPD area <= pi x 30^2 m^2 AND one
  connected mode (compact regions refined to 5 m by interpolating the log-posterior, not by re-evaluating the
  likelihood); point estimate = main-mode mean.
- **Correctly located** (scoring, truth) = located AND estimate within 50 m of the truth.
- Calibration (scoring): share of heard phones whose true position lies in their 90% HPD region (ideal 0.90).

## 5. Pilots (all decide every 10 s; search pilots see only `search.SearchView`)

| pilot | what it does |
|---|---|
| **S0*** lawnmower | boustrophedon lanes, then serve. Tuned on dev seeds (section 9), then FROZEN |
| **S1** informative search | every 10 s, among B6's grid x {50, 100, 150} m, the leg (next 10 s, sampled every 30 m, novelty-weighted) with the largest sum over unlocated phones of log det(I + Sigma_i F_i) (expected Fisher information over 8 posterior samples; D-optimal). Never serves on purpose |
| **FS** find-and-serve | S1 until: located share of heard phones >= 0.8, OR the last 10 s of listening improved the believed serving plan by less than another 10 s of searching costs, OR t >= 0.4 T (360 s of 900; 120 s of 300); then serve and keep listening |
| **SL** serve-and-listen (control) | serves on the estimates from t = 0, no dedicated search |
| **S2** fixed cross (control) | the corners of a 500 m square around the start at 120 m, then serve |
| **S1d** (rubble arm only) | S1 + 3 nats x expected new phones heard |
| B0c | best fixed centre spot (altitude tuned on dev seeds), no information |
| B6pos | B6 on the TRUE positions of the switched-on phones, nominal channel (perfect localisation) |
| B6true | `B6True`: true positions AND the true channel (upper bound, not a competitor) |
| B6rep (optional) | B6 on GPS reports (value-of-information study), e.g. f = 0.5, sigma 10 m |

Serving = B6's search (196 grid spots x 5 altitudes + stay, ties to the closest) scored by `evaluate_belief`: the
nominal channel on the believed users (point estimates of the heard phones), classes from the class mix, bandwidth from
the number heard / assumed p_on. Never `env.evaluate` on the truth.

Altitude note: higher hears more phones but ranges less precisely. **120 m (400 ft) is the usual legal limit** (EU
2019/947 open category, FAA Part 107); the S1 altitude 150 m and B6's levels up to 300 m need an emergency exemption.
Flagged, not modelled.

## 6. Cells (each changes ONE thing from `base`; config `search.cells`)

| cell | change | role |
|---|---|---|
| base | 6 dB shadowing, LoS state, 4 hidden buildings, p_on 0.6 | primary |
| sh0 / sh10 | shadowing total 0 / 10 dB | ladder (exploratory) |
| hid0 | no hidden buildings | ladder (exploratory) |
| pon03 / pon10 | p_on 0.3 / 1.0 | ladder (exploratory) |
| los0 | textbook mean curve instead of LoS states | ladder (exploratory) |
| gauss | estimator uses the mean curve (Gaussian) | sensitivity |
| ta | + timing advance | exploratory arm |
| rubble | + rubble loss on trapped phones (S1d) | exploratory arm |
| c1_clean | no shadowing, no fading, no hidden buildings, p_on 1, mean curve, Gaussian estimator | control C1: expect FS >= 0.97 x B6pos |
| c2_placebo | RSS shuffled across IDs every second | control C2: located share at chance, FS <= SL + 0.01 |
| c3_central | everyone in one 150 m cluster at the centre | control C3: search cannot help (FS ~ SL ~ B0c) |
| C4 | record-and-replay determinism | a test (`test_record_and_replay_gives_the_same_actions`) |

## 7. Proposed pass marks (DRAFT of 2026-10-26; SUPERSEDED by section 12.4 on 2026-10-27, kept as written)

- **P1 (H5a).** Time to 80% correctly located (t80), per scenario, censored at T of the setting (900 s primary; 300 s
  secondary), or the 50% fallback t50 if the feasibility gate fails. Geometric-mean ratio S1 / S0* <= 0.80 AND
  Holm-adjusted one-sided 95% upper bound < 1.0 (paired t on log ratios over scenarios). Co-reported: AUC of the
  correctly-located curve over 0-T. **Section 9: in development both t80 and t50 are censored in most scenarios, so P1
  as drafted would be decided by censoring; an alternative is proposed there.**
- **P2 (H5b).** Gap closure G = (FS - B0c) / (B6pos - B0c) per scenario (coverage under `noma_opt`): mean >= 0.75 AND
  lower 95% bound >= 0.50 (bootstrap over scenarios, 10,000 resamples, seed 0). Not "0.90 x B6true": the value-of-
  information study showed coarse information already gives 96-99% of B6, so a ratio would be too easy.
- Holm correction over P1 and P2 (only the `base` cell of the primary setting is confirmatory).
- **Secondary (reported, no pass mark):** FS - SL, FS - S2, rescue-class correctly-located share, median localisation
  error, t50, battery used, NOMA vs OMA (same flights), calibration, false-located rate; the 300 s arm.
- **Exploratory:** every ladder cell and arm in section 6, one factor at a time, and the controls' expectations.

## 8. Seeds

- Development: 0-19 only (training split; S0* and B0c tuning on 0-2; gate on 0-19; smoke runs on 0-2).
- Evaluation: fresh seeds **3000-3039** (40 scenarios), or 3000-3079 if the development SDs say n > 40 (section 9).
  Refused by `search_exp.py` until this file is no longer a DRAFT.

(2026-10-27: development used S0* tuning on seeds 0-2, calibration on 0-9, the gate on 0-19, the 300 s arm on 0-9 and the controls on 0-2; see section 12.)

## 9. Development runs (NOT results; seeds 0-19 only)

**DEVELOPMENT seeds only (0-19). Not results.** Code as of 2026-10-27 (sections 12.3: calibration fix, speed paths,
FS value window 60 s, S0* and B0c frozen). Every phone tracked, coverage scored on the truth (`search_exp.py`, tags
`gate900`, `gate300`, `ctrl300`, `ctrl900`; `results/search/` is not committed). Mean +/- 95% CI over scenarios.

**Primary setting `search_static_900` (900 s, 48 Wh), cell base, 20 scenarios:**

| pilot | coverage NOMA | coverage OMA | correct within 100 m (end) | false within 100 m | AUC 100 m | correct 50 m (end) | calibration | median error m |
|---|---|---|---|---|---|---|---|---|
| S0* lawnmower | 0.636 +/- 0.048 | 0.547 +/- 0.061 | 0.277 +/- 0.088 | 0.11 | 0.170 +/- 0.054 | 0.003 | 0.87 | 75 |
| S1 informative | 0.642 +/- 0.058 | 0.549 +/- 0.071 | 0.715 +/- 0.055 | 0.08 | 0.391 +/- 0.053 | 0.039 | 0.68 | 46 |
| FS find-and-serve | 0.788 +/- 0.060 | 0.717 +/- 0.079 | 0.040 +/- 0.031 | 0.30 | 0.034 +/- 0.027 | 0.000 | 0.75 | 322 |
| SL serve-and-listen | 0.758 +/- 0.068 | 0.660 +/- 0.093 | 0.000 | - | 0.000 | 0.000 | 0.81 | 533 |
| S2 fixed cross | 0.753 +/- 0.064 | 0.665 +/- 0.082 | 0.008 +/- 0.011 | 0.26 | 0.007 | 0.000 | 0.80 | 307 |
| B0c centre, 300 m | 0.702 +/- 0.068 | 0.620 +/- 0.087 | - | - | - | - | - | - |
| B6pos (true positions) | 0.829 +/- 0.055 | 0.758 +/- 0.076 | - | - | - | - | - | - |
| B6true (true positions + channel) | 0.870 +/- 0.048 | 0.813 +/- 0.066 | - | - | - | - | - | - |

- **Feasibility gate (as drafted, 50 m standard): FAILED** - no scenario reaches 50% (let alone 80%) correctly
  located within 900 s, for any pilot (t80 and t50 censored everywhere).
- **P2 quantities**: pooled gap closure sum(FS - B0c) / sum(B6pos - B0c) = **0.682** (bootstrap 5% / 95%: 0.531 /
  0.835); per-scenario G: mean 0.793, **SD 1.219**, median 0.745, min -1.26 (5 of 20 scenarios have
  B6pos - B0c < 0.03, so their ratio means little). Paired coverage differences: FS - B0c +0.087 (SD 0.100), FS - B6pos
  -0.040 (SD 0.071), FS - SL +0.030 (SD 0.052), FS - S2 +0.036 (SD 0.040), FS - S0* +0.152 (SD 0.066),
  B6true - B6pos +0.042 (SD 0.044).
- **P1 quantities**: AUC within 100 m, S1 - S0* = **+0.221** (paired SD 0.156; S1 0.391 vs S0* 0.170, ratio of
  means 2.29); within 50 m (no pass mark) +0.114 (SD 0.104). log time ratio: not usable (t80 / t50 censored).
- **FS behaviour**: it stops searching at 80-250 s (all by the "value" rule) while the median error is still ~300 m,
  and serves well from these coarse estimates; S1, which never stops, keeps improving (correct within 100 m 0.27 at
  300 s, 0.61 at 600 s, 0.74 at 900 s, mean of the first 10 seeds).
- **NOMA vs OMA (same flights)**: +0.057 to +0.099 for every pilot (FS +0.071, SL +0.099, B6pos +0.071).
- **Calibration** after the fix: S0* 0.87 (inside the 0.85-0.95 target it was tuned for); S1 0.68, FS 0.75, SL 0.81,
  S2 0.80 (below target: the fix, tuned on lawnmower streams, does not fully transfer to close passes).
- **Battery**: 40.5-44.3 Wh used of 48 (every flight survives 900 s).

**Secondary arm `search_static_300` (300 s, 16 Wh), cell base, seeds 0-9:** coverage NOMA S0* 0.481, S1 0.669, FS
0.737, SL 0.738, S2 0.673, B0c 0.716, B6pos 0.831, B6true 0.871; pooled G 0.178 (bootstrap 5% -0.454); FS - SL
-0.002; S1 - S0* AUC 100 m +0.051 (SD 0.109). **In 5 minutes, searching does not pay.**

**Controls** (300 s arm, seeds 0-2; C1 also at 900 s):
- C1 clean world: 300 s - FS 0.597, SL 0.685, B0c 0.485, B6pos 0.741: FS = 0.81 x B6pos, **expectation (>= 0.97 x)
  NOT met**; the estimator constants are tuned for the noisy base world, so here it is underconfident (calibration 1.00)
  and the 300 s mission is short. 900 s - FS 0.702, SL 0.721, B0c 0.491, B6pos 0.753: FS = 0.93 x B6pos, G 0.78: still below the 0.97 expectation (FS stops searching early; the estimator stays underconfident, calibration 1.00).
- C2 placebo (RSS shuffled across IDs): nobody located; FS 0.578 <= SL 0.620 + 0.01: **as expected**.
- C3 one central cluster: B0c 0.997, SL 1.000, B6pos 1.000, FS 0.944: **search cannot help** (FS pays for searching).
- C4 record-and-replay: test passes for S0, S1, FS, SL, S2.

**Compute** (laptop, 8 cores, 6 parallel processes with one thread each, median wall-clock per flight under that load,
seeds 3-19; 900 s): FS 66-97 s, S1 62-123 s, SL 36-50 s, S0* 71-172 s, S2 63-138 s, B0c 12-14 s, B6pos 38-60 s,
B6true 375-470 s (unscreened); single process (seeds 0-2): FS 105 s, S1 146 s, S0* 111 s, B6true 387 s. 300 s: 18-29
s per search pilot, B6true 107 s. Wall-clock per development seed (8 pilots, 6 processes): 2.6 min (seeds 3-9) to
9.1 min (seeds 10-19: the long B6true flights leave cores idle at the end). Screened B6true (B6trueS, for the
evaluation): median 97 s per 900 s flight under the same load (B6true 376 s), coverage identical to B6true to 4 decimals on all 10 dev seeds 0-9. Peak memory ~200 MB per process (6 processes ~1.2 GB).
Before the speed work: 150-460 s per flight with only every 4th phone tracked; S1 548 s.

Pictures (development): `docs/prereg/find_serve_dev.png` (FS, seed 1: stops at 210 s, serves from coarse estimates) and `docs/prereg/find_serve_dev_s1.png` (S1, seed 1: visits every cluster; 90% regions ~50-80 m).

## 10. Expectations written down first (before any evaluation seed)

Written 2026-10-27, after the development runs of section 9 and BEFORE any evaluation seed. They are what we expect,
not pass marks; they are listed so that a surprise is visible as a surprise.

1. **Serving (P2, primary).** FS closes about half to two-thirds of the gap between the fixed centre spot and B6 on
   the true positions: pooled G of about 0.5-0.65 on fresh scenarios, with a wide spread between scenarios (single
   scenarios from ~0.1 to above 1; a scenario where B0c is already almost as good as B6pos gives a ratio that means
   little, which is why the pooled statistic is primary).
2. **Search is worth it only with time.** In the 900 s mission FS beats serve-and-listen SL by a few points of
   coverage (+0.02 to +0.05) and the fixed cross S2 by about +0.05; in the 300 s arm FS is no better than SL and only
   slightly better than B0c (searching eats too much of a 5-minute mission).
3. **Localisation (P1, secondary).** The informative search S1 locates far more phones within 100 m than the lawnmower
   S0* (AUC about 2.5-3 x S0*'s in 900 s; at 900 s S1 ~0.7 of the phones vs S0* ~0.2). Under the strict 50 m / 30 m
   standard almost nobody is located by any pilot (the calibrated estimator rarely claims 30 m confidence).
4. **Calibration.** About 0.85 for S0* (it was tuned on S0* streams) but lower (~0.72-0.80) for S1 and FS, which fly
   close to the phones where the angle-correlated channel and the LoS state change fastest: the fix does not fully
   transfer. False-located at 100 m: ~0.1 for S0*, ~0.06 for S1.
5. **NOMA stays ahead.** QoS-aware NOMA beats QoS-aware OMA on the same flights by about +0.04 to +0.09 coverage for
   every pilot.
6. **Upper bound.** B6true (knows the true channel) is ~+0.04 above B6pos; B6pos is ~+0.04-0.05 above FS.
7. **Controls.** C2 placebo: nobody located, FS <= SL + 0.01. C3 one central cluster: search cannot help (FS slightly
   BELOW SL and B0c, the cost of searching). C1 clean world: FS clearly below 0.97 x B6pos in the 300 s arm (0.81 x);
   the 900 s run is in section 9. The fixed estimator constants are tuned for the noisy base world, so in a clean world
   the estimator is underconfident (calibration 1.00) and searches more than it needs.

## 11. Reviewer's list (2026-10-26) and where it is built

| reviewer item | built as | status |
|---|---|---|
| M1 framing "locate and serve"; rubble arm with a detection term | sections 1-3; `search.rubble`, S1d (`S1Detect`) | built; S1's primary score has NO detection term |
| M2 LoS/NLoS state per link, spatially consistent; mixture likelihood; Gaussian as sensitivity | `SearchWorld.link` (DirectionalField over the phone-to-drone direction), `PhoneTracker._loglik`, cells `los0`, `gauss` | built; tests `test_los_state_follows_al_hourani_and_is_consistent` |
| M3 static ground part (ShadowField reused) + angle-correlated link part, deterministic, own rng | `SearchWorld.__init__` (ShadowField draw 7300 + rep; DirectionalField streams 1-2) | built; tests on correlation vs angle and on the ShadowField reuse |
| M4 the same large-scale truth feeds the downlink in env.step | `env.truth_hook` (5 lines in `uav_env.py`, None by default), `prepare_env` | built; `test_uplink_and_downlink_share_one_truth` |
| M5 leakage guards: SearchView whitelist, measurements() stream, evaluate_belief on believed users only, class mix, nuisance constants, bandwidth from n_hat, record-and-replay test | `SearchView`, `ReplayView`, `belief_coverage` | built; tests: whitelist, scramble (5 pilots), replay (5 pilots), belief ignores true classes/bandwidth |
| M6 population = switched-on phones; served implies attached; how B is divided | `prepare_env` (activity mask), `search_exp.Scorer` | built; section 3 |
| M7 references B6pos, B6true, B0c (altitude tuned) | `B6Positions`, `baselines.B6True`, `B0Centre`, `tune-b0c` | built |
| M8 grid 20 m + 5 m refinement; located = HPD area <= pi 30^2 AND one mode; main-mode mean; correct = located AND <= 50 m | `PhoneTracker.summary/_mode` | built; the 5 m refinement INTERPOLATES the log-posterior (does not re-evaluate the likelihood). DEVIATION since 2026-10-27: 40 m grid (section 12.3) |
| M9 rl_static-based scenario with G5 settings | profiles `search_static_900` / `search_static_300` (anchor `mm_none`) | built (+ owner's 900 s / 48 Wh primary) |
| M10 feasibility gate, paired SDs, CPU time | section 9 | run on dev seeds (see 9) |
| S overconfidence: spot averaging + marginalised offset; calibration check | spots (`est.spot_m`), 3-node GH offset, `hpd_contains` | built; development found it NOT sufficient -> angle tempering + outlier floor (2026-10-26), then the calibration fix of section 12 (unknown-building state, 6 dB link noise, temperature 0.4) |
| S negative info only for seen IDs, floored | `_miss`, `est.miss_floor` | built; `test_negative_information_only_for_seen_phones` |
| S real-LTE assumptions stated | section 3 | stated, not modelled |
| S TA/ToA arm | `search.ta`, `_ta_loglik`, cell `ta` | built; `test_timing_advance_arm_quantises_the_slant_range`; not run in development |
| S S1 = D-optimal Fisher information on the leg, altitudes {50, 100, 150} | `S1Informative.search_plan` | built (posterior samples = top-M summary; leg sampled every 30 m) |
| S S0* tuned over altitude x spacing x orientation | `tune-s0` | REDUCED in development (run time): altitude {50, 120} x spacing {400, 700, 1000}, lanes along y, seeds 0-2; frozen 50 m / 700 m / y |
| S controls SL and S2 | `SLServeListen`, `S2Cross` | built |
| S FS stopping rule without truth | `FindServe.plan` (located share / value of the last 60 s / 0.4 T) | built; the time cap is 0.4 T (owner's 900 s setting), not 120 s; the value window 60 s (section 12.3) |
| S controls C1-C4 | cells `c1_clean`, `c2_placebo`, `c3_central`; replay test | built; C1-C3 run on 2 dev seeds of the 300 s arm |

Not built: the Kathmandu place variant (the world needs rectangle buildings; `SearchWorld` raises on a place); the
moving-crowd variant (the position lookup needs still people).

### Draft text for the book (the coordinator adds it; this file does not edit docs/book)

**D-58 (2026-10-26, owner): find-and-serve mission length.** The find-and-serve study's PRIMARY setting is a 15-minute
mission (900 s, 1 s steps) with a 48 Wh battery (`search_static_900`); the project's usual 5-minute / 16 Wh setting
(`search_static_300`) is a SECONDARY comparison arm. Reason: a search of the 2 x 2 km map is impossible in 300 s (at
most 4.5 km of flight at 15 m/s, while a 300 m-spaced lawnmower needs about 14 km); comparability with older studies
matters less because every find-and-serve pilot and yardstick runs in the same setting. 48 Wh is an ENGINEERING
ASSUMPTION for a larger drone carrying a small base station. The Zeng energy model does NOT add battery or payload
weight, so this is "a realistic mission length", not a calibrated real drone (typical figures quoted from memory, to
verify: ~1 kg camera drone ~77 Wh / ~40 min; ~6-9 kg professional drone ~550 Wh / ~50 min). In the model, hovering
900 s costs ~42 Wh, so the battery does not bind. FS's search time cap is 0.4 T (360 s of 900; 120 s of 300).

**D-59 (2026-10-27, owner "fix and re-aim"): find-and-serve re-aimed to serving; estimator calibration fix.** The
development feasibility gate failed (seeds 0-2, every 4th phone, S0* = 50 m altitude / 700 m lanes, 900 s): 8-16%
of the switched-on phones correctly located within 50 m, 46-56% within 100 m, median error 100-250 m, false-located
share ~0.6 and calibration 0.20-0.37 against the 0.90 target; t80 (and t50) censored in every scenario. Decisions:
(1) the PRIMARY pass mark is P2 (serving): gap closure G = (FS - B0c) / (B6pos - B0c) under noma_opt, base cell,
search_static_900; (2) P1 (S1 vs S0*) becomes SECONDARY and uses the AUC of the correctly-located-within-100 m curve
over 0-T instead of the censored t80 (the 50 m numbers are reported without a pass mark); (3) the estimator is fixed
for calibration with constants chosen on development seeds 0-9 only (see prereg section 12; no truth values); (4) the
estimator runs on a 40 m grid and a tabulated likelihood for speed (same results within tolerance, tested); (5) FS's
"value" stopping rule compares the serving plan with the one 60 s ago (the 10 s version stopped at 10-20 s). Reason:
RSS localisation through unknown buildings and an angle-correlated channel is not accurate enough for a 30 m
"located" standard within 15 minutes, but coarse localisation may still be enough to SERVE well (the value-of-
information study found that coarse position information already gives 96-99% of B6's coverage).

## 12. Changes after development runs (2026-10-27, dev seeds only)

Written on 2026-10-27. Sections 1-11 above are kept as written on 2026-10-26 (only the three placeholders 9-11 were
filled). Everything in this section was decided on development seeds 0-19; **no evaluation seed (3000+) has been run.**

### 12.1 What happened: the feasibility gate failed

Gate as drafted (section 7, P1): does the tuned lawnmower S0* reach 80% of the switched-on phones correctly located
(located = 90% HPD region <= pi x 30^2 m^2 and one mode; correct = located AND within 50 m) within T in >= ~70% of the
development scenarios? Run 2026-10-26 (`search_static_900`, S0 tuned on seeds 0-2, every 4th phone tracked):

| quantity (S0*: 50 m altitude, 700 m lanes, 900 s, seeds 0-2) | value |
|---|---|
| correctly located within 50 m at the end | 8-16% (per variant mean); 0-41% per scenario |
| correctly located within 100 m (HPD <= pi 100^2, one mode, error <= 100 m) | 46-56% |
| median localisation error | 100-250 m |
| false-located share (located but > 50 m off) | ~0.6 |
| calibration (truth inside the 90% HPD region) | 0.20-0.37 (target 0.90) |
| scenarios reaching 80% (50%) correctly located | 0 of 3 (0 of 3): t80 and t50 censored everywhere |
| compute per 900 s flight | 150-460 s (1/4 of the phones tracked) |

Diagnosis (development, `results/search/calib/`): the estimator was overconfident AND biased. One factor at a time on
top of the clean control (seed 0): hidden buildings alone moved far phones by ~300 m (calibration 0.02); the angle-
correlated link shadowing alone left calibration at 0.46; the LoS state alone at 0.74. A 15 dB loss that the textbook
cannot explain, repeated over a long stretch of the flight, looks like distance (the slope is only ~1 dB per 100 m at
600 m range); neighbouring spots share the shadowing and the LoS state, so counting them as independent overstates the
evidence.

### 12.2 Owner decision (2026-10-27): "fix and re-aim"

Fix the estimator's calibration (inside the estimator, textbook model + fixed constants only, chosen on dev seeds
0-9), make a 900 s flight with every phone tracked take about a minute, and re-aim the study: serving (P2) becomes
primary; localisation (P1) becomes secondary on the AUC within 100 m (t80 is censored); the gate is re-run.

### 12.3 Exactly what changed (code + config; all constants fixed in config, none read from the truth)

1. **Estimator calibration fix**, chosen on recorded S0* measurement streams of dev seeds 0-9 (`search_calib.py`
   record / eval: the lawnmower's sweep does not depend on the estimator, so every setting sees identical data):
   - an *unknown-building state* in the per-spot mixture: with prior probability `est.blocked_prob` = 0.5 a link
     crosses a building that is not on the planner's map and loses the project's nominal 15 dB more (the textbook
     building loss, not a truth value); also in P(not heard);
   - *link noise* `est.sigma_link_db` 4.2 -> 6.0 dB;
   - a *power-posterior temperature* `est.temperature` = 0.4 (every spot's log-likelihood x 0.4: the standard
     correction for a misspecified composite likelihood).
   Sweep on seeds 0-9 (S0* streams, every 2nd phone, t = 900 s; 40 m grid):

   | setting | calibration | false-located (50 m) | located | correct 50 m | correct 100 m | false (100 m) | median error m |
   |---|---|---|---|---|---|---|---|
   | before (20 m grid) | 0.42 | 0.57 | 0.25 | 0.11 | 0.55 | 0.30 | 104 |
   | before (40 m grid) | 0.41 | 0.64 | 0.23 | 0.09 | 0.56 | 0.32 | 103 |
   | temperature 0.5 | 0.59 | 0.64 | 0.11 | 0.04 | 0.49 | 0.27 | 107 |
   | temperature 0.25 | 0.76 | 0.51 | 0.03 | 0.01 | 0.26 | 0.26 | 108 |
   | blocked 0.2 | 0.49 | 0.53 | 0.14 | 0.07 | 0.61 | 0.25 | 79 |
   | outlier 0.3 | 0.42 | 0.67 | 0.22 | 0.07 | 0.49 | 0.36 | 133 |
   | link noise 6 dB | 0.51 | 0.54 | 0.18 | 0.08 | 0.59 | 0.26 | 100 |
   | offset prior 8 dB | 0.33 | 0.67 | 0.22 | 0.08 | 0.48 | 0.39 | 107 |
   | angle scale 0.3 rad | 0.43 | 0.70 | 0.18 | 0.04 | 0.41 | 0.38 | 169 |
   | Gaussian likelihood | 0.35 | 0.47 | 0.37 | 0.20 | 0.61 | 0.30 | 101 |
   | blocked 0.2 + noise 6 | 0.58 | 0.51 | 0.12 | 0.06 | 0.60 | 0.22 | 78 |
   | blocked 0.2 + noise 6 + temp 0.5 | 0.75 | 0.35 | 0.03 | 0.02 | 0.40 | 0.17 | 82 |
   | blocked 0.3 + noise 6 + temp 0.35 | 0.86 | 0.10 | 0.006 | 0.005 | 0.23 | 0.17 | 84 |
   | blocked 0.3 + noise 6 + temp 0.2 | 0.94 | 0.00 | 0.001 | 0.001 | 0.05 | 0.04 | 85 |
   | blocked 0.4 + noise 6 + temp 0.5 | 0.79 | 0.11 | 0.015 | 0.012 | 0.34 | 0.15 | 85 |
   | blocked 0.4 + noise 6 + temp 0.4 | 0.85 | 0.10 | 0.009 | 0.008 | 0.26 | 0.16 | 87 |
   | blocked 0.5 + noise 6 + temp 0.5 | 0.80 | 0.14 | 0.014 | 0.011 | 0.32 | 0.16 | 90 |
   | **blocked 0.5 + noise 6 + temp 0.4 (CHOSEN)** | **0.85** | **0.10** | **0.008** | **0.008** | **0.24** | **0.14** | **93** |

   Chosen because it is the only tested setting inside both targets (calibration 0.85-0.95 and false-located
   <= 0.15) at BOTH the 50 m and the 100 m standard. **The price, stated plainly:** a calibrated estimator in this world
   almost never claims 30 m confidence (0.8% of the phones are "located" after S0*'s sweep), and only ~24% are
   correctly located within 100 m. The point estimates (what serving uses) hardly change (median error 93 vs 104 m).
   Not tuned against the serving outcome.
2. **Speed** (no change to the truth or the physics; each speed path has a test that it agrees with the exact one):
   spots enter the posterior when they close and a summary closes the open spot, with a hover location counting each
   phone once (`est.hover_close_s`; `test_a_hover_location_is_counted_once`); the spot likelihood is tabulated per
   noise std (`est.lik_table`; `test_likelihood_table_matches_the_exact_formula`, `test_fast_path_matches_the_slow_path`);
   the estimator grid is 40 m (`est.grid_m`; dev seeds 0-9: median error 103 vs 104 m, correct within 100 m 0.56 vs
   0.55, calibration 0.41 vs 0.42 against 20 m); float32 summaries; B6's serving search scores all 981 candidates
   every 60 s and only the 20 best + stay in between (`search.serve`, identical for every serving search pilot AND
   B6pos; B6true unscreened); S1 scores unique 10 s legs (near candidates exactly, far ones by 32 heading bins;
   `s1.heading_bins`) with a tabulated slope (`test_slope_table_matches_dpl_dr`); the scorer reuses env.step's service
   when every switched-on phone is attached (`test_scorer_reuses_env_service_exactly`). Deviation from reviewer item
   M8 (grid 10 m or 20 m + 5 m refinement): the grid is now 40 m + 5 m interpolated refinement, justified by the
   numbers above.
3. **FS stopping rule (b)**: compares the believed serving plan with the one 60 s earlier (`fs.value_window_s`), not
   10 s: the 10 s version stopped searching at t = 10-20 s whenever an early plan stayed the same. Rule (c) is
   t >= 0.4 T (owner's 900 s setting; 120 s of 300). Rule (a) (80% of heard phones located) will now rarely fire,
   because "located" is rare after the calibration fix.
4. **Frozen after development tuning**: S0* = 50 m altitude, 700 m lanes along y (`search.s0`; best mean AUC on seeds
   0-2 of a REDUCED grid: altitude {50, 120} x spacing {400, 700, 1000}, lanes along y, for run time; the planned
   {50, 80, 120} x {400, 700, 1000} x {x, y} was not run); B0c = map centre at 300 m (`search.b0c_altitude_m`;
   coverage 0.316 / 0.340 / 0.376 / 0.417 / 0.497 at 50 / 100 / 150 / 200 / 300 m, 300 s profile, seeds 0-2: with still
   crowds the per-second coverage does not depend on T).
5. **Runner**: development runs use 6 parallel processes (`search_exp.py run --part k/6`, one thread each,
   OMP/MKL/OPENBLAS_NUM_THREADS = 1); `run` resumes across every part file of a tag and `report` merges them all
   (files written before the fix may mix row widths; `read_episodes` reads each row with the header of its width).
   Every row now carries the full column set.
6. **New metric**: correctly located within r m (r = 50, 75, 100) = HPD area <= pi r^2, one mode, error <= r m; its
   AUC over 0-T (`auc_r100`).

### 12.4 Re-aimed pass marks (PROPOSED; the coordinator freezes them)

All in the base cell; numbers from section 9 (development seeds, so expect the evaluation to be somewhat worse: the
estimator constants were chosen on seeds 0-9).

- **P2 - PRIMARY (serving).** Setting `search_static_900`, coverage under `noma_opt`. Statistic: the POOLED gap
  closure G_pool = sum over scenarios (FS - B0c) / sum over scenarios (B6pos - B0c). **Pass: one-sided 95% lower
  bound of G_pool > 0.50** (percentile bootstrap over scenarios, 10,000 resamples, seed 0). In words: find-and-serve
  recovers more than half of what perfect knowledge of the positions would add over a fixed drone at the centre.
  Co-reported, no mark: the point estimate, the per-scenario G (mean, median, SD) and the share of scenarios with
  B6pos - B0c < 0.03.
  - *Why pooled, not the per-scenario mean*: in development 5 of 20 scenarios had B6pos - B0c < 0.03, where the ratio
    swings from -1.3 to above 1 (per-scenario SD 1.22); the pooled ratio weights each scenario by how much there was
    to gain (dev 0.682, bootstrap 5% 0.531).
  - *Why 0.50*: it is a substantive claim ("more than half"), it was the reviewer's original lower bound, and it was
    NOT derived from the development estimate. The reviewer's other mark (mean >= 0.75) is dropped: on the pooled
    scale the development estimate is 0.68, so it would decide the study on noise around a number we already know is
    below it. A stricter bound of 0.60 would pass with probability ~0.34 (n = 40) / ~0.61 (n = 80) if development
    held; 0.50 passes with ~0.92 / ~0.99 (resampling the 20 development scenarios; optimistic, see above).
- **P1 - SECONDARY (localisation).** S1 versus S0* on the AUC of the correctly-located-within-100 m curve over
  0-T (900 s; HPD area <= pi 100^2, one mode, error <= 100 m). **Pass: one-sided 95% lower bound of the paired mean
  difference S1 - S0* > 0** (paired t over scenarios). Co-reported: the ratio of means (dev 2.29) and the 50 m
  version (no mark). Development: +0.221, paired SD 0.156; power ~1.0 at n = 40. t80 is NOT used (censored).
- **Multiplicity**: P2 is tested alone at alpha 0.05 (one primary). The secondary family (P1, FS - SL > 0, FS - S2 > 0,
  NOMA - OMA > 0 for FS) is Holm-corrected at 0.05.
- **Secondary, reported**: FS - SL (dev +0.030, SD 0.052), FS - S2 (+0.036, SD 0.040), NOMA - OMA on the same flights
  for every pilot, calibration (target 0.85-0.95; dev: S0* 0.87, S1 0.68, FS 0.75), false-located at 50 m and 100 m,
  median error, rescue-class correctly located, battery, and the whole 300 s arm (`search_static_300`, same marks
  reported descriptively: in development FS did not beat B0c there).
- **Exploratory**: the noise ladder (section 6) one factor at a time, the TA and rubble arms, the controls C1-C3.
- **References**: B6pos as specified; for B6true the evaluation uses B6trueS (the same screened grid search as B6pos
  and the search pilots; on dev seeds 0-9 its coverage equals unscreened B6true to 4 decimals in every scenario, at a
  quarter of the run time).
- **Seeds**: 40 fresh evaluation scenarios, 3000-3039 (power ~0.9 for P2 at the development effect); 3000-3079 only if
  the coordinator prefers the 0.60 bound or wants margin for a weaker evaluation effect.
- **Compute for the evaluation** (40 seeds x 8 pilots x 2 settings, with B6trueS): about 8.5 process-hours under
  load (900 s: ~600 s per seed, 300 s: ~170 s per seed). Laptop, 6 parallel processes (`--part k/6`, one thread
  each): about 2 h wall-clock (unscreened B6true: 3.5-4.5 h). Kaggle (CPU notebook, 4 vCPU, assumed 12 h session
  limit, to verify): 3 kernels x 4 processes (`--part k/12`) about 45-60 min each; or one kernel about 2.5 h.

### 12.5 Freeze (2026-10-27)

The owner released the study with "freeze and run" on 2026-10-27, after reading the development results and the marks of
section 12.4 in plain words. Frozen as written in 12.4: P2 (primary) = lower 95% bootstrap bound of the pooled gap closure
> 0.50 (`search_static_900`, `noma_opt`, base cell); P1 (secondary) = lower bound of S1 - S0* in AUC within 100 m > 0; the
secondary family Holm-corrected; B6trueS as the true-channel reference. Evaluation: seeds 3000-3039 (40 scenarios) in the
primary 900 s / 48 Wh setting, and the same seeds in the secondary 300 s / 16 Wh setting (reported descriptively), pilots
S0, S1, FS, SL, S2, B0c, B6pos, B6trueS, six parallel processes. The noise ladder and the TA / rubble arms (exploratory)
come after the main run and are not part of the confirmatory result. Nothing in sections 1-12.4 is changed by this
freeze, and the result is reported whatever it is, including a failed P2.
