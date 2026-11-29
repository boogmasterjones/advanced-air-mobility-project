# Demo days for the Time Machine

Written by `python -m eval_engine.replay_eval` (task A6). Replayed cases from the held-out
weather year where the forecaster disagreed with the old "weather right now" rule and turned
out right. All patient cases are synthetic. Aircraft are simulated and road times are modeled.

## 1. Saturday March 16, 2024, 05:00 AM Florida time (saw it coming)
- From **Baycare South Florida Baptist Hospital** (`02FL`) to **Tampa General Hospital** (`61FL`), deadline 120 min
- Replay time (UTC): `2024-03-16T09:00+00:00`
- The app gave a 20% chance that the weather stays flyable for the flight. What happened: it did not stay flyable.
- The app suggested `ground_only`. The "weather right now" rule would have picked `air_and_ground`. The sky looked fine, so the old rule would have launched an aircraft for nothing.

## 2. Thursday September 12, 2024, 04:30 PM Florida time (saw it coming)
- From **Martin Meml Medical Center** (`44FL`) to **St Marys Hospital** (`64FD`), deadline 150 min
- Replay time (UTC): `2024-09-12T20:30+00:00`
- The app gave a 22% chance that the weather stays flyable for the flight. What happened: it did not stay flyable.
- The app suggested `ground_only`. The "weather right now" rule would have picked `air_and_ground`. The sky looked fine, so the old rule would have launched an aircraft for nothing.

## 3. Friday August 23, 2024, 05:10 AM Florida time (saw it clearing)
- From **Viera Hospital** (`8FA7`) to **Hca Florida Osceola Hospital** (`12FD`), deadline 150 min
- Replay time (UTC): `2024-08-23T09:10+00:00`
- The app gave a 69% chance that the weather stays flyable for the flight. What happened: it stayed flyable.
- The app suggested `air_and_ground`. The "weather right now" rule would have picked `ground_only`. The weather looked bad, so the old rule kept to ground and lost 57.9 min.

## 4. Wednesday October 09, 2024, 09:00 PM Florida time (roughest weather of the year at Tampa (gusts 81 kt three hours later))
- From **Tampa General Hospital** (`61FL`) to **Lakeland Rgnl Medical Center** (`7FD7`), deadline 150 min
- Replay time (UTC): `2024-10-10T01:00+00:00`
- The app gave a 0% chance that the weather stays flyable for the flight. What happened: it did not stay flyable.
- The app suggested `ground_only`. The "weather right now" rule would have picked `ground_only`. 

