"""Entry-aware extension of the frozen Fukuoka v1.4 fly-ticket reference.

The fly target remains boat 1, even if its course changes. Courses determine
attack weights, inside exhibition comparison and follower linkage; tickets
and existing win probabilities are always expressed in boat numbers.
"""
from __future__ import annotations

from fukuoka_fly_tickets_v14 import GRADE, num, tickets_v14


def tickets_with_actual_entry(race: dict) -> dict:
    racers = {int(z["lane"]): z for z in race.get("racers", [])
              if isinstance(z, dict) and str(z.get("lane", "")).isdigit()}
    if set(racers) != set(range(1, 7)):
        raise ValueError("six_racers_required")
    live = race.get("live") or {}
    direct = live.get("direct") or {}
    entry = direct.get("actual_entry")
    try:
        if entry:
            order = [int(boat) for boat in entry]
        elif direct.get("entry_changed"):
            raise ValueError("missing_actual_entry")
        else:
            courses = {boat: int(racers[boat].get("actual_course") or boat)
                       for boat in range(1, 7)}
            if sorted(courses.values()) != list(range(1, 7)):
                raise ValueError("invalid_actual_entry")
            order = sorted(courses, key=courses.get)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_actual_entry") from exc
    if sorted(order) != list(range(1, 7)):
        raise ValueError("invalid_actual_entry")
    course = {boat: c for c, boat in enumerate(order, 1)}
    if order == list(range(1, 7)):
        # Preserve the frozen reference behavior and output for standard entry.
        return tickets_v14(race)

    win = (race.get("prediction") or {}).get("win") or {}
    if any(str(i) not in win for i in range(1, 7)):
        raise ValueError("existing_win_probabilities_required")
    exhibition = {int(z["lane"]): z for z in
                  (live.get("exhibition") or {}).get("entries", [])
                  if isinstance(z, dict) and str(z.get("lane", "")).isdigit()}
    if set(exhibition) != set(range(1, 7)):
        raise ValueError("live_inputs_incomplete")

    def grade(i):
        return GRADE.get(str(racers[i].get("class") or ""), 0)

    def quality(i):
        z = racers[i]
        return (num(z.get("nat_win")) + 0.65 * grade(i)
                + num(z.get("motor_2")) / 35
                - (num(z.get("avg_st")) - 0.16) * 14)

    def attack(i):
        z = racers[i]
        return max(num(z.get("boaters_sashi_rate")) * (1 if course[i] == 2 else 0.35),
                   num(z.get("boaters_makuri_rate")) * (0.2 if course[i] == 2 else 1),
                   num(z.get("boaters_makuri_sashi_rate")))

    heads = []
    for i in range(2, 7):
        score = num(win[str(i)]) * 0.5 + quality(i) + attack(i) * 0.45
        own = exhibition[i]
        c = course[i]
        # Course 1 has no inside competitor; do not invent one.
        if c > 1:
            inner = exhibition[order[c - 2]]
            score += max(-6.0, min(4.0, (num(inner.get("start_time"))
                                        - num(own.get("start_time"))) * 14))
        score += (6.93 - num(own.get("exhibition_time"))) * 4
        score += (grade(i) - 1) * 1.5
        if num(own.get("start_time")) > 0.20:
            score -= 4
        heads.append((i, score))
    heads.sort(key=lambda z: -z[1])
    main, alternate = heads[0][0], heads[1][0]

    def link(i):
        delta = course[i] - course[main]
        return quality(i) + (1.6 if delta == 1 else 0) + (0.5 if delta == 2 else 0) - (1.2 if delta >= 3 else 0)

    followers = [i for i in range(2, 7) if i != main]
    followers.sort(key=lambda i: -link(i))
    tickets = []

    def add(h, j, k):
        if len({h, j, k}) == 3 and h != 1:
            combo = f"{h}-{j}-{k}"
            if combo not in tickets:
                tickets.append(combo)

    focus = followers[:3]
    for i in focus:
        add(main, 1, i)
        add(main, i, 1)
    for i in focus:
        for j in focus:
            if len(tickets) >= 8:
                break
            add(main, i, j)
    for i in [1, main, *followers]:
        for j in [main, 1, *followers]:
            if len(tickets) >= 10:
                break
            add(alternate, i, j)
    if len(tickets) != 10 or len(set(tickets)) != 10:
        raise RuntimeError("invalid_tickets")
    return {"version": "fukuoka_fly_tickets_v1.4_reference",
            "entryAdjustment": "actual_course_v1",
            "actualEntry": order,
            "mainHead": main, "alternateHead": alternate,
            "Main6": tickets[:6], "Zure2": tickets[6:8], "Ana2": tickets[8:10],
            "tickets": tickets, "stage": "live",
            "oddsUsed": False, "resultsUsed": False}
