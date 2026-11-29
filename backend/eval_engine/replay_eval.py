"""E2: decision regret on replayed past days.

Synthetic transfer cases (a hospital pad to one of its two nearest trauma centers) are
replayed at real past moments from the held-out weather year. For each case the app's
suggestion, made with only the weather known at that moment, is scored against the best
choice under the weather that really followed (see app/core/replay.py).

Policies compared on exactly the same cases:
  ours            the app: forecaster + decision rule
  weather_now     the v0 rule: 90% if every airport is flyable right now, else 0%
  always_ground / always_air / always_both   fixed choices

Half the cases are drawn at random hours (mostly calm, like real life) and half from
"active" hours with a thunderstorm or unflyable weather within 3 hours at the pick-up
airport, because calm hours cannot tell the policies apart. Both groups are reported.
Road times and the aircraft are modeled or simulated in the replay, as in the app.

The same cases are also re-scored at other values of the app's one policy setting: how
many points of on-time chance an aircraft must add before it is suggested (SETTINGS_PTS).
The default (2 points) was fixed before the test year was first scored and is not changed
by these results; the table shows a hospital what a stricter setting would cost and save.

Run from backend/:
    python -m eval_engine.replay_eval            # 2,000 cases, about 15 minutes
    python -m eval_engine.replay_eval --cases 100

The test first ran with 400 cases (Nov 22). At the setting where the app sends an aircraft
as often as the old rule, 200 storm-hour cases were too few to tell the two apart, so on
Nov 26 it was enlarged to 2,000 with the same seed. Engine fixes made the same day changed
which cases are valid, so the 400-case numbers of Nov 22 are not a subset of this run; they
are in the git history. `summary_first_400_cases` in the result file summarizes the first
400 cases of the current run, to show what a test of that size can and cannot tell apart.
Writes eval/results/e2.json and docs/demo_days.md.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from datetime import datetime, timedelta, timezone
from statistics import mean

from app.core import decision, forecaster, history, replay, weather
from app.core.case import FLORIDA, build_case
from app.core.geo import DATA_DIR, haversine_mi, heliports, nearest_station
from app.core.ledger import Ledger

RESULTS = DATA_DIR.parent / "eval" / "results"
DOCS = DATA_DIR.parent / "docs"
HOSPITAL_WORDS = re.compile(r"HOSP|MED|HEALTH|MEML|RGNL|CLINIC|TRAUMA|SHANDS|BAPTIST|ADVENT", re.I)
DEADLINES = (90, 120, 150, 180)
MIN_FLIGHT_MI, MAX_FLIGHT_MI = 15, 70
VEHICLES = {"ground_only": 1, "air_only": 1, "air_and_ground": 2}
SETTINGS_PTS = (0, 2, 5, 10, 15, 20)   # 2 is the app default (decision.CLOSE_CALL)
HOUR = timedelta(hours=1)


def candidate_pairs() -> list[tuple[dict, dict]]:
    pads = heliports()
    with open(DATA_DIR / "seeds" / "trauma_centers.csv", newline="", encoding="utf-8") as f:
        trauma = [pads[r["faa_id"]] for r in csv.DictReader(f) if r["faa_id"] in pads]
    pairs = []
    for pad in pads.values():
        if not HOSPITAL_WORDS.search(pad["name"]):
            continue
        near = sorted((t for t in trauma if t["faa_id"] != pad["faa_id"]),
                      key=lambda t: haversine_mi(pad["lat"], pad["lon"], t["lat"], t["lon"]))[:2]
        pairs += [(pad, t) for t in near
                  if MIN_FLIGHT_MI <= haversine_mi(pad["lat"], pad["lon"], t["lat"], t["lon"]) <= MAX_FLIGHT_MI]
    return pairs


def active_hours(icao: str) -> list[datetime]:
    """Hours with a thunderstorm or unflyable weather within 3 hours at this airport."""
    recs = history.archive().get(icao, {})
    bad = {t for t, r in recs.items() if r.ts or not r.flyable}
    return sorted({t + k * HOUR for t in bad for k in range(-3, 4)} & set(recs))


def weather_now_choice(built, origin, dest, deadline, when) -> str:
    """The v0 rule the forecaster replaced: look only at the weather right now."""
    source = history.ArchiveWeather()
    statuses = []
    for st in built.stations:
        w = source.station(st, when)
        if w.observed_at is None:
            return "ground_only"
        statuses.append(not weather.problems(w.visibility_mi, w.ceiling_ft, w.wind_kt, w.gust_kt, w.thunderstorm))
    options = decision.evaluate(
        origin=origin, dest=dest, deadline_min=deadline, local_hour=built.local_hour,
        weekday=built.weekday,
        p_weather=0.9 if all(statuses) else 0.0, weather_reasons=[], ledger=Ledger(),
        road=built.road, base=built.base, wind=built.wind, temp_c=built.temp_c)
    return decision.recommend(options)


def run_case(origin: dict, dest: dict, deadline: int, when: datetime) -> dict | None:
    built = build_case(origin=origin, dest=dest, deadline_min=deadline, now=when,
                       source=history.ArchiveWeather())
    flew = replay.actual_weather(built)
    if flew is None:
        return None
    truth = replay.hindsight(built, origin, dest, deadline, flew)
    if any(o.status != "OK" for o in truth):
        return None  # out of range for the aircraft: nothing to compare
    weather_fact = next((f.value for f in built.out["facts"]
                         if f.label == "Chance the weather stays flyable for the flight"), None)
    # Same information for both: where the app had no usable weather (silent or far-away
    # airport) and fell back to ground, the old rule gets the same fallback.
    rule_choice = weather_now_choice(built, origin, dest, deadline, when) if weather_fact is not None else "ground_only"
    choices = {"ours": built.out["recommended"], "weather_now": rule_choice,
               "always_ground": "ground_only", "always_air": "air_only", "always_both": "air_and_ground"}
    return {"when": when.isoformat(timespec="minutes"), "origin": origin["faa_id"], "dest": dest["faa_id"],
            "origin_name": origin["name"], "dest_name": dest["name"], "deadline_min": deadline,
            "actual_flyable": flew, "forecast_chance_pct": weather_fact,
            "best": replay.score("ground_only", truth)["actual_best_strategy"],
            "policies": {name: {"choice": choice, **replay.score(choice, truth)} for name, choice in choices.items()},
            # The app's own options at that moment, decided again at each policy setting.
            "settings": {str(pts): {"choice": choice, **replay.score(choice, truth)}
                         for pts in SETTINGS_PTS
                         for choice in [decision.recommend(built.options, pts / 100)]}}


def stats(rows: list[dict], cases: list[dict]) -> dict:
    """One way of deciding, over a group of cases (rows[i] is its result on cases[i])."""
    return {
        "mean_regret_min": round(mean(r["regret_min"] for r in rows), 2),
        "mean_chance_on_time": round(mean(r["chance_on_time"] for r in rows), 4),
        "mean_chance_lost": round(mean(r["regret_chance"] for r in rows), 4),
        "picked_best_choice": round(mean(r["choice"] == r["actual_best_strategy"] for r in rows), 3),
        "vehicles_per_case": round(mean(VEHICLES[r["choice"]] for r in rows), 2),
        "aircraft_sent": round(mean(r["choice"] != "ground_only" for r in rows), 3),
        # An aircraft was sent and the weather then closed: a launch that helped nobody.
        "aircraft_sent_for_nothing": round(mean(r["choice"] != "ground_only" and not c["actual_flyable"]
                                                for r, c in zip(rows, cases)), 3),
    }


def versus_old_rule(rows: list[dict], cases: list[dict], rng: random.Random) -> dict:
    """The same cases decided by the old "weather right now" rule, subtracted case by case.
    The 95% range comes from re-drawing the cases 2,000 times (a paired bootstrap): if it
    includes 0, this many cases cannot tell the two apart."""
    rule = [c["policies"]["weather_now"] for c in cases]
    on_time = [100 * (r["chance_on_time"] - b["chance_on_time"]) for r, b in zip(rows, rule)]
    minutes = [r["regret_min"] - b["regret_min"] for r, b in zip(rows, rule)]

    def spread(diffs: list[float]) -> list[float]:
        means = sorted(mean(rng.choices(diffs, k=len(diffs))) for _ in range(2000))
        return [round(means[49], 2), round(means[1949], 2)]

    return {"on_time_pts": round(mean(on_time), 2), "on_time_pts_95": spread(on_time),
            "minutes_lost": round(mean(minutes), 2), "minutes_lost_95": spread(minutes)}


def summarize(cases: list[dict], seed: int = 0) -> dict:
    rng = random.Random(seed)   # its own stream: the cases drawn never depend on it
    settings = {}
    for pts in cases[0]["settings"]:
        rows = [c["settings"][pts] for c in cases]
        settings[pts] = {**stats(rows, cases), "vs_old_rule": versus_old_rule(rows, cases, rng)}
    policies = {name: stats([c["policies"][name] for c in cases], cases) for name in cases[0]["policies"]}
    # The fairest single comparison with the old rule: the setting that launches about as often.
    same = min(settings, key=lambda pts: abs(settings[pts]["aircraft_sent"] - policies["weather_now"]["aircraft_sent"]))
    return {"cases": len(cases), "weather_stayed_flyable": round(mean(c["actual_flyable"] for c in cases), 3),
            "policies": policies, "settings": settings, "setting_with_launches_closest_to_old_rule": same}


def weather_calibration(cases: list[dict]) -> list[dict]:
    """End-to-end check of the number shown on screen: when the app said "X% chance the
    weather stays flyable for the flight", how often did it stay flyable?"""
    bands = [(0, 50), (50, 70), (70, 85), (85, 95), (95, 101)]
    out = []
    for lo, hi in bands:
        hit = [c for c in cases if c["forecast_chance_pct"] is not None and lo <= c["forecast_chance_pct"] < hi]
        if hit:
            out.append({"app_said": f"{lo} to {min(hi, 100)}%", "cases": len(hit),
                        "mean_app_said_pct": round(mean(c["forecast_chance_pct"] for c in hit), 1),
                        "stayed_flyable_pct": round(100 * mean(c["actual_flyable"] for c in hit), 1)})
    return out


