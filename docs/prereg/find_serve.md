# Pre-registration: find-and-serve (locate survivors from their phones' uplink, then serve them)

**Status: DRAFT - PENDING REVIEW.** Pass marks are proposals; the coordinator freezes them after the feasibility report
(section 9). Until this line no longer says DRAFT, `search_exp.py` refuses every seed outside the development range
0-19. Approved by the owner on 2026-10-26 ("find-and-serve"); design reviewed by an independent agent the same day (its
MUST/SHOULD list is built in, section 11); owner decision the same day: 15-minute primary mission (section 3).
Phase A only: machinery, tests, this draft and development runs on seeds 0-19. **No evaluation seed has been run.**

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

## 7. Proposed pass marks (DRAFT; frozen by the coordinator after section 9)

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

## 9. Development runs (NOT results; seeds 0-19 only)

DEV_RESULTS_PLACEHOLDER

## 10. Expectations written down first (before any evaluation seed)

EXPECTATIONS_PLACEHOLDER

## 11. Reviewer's list (2026-10-26) and where it is built

REVIEWER_PLACEHOLDER
