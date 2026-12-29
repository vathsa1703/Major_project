# Cheat sheet for the guide meeting

*UAV-NOMA Disaster Network Planning Simulator. Prepared 27 October 2026. Simple words first, then the technical version. Find-and-serve numbers are from development seeds only: the final test was still running when this was written.*

## 1. The project in 30 seconds
After a disaster the phone towers are down. A drone carries a small "flying tower" and gives survivors a signal. The battery lasts only minutes and the people move. Our **simulator** lets us test where the drone should fly, how high, and how it should share its radio (NOMA or the older OMA). Your guide's starting point was **a moving base station using NOMA**. We extended it with moving crowds, collapsed buildings, a battery, a real map and an AI.

It is a **simulation-based planning tool**. Never call it a "digital twin".

## 2. Key ideas in plain words
| Term | Plain meaning |
|---|---|
| **Seed** | A number that builds one disaster. Same seed, same disaster, so results can be repeated |
| **Coverage** | The share of people who get a connection good enough for their needs. Our score |
| **LoS / NLoS** | Line of sight / blocked. A high drone sees more people but is farther away, so there is a best height |
| **OMA** | Each person gets their own lane |
| **NOMA** | Two people share one lane: the strong signal is cancelled first (SIC), then the weak one is decoded |
| **Baseline pilots** | Hand-written flying rules, B0 to B8 |
| **AI pilot** | A neural network that learns by trial and error from raw measurements only |
| **Oracle / clairvoyant** | A pilot told the future. An upper bound: if it barely beats the best simple pilot, an AI has nothing to learn |

## 3. How the simulator works (from scratch)
1. **Dataset.** Each seed draws the number of people (100 to 1000), 2-5 crowds, crowd radius (50-200 m) and a share of scattered people. People have classes (rescue, video, voice, IoT, normal) with minimum rates (engineering assumptions). Bandwidth = people x 50 kHz. Splits by seed, never mixed: train 0-99, validation 100-119, test 120-139.
2. **Radio (Al-Hourani, 2 GHz).** Path loss = free-space loss + P(LoS) x 1 dB + (1 - P(LoS)) x 20 dB. P(LoS) rises with the elevation angle. This gives a best altitude per user class.
3. **NOMA vs OMA.** NOMA pairs the strongest with the weakest user (power split 0.8/0.2) and checks SIC is feasible. OMA is FDMA with the same total bandwidth and power. Later versions choose the scheme adaptively (admit users, then pair; imperfect SIC 0.05; rescue first).
4. **Game.** People move (random waypoint, group drift, attraction, hotspot jump, surge). Collapsed buildings add 15 dB loss on a crossed link. The battery follows the Zeng-Xu-Zhang energy model (hover about 170 W, so 16 Wh is about 5.5 min).
5. **Environment (Gymnasium).** The pilot sees 211 numbers, chooses [vx, vy, vz, power], and gets coverage as reward. Baselines, AI and dashboard all use the same `env.step()`.

## 4. Pilots and algorithms
| Pilot | Idea |
|---|---|
| B0 | stay parked in the middle |
| B1 / B2 | go to the crowd centre / the biggest k-means cluster |
| B3 | grid search over spots with the radio model |
| B4 | particle swarm search |
| B6 | grid search over spots and heights (the best simple pilot) |
| B7 | circle to save battery (+25.6% people-seconds per battery) |
| B8 / B6fc / B6dep | battery rule / forecast / departure timing |
| AI | PPO and SAC (Stable-Baselines3), small MLP 64x64; SAC also with a "privileged critic" |

Statistics: paired differences, 95% bootstrap confidence intervals, Holm correction. Pass marks written before results are seen.

## 5. Results to remember
| Finding | Number |
|---|---|
| A moving drone beats a parked one (H1) | about 74 vs 43 of 100 people when crowds move |
| NOMA beats OMA, both tuned equally (H3) | +0.03 to +0.05 coverage, every pilot |
| Best simple pilots are strong | B6 about 0.84 on the `hard_g5` profile |
| AI does not beat them (H2) | best AI 0.576 vs pass mark 0.580 (G4); G5 best 0.680 vs bars 0.756 / 0.753 |
| No room to anticipate in the first scenarios | clairvoyant minus B6 = +0.002 |
| Room exists when change is predictable | +0.025 to +0.108 (competing sites) |
| Coarse, fresh location reports are enough | GPS 10 vs 50 m: no difference; reports under about 30 s old |
| Quadcopter check | coverage gap -0.003 to -0.012 vs the simple model |

## 6. Why the AI could not win (the evidence chain)
1. First PPO (300k steps) scored 0.394, below random (0.413): undertrained. A 1M-step run plateaued at 0.41-0.48 (B2 is 0.61).
2. Diagnosis: the AI flew to the crowd, reached about 0.8 coverage at t = 30 s, then **kept flying** and left the map. It learned to find the crowd, not to stop.
3. Fixes (waypoint controls, holding each decision for 10 s): 0.525 vs random 0.430 (+0.095) and B2 0.610 (-0.085). Half of Gate G4 met.
4. A search that sees only the AI's own maps scored 0.605 vs the AI's 0.555: half of the gap is information, half is underfitting.
5. Track 2 (richer observation, fresh seeds, SAC, privileged critic): 0.576 / 0.567 / 0.565 vs pass mark 0.580. G4 closed, not met.
6. Headroom test: the clairvoyant pilot beat B6 by only +0.002, so there was nothing to anticipate. We redesigned (competing sites). G5 round 1: all 8 AI agents below the bar.
7. With wrong physics the AI still lost to the pilot that measures and searches (-0.039 [-0.061, -0.016]).