def demo_days(cases: list[dict], path) -> list[dict]:
    """Cases worth showing live, on three different days:
      saw it coming   the sky was fine at decision time, the old rule would have launched,
                      the app kept to ground, and the weather then closed
      saw it clearing the weather was bad at decision time, the old rule kept to ground,
                      the forecaster gave at least an even chance that it would hold, the
                      app sent the aircraft as well, and the flight got through
    A case only counts if the forecast itself pointed the right way. An aircraft the app
    sent on a low chance that happened to get through is luck, not foresight."""
    def kind(c) -> str | None:
        if c["forecast_chance_pct"] is None:
            return None  # the app had no weather to forecast from: nothing to show off
        ours, rule = c["policies"]["ours"]["choice"], c["policies"]["weather_now"]["choice"]
        if not c["actual_flyable"] and ours == "ground_only" and rule != "ground_only" and c["forecast_chance_pct"] < 50:
            return "saw it coming"
        if c["actual_flyable"] and ours != "ground_only" and rule == "ground_only" and c["forecast_chance_pct"] >= 50:
            return "saw it clearing"
        return None

    def strength(c) -> float:  # the more the forecast disagreed with "right now", the clearer the demo
        pct = c["forecast_chance_pct"] or 50
        return (100 - pct) if kind(c) == "saw it coming" else c["policies"]["weather_now"]["regret_min"]

    picks, seen_days = [], set()
    ranked = sorted((c for c in cases if kind(c)), key=strength, reverse=True)
    for wanted in ("saw it coming", "saw it coming", "saw it clearing"):
        for c in ranked:
            if kind(c) == wanted and c["when"][:10] not in seen_days:
                seen_days.add(c["when"][:10])
                picks.append({**c, "kind": wanted})
                break
    # One fixed case as well: the roughest hours of the year at Tampa, taken from the archive itself.
    tampa = history.archive().get("KTPA", {})
    pads = heliports()
    if tampa and "61FL" in pads and "7FD7" in pads:
        worst = max(tampa, key=lambda t: tampa[t].gust_max)
        rough = run_case(pads["61FL"], pads["7FD7"], 150, worst - 3 * HOUR)
        if rough is not None and rough["when"][:10] not in seen_days:
            picks.append({**rough, "kind": f"roughest weather of the year at Tampa (gusts {tampa[worst].gust_max:.0f} kt "
                                           f"three hours later)"})
    lines = ["# Demo days for the Time Machine", "",
             "Written by `python -m eval_engine.replay_eval` (task A6). Replayed cases from the held-out",
             "weather year where the forecaster disagreed with the old \"weather right now\" rule and turned",
             "out right. All patient cases are synthetic. Aircraft are simulated and road times are modeled.", ""]
    if not picks:
        lines.append("No case in this run met the bar. Run the eval again with more cases.")
    for i, c in enumerate(picks, 1):
        local = datetime.fromisoformat(c["when"]).astimezone(FLORIDA)
        ours, rule = c["policies"]["ours"], c["policies"]["weather_now"]
        happened = "it stayed flyable" if c["actual_flyable"] else "it did not stay flyable"
        story = {"saw it coming": "The sky looked fine, so the old rule would have launched an aircraft for nothing.",
                 "saw it clearing": f"The weather looked bad, so the old rule kept to ground and lost "
                                    f"{rule['regret_min']} min."}.get(c["kind"], "")
        lines += [f"## {i}. {local:%A %B %d, %Y, %I:%M %p} Florida time ({c['kind']})",
                  f"- From **{c['origin_name'].title()}** (`{c['origin']}`) to **{c['dest_name'].title()}** "
                  f"(`{c['dest']}`), deadline {c['deadline_min']} min",
                  f"- Replay time (UTC): `{c['when']}`",
                  f"- The app gave a {c['forecast_chance_pct']}% chance that the weather stays flyable for the "
                  f"flight. What happened: {happened}.",
                  f"- The app suggested `{ours['choice']}`. The \"weather right now\" rule would have picked "
                  f"`{rule['choice']}`. {story}", ""]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return picks


