# UAV-NOMA Disaster Network Planning Simulator

A simulation-based planning tool for a drone that carries a phone tower over a disaster area. It answers one
question: where should the drone fly, at what height, and how should it share its radio capacity, so that as many
survivors as possible stay connected before the battery runs out?

The drone shares its signal with NOMA, which lets two users use the same time and frequency. The project compares
hand-written flight rules with a controller that learns to fly from what a real drone could measure.

**Research question.** Can a crowd-aware reinforcement-learning controller adapt the drone's position, altitude and
power to shifting demand better than static and heuristic strategies under a battery limit?

This is a simulation, not a digital twin: results are conditional on the models in `uav_dataset/config.yaml`.

![The Kathmandu scenario](docs/book/figures/nepal_map.png)

*2 x 2 km of the Bagmati flood plain with its 12,061 real OpenStreetMap buildings, the flood band, and 300
reconstructed people. A scenario based on the September 2024 floods; the crowd is reconstructed from the map, not
real data.*

## What is in the repo

| Part | What it is |
| --- | --- |
| Disaster simulator | Up to 1,500 survivors in moving crowds, collapsed buildings that block line of sight, five mobility models including sudden switches between distant sites, a battery-limited drone |
| Radio model | Al-Hourani path loss with fading; NOMA and OMA compared at equal power and bandwidth |
| A real place | Kathmandu, with a 3D line of sight from every phone to the drone |
| Dataset | Over 800,000 rows of results, also exported to Excel |
| Programmed pilots | B0 to B7: stay parked, grid search, k-means, PSO, circle to save battery, leave at the right moment, measure then search |
| Learned controller | PPO and SAC seeing only what a real drone could measure, with a privileged critic used in training only |
| Quadcopter | Our own model with autopilot, tilt and thrust limits, motor lag, drag, wind and gusts, for the sim-to-sim gap |
| Dashboard | Streamlit: showcase, fly, compare, plan, 3D flight |
| Project book | 14 chapters with a PDF and figures; every decision recorded |
| Tests | 505 tests, ruff, and CI on every pull request |

## What the results say

Proven, with the pass mark written down before each experiment:

- **A drone that moves beats a parked one.** On moving crowds it serves 74 of every 100 people; parked in the middle, 43.
- **NOMA beats equally optimised OMA** in every situation tried: 3 to 5 more people per 100 on the synthetic maps, 8 to 13 in the final studies.
- **Slow circling uses less power than hovering.** Circling serves 26% more people per battery charge.
- **Partial position knowledge is enough.** If about half the phones report GPS every 30 seconds, the best pilot keeps 98% of what it gets with perfect knowledge, and 10 m or 50 m of error makes no difference.
- **The ranking holds on the real map.** On Kathmandu, the best pilot serves 78 of every 100 people with NOMA against 65 with OMA, and 89 of every 100 rescue workers are connected.

Not proven, and reported anyway:

- **The learned controller does not beat the best hand-written pilot.** On standing crowds it scored 0.576 against a pass mark of 0.580, because it finds the best spot and then flies past it. On walking crowds a drone that already knows where everyone will walk gains only 0.2% over a simple rule, so there is little room to learn.
- **A rule of thumb for where learning pays was not confirmed** on 8 fresh designs: it called 5 right and needed 7.

Test seeds 120-139 are read once, at the end. Negative results stay in the book.

## Run it

```bash
pip install -r requirements.txt

cd uav_dataset
python make_dataset.py all        # scenarios, trajectories and sweep CSVs (~1 min)
python -m pytest                  # simulator tests
python run_baselines.py --profile hard
```

The dashboard:

```bash
pip install -r requirements-dashboard.txt
streamlit run uav_dataset/dashboard.py    # from the repo root, then http://localhost:8501
```

Settings live in `uav_dataset/config.yaml`. `data/` is not in git; regenerate it. Seed splits are fixed and never
mixed: train 0-99, validation 100-119, test 120-139.

## Layout

```
uav_dataset/        simulator, Gymnasium env, baselines, RL, quadcopter, dashboard
docs/book/          the project book, 14 chapters with PDF and figures
docs/case_nepal/    the Kathmandu case study
docs/summary/       one page, in plain words, with every result
docs/prereg/        the rules fixed before each experiment runs
```

Start with [`docs/summary/summary.md`](docs/summary/summary.md) if you want the results without the detail.