**Interpretation (not proven):** the task is close to a one-step optimisation. B6 scores about 196 spots x 5 heights with the radio model and picks the best; the AI must rediscover that from trial and error.

## 7. The Kathmandu (Nepal) case
- A real 2 x 2 km piece of Kathmandu on the Bagmati river: **12,061 OpenStreetMap buildings** with heights, rivers and shelters. Line of sight is checked **in 3-D against the roofs**. Crowd = reconstructed (flood band 200 m, rooftops, shelters, evacuation).
- Say: "a scenario **based on** the 2024 floods". Not real data, not a digital twin. Credit: Map data (c) OpenStreetMap contributors.
- **Found:** same pilot ranking as on invented maps. B6: 0.781 (NOMA) vs 0.654 (OMA). NOMA's gain is about **twice** as big as on the synthetic map (+0.127 vs +0.064, difference +0.063 +/- 0.022). Our hypothesis: roofs split users into two groups about 19 dB apart, where NOMA gains most (not yet tested).
- **Catch:** the best pilot flies at about 290 m, above the usual 120 m legal cap, so numbers are optimistic. A 120 m run is the obvious next step.
- **Honest value:** placing the drone above the crowd is already known. What we add is a tool that puts numbers on realistic limits (battery, altitude, blockage) and on NOMA's value in a real city.

## 8. Find-and-serve (how the drone finds phones)
**Plain words.** Like finding a shouter in the dark: loud means close, quiet means far. One listening spot gives a circle; more spots narrow it down. Buildings muffle the shout and fool the estimate.

**Technical.**
- Measurement: RSS = 23 dBm - path loss - shadowing + fading. Path loss = FSPL (20 log10(4 pi f d / c)) + Al-Hourani term, +15 dB behind a building (including hidden ones). Heard if RSS > -106.7 dBm.
- Estimator: Bayesian grid filter (40 m cells, 5 m refinement). Posterior ~ prior x likelihood(RSS | model). Unknown per-phone offset marginalised; mixture "unknown building" (prior 0.5, 15 dB); link noise 6 dB; temperature 0.4; negative information when a known phone is not heard.
- Located = 90% highest-posterior region <= pi x 30^2 m^2 and one mode. Correct = also within 50 m. Calibration = how often the truth lies in the 90% region (target 0.90; now about 0.85 for the lawnmower).
- Search: Fisher-information (D-optimal) legs, pilot S1. Serve: B6's grid search on the estimated positions.
- **Practice results (development seeds 0-19, 15 min, 48 Wh):** FS 0.788 vs fixed centre 0.702 vs perfect positions 0.829 (about 68% of the gap closed). Smart search puts about 72% of phones within 100 m (lawnmower 28%); almost nobody within 50 m. FS beats serve-and-listen by only +0.03. At 5 min searching does not pay. NOMA beats OMA by 0.06-0.10.
- **Final test:** frozen on 27 Oct 2026. Pass mark: lower 95% bound of the gap closed > 0.50 on 40 fresh scenarios (seeds 3000-3039). Result to be reported whatever it is.
- Purpose: remove the assumption that the drone is **told** where people are. Rough positions serve; they are not precise enough to direct a rescue team (future work: timing advance, second drone, flying low).

## 9. Not done / not verified (say it first)
MATLAB parity (G1) - the original Al-Hourani paper (we used two secondary papers) - per-class minimum rates and battery sizes are assumptions - 3GPP and Gudmundson sources marked VERIFY - no hardware or real measurements - multi-UAV control - Kathmandu crowd and flood band are assumptions, 94% of building heights are drawn.

## 10. Likely questions
- **Why not just use the AI?** We tried hard under a fixed stopping rule. Best PPO 0.576 vs pass mark 0.580. Calculation already captures most of the value; the AI helps only where the future matters.
- **Is it a digital twin?** No. A simulation-based planning tool.
- **Are the numbers real?** Physics is from published models; some parameters are our assumptions, each listed with a sensitivity range in `docs/assumptions.md`.
- **How do you know it is not luck?** Fixed seeds, separate train/validation/test seeds, paired comparisons with confidence intervals, pass marks written before the results.
- **Why is NOMA worse at 0 dBm?** At very low SNR the SIC and power-split overhead hurt the weak user. Plausible physics, not proven.
- **What is new?** The planning tool; the headroom (clairvoyant) test before training; the location-information result; honest negative results; Kathmandu 3-D line of sight; find-and-serve.

## 11. What to show in the tool
Run `streamlit run uav_dataset/dashboard.py`. Order (7-8 minutes): **Showcase** (pictures) - **Fly a disaster** (B0 vs B6) - **Compare: NOMA vs OMA** - **Compare: pilots** (include the AI, losing honestly) - **Kathmandu profile** in 2-D, then **3D flight** - **Plan** (battery and radio recommendation) - **About** (assumptions). Choose and test your seeds beforehand and keep screenshots as a backup.

## 12. Do not say
"Digital twin" - "real survivor data" - "the AI failed" (say: it does not beat strong pilots here, and why) - "find-and-serve locates people for rescue" (it serves better; positions are about 100 m accurate) - any find-and-serve number as final before the test completes.