def write_results(out: dict, cases: list[dict]) -> None:
    """Per case, only the choice at each setting is kept (the scores are in the summary),
    and each case is one line so 2,000 of them stay readable in a diff."""
    def slim(c: dict) -> dict:
        return {**c, "settings": {pts: row["choice"] if isinstance(row, dict) else row
                                  for pts, row in c["settings"].items()}}
    body = json.dumps(out, indent=1)
    assert body.endswith("\n}")
    body = body[:-2] + ',\n "cases": [\n  ' + ",\n  ".join(json.dumps(slim(c)) for c in cases) + "\n ]\n}"
    json.loads(body)  # still one valid JSON document
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "e2.json").write_text(body + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=2024)
    args = ap.parse_args()
    span = history.available_range()
    if span is None:
        raise SystemExit("No replay archive. Run: python -m data_build.build_dataset")
    rng = random.Random(args.seed)
    pairs = candidate_pairs()
    first, last = span[0] + 8 * HOUR, span[1] - 6 * HOUR
    total_hours = int((last - first) / HOUR)

    groups: dict[str, list[dict]] = {"random_hours": [], "active_weather_hours": []}
    tries = 0
    while min(len(g) for g in groups.values()) < args.cases // 2 and tries < args.cases * 40:
        tries += 1
        origin, dest = rng.choice(pairs)
        group = "random_hours" if len(groups["random_hours"]) <= len(groups["active_weather_hours"]) else "active_weather_hours"
        if group == "random_hours":
            when = first + rng.randrange(total_hours) * HOUR
        else:
            hours = active_hours(nearest_station(origin["lat"], origin["lon"])[0]["icao"])
            hours = [h for h in hours if first <= h <= last]
            if not hours:
                continue
            when = rng.choice(hours)
        when += timedelta(minutes=rng.choice((0, 10, 20, 30, 40, 50)))
        case = run_case(origin, dest, rng.choice(DEADLINES), when)
        if case is not None:
            groups[group].append(case)

    every = groups["random_hours"] + groups["active_weather_hours"]
    summary = {name: summarize(cases, args.seed) for name, cases in groups.items() if cases}
    # What a 400-case test would have shown: the first 200 cases of each group.
    first_400 = {name: summarize(cases[:200], args.seed) for name, cases in groups.items() if len(cases) > 200}
    picks = demo_days(every, DOCS / "demo_days.md")
    active = summary.get("active_weather_hours", {}).get("policies", {})
    calm = summary.get("random_hours", {}).get("policies", {})
    n_active = summary.get("active_weather_hours", {}).get("cases", 0)
    model = forecaster.model_name()
    note = (f"Synthetic cases replayed on real {span[0].year} weather; aircraft simulated, road times modeled. "
            f"Compared with the old rule that looks only at the weather right now. Forecaster: {model}.")
    if model == forecaster.RULE_MODEL:
        note += " WARNING: the trained forecaster was not installed, so the app and the old rule are the same here."
        print("WARNING: no trained forecaster found; this run compares the rule with itself.")
    get = lambda group, policy, key: group.get(policy, {}).get(key)  # noqa: E731
    out = {
        "id": "E2", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "weather_year": span[0].year, "seed": args.seed, "forecaster": forecaster.model_name(),
        "summary": summary,
        "summary_first_400_cases": first_400,
        "weather_chance_check": weather_calibration(every),
        "demo_cases": picks,
        "how_to_read": "regret_min: minutes lost against the fastest choice under the weather that really "
                       "happened. aircraft_sent_for_nothing: an aircraft was sent and the weather then closed. "
                       "always_both loses no minutes by construction but sends an aircraft every time. "
                       "weather_chance_check: the chance shown on screen against how often the weather held. "
                       "settings: the app's own choices on the same cases at other values of its policy "
                       "setting (points of on-time chance an aircraft must add before it is suggested). "
                       f"The default, {round(decision.CLOSE_CALL * 100)} points, was fixed before this test "
                       "and was not tuned on it. vs_old_rule: the difference against the old rule on the "
                       "same cases, with a 95% range from re-drawing the cases; a range that includes 0 "
                       "means the test cannot tell the two apart.",
        "metrics": [
            {"id": "E2", "name": "Aircraft sent for nothing in active weather (share of cases)",
             "value": get(active, "ours", "aircraft_sent_for_nothing"),
             "baseline": get(active, "weather_now", "aircraft_sent_for_nothing"),
             "note": f"{n_active} cases with a storm or unflyable hour within 3 hours at the pick-up airport. "
                     f"Lower is better. {note}"},
            {"id": "E2", "name": "Minutes lost in active weather against the best choice in hindsight",
             "value": get(active, "ours", "mean_regret_min"), "baseline": get(active, "weather_now", "mean_regret_min"),
             "note": f"Lower is better. Sending both vehicles every time loses 0 minutes but launches an aircraft "
                     f"in every case. {note}"},
            {"id": "E2", "name": "Minutes lost at random hours against the best choice in hindsight",
             "value": get(calm, "ours", "mean_regret_min"), "baseline": get(calm, "weather_now", "mean_regret_min"),
             "note": f"{summary.get('random_hours', {}).get('cases', 0)} cases at random hours of the year. {note}"},
        ],
    }
    write_results(out, every)
    for name, s in summary.items():
        print(f"{name}: {s['cases']} cases, weather stayed flyable in {s['weather_stayed_flyable']:.0%}")
        print(f"  {'policy':14} {'min lost':>9} {'on time':>8} {'air sent':>9} {'for nothing':>12}")
        for policy, r in s["policies"].items():
            print(f"  {policy:14} {r['mean_regret_min']:>9.2f} {r['mean_chance_on_time']:>8.1%} "
                  f"{r['aircraft_sent']:>9.0%} {r['aircraft_sent_for_nothing']:>12.0%}")
    for name, s in summary.items():
        print(f"{name}: the app at other settings (points an aircraft must add)")
        for pts, r in s["settings"].items():
            v = r["vs_old_rule"]
            print(f"  {pts + ' pts':14} {r['mean_regret_min']:>9.2f} {r['mean_chance_on_time']:>8.1%} "
                  f"{r['aircraft_sent']:>9.0%} {r['aircraft_sent_for_nothing']:>12.0%}   vs old rule: on time "
                  f"{v['on_time_pts']:+.1f} pts {v['on_time_pts_95']}, minutes lost {v['minutes_lost']:+.1f} "
                  f"{v['minutes_lost_95']}")
        print(f"  launches closest to the old rule at {s['setting_with_launches_closest_to_old_rule']} pts")
    print("When the app said X% chance the weather holds for the flight:")
    for row in out["weather_chance_check"]:
        print(f"  {row['app_said']:>12}: {row['cases']:>4} cases, it held in {row['stayed_flyable_pct']}%")
    print(f"Wrote {RESULTS / 'e2.json'} and {DOCS / 'demo_days.md'} ({len(picks)} demo cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
