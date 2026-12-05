from datetime import date, datetime, timedelta, timezone


def _to_date(val) -> date | None:
    if not val:
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    s = str(val)
    if "T" in s:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    return date.fromisoformat(s[:10])


def _is_scheduled_day(check_dt: date, start_dt: date, cadence_type: str, interval_days: int) -> bool:
    if check_dt < start_dt:
        return False
    delta = (check_dt - start_dt).days
    if cadence_type == "daily":
        return True
    if cadence_type == "weekdays":
        return check_dt.weekday() < 5  # Mon=0 .. Fri=4
    if cadence_type == "weekly":
        return delta % 7 == 0
    if cadence_type == "every_n_days":
        step = max(1, int(interval_days))
        return delta % step == 0
    return False


def run_routine_auditor(supabase, user_id: str, profile: dict, existing_commitments: list[dict]) -> bool:
    """
    Universal On-Load Routine & Cadence Auditor:
    1. Audits Fitness protocol cadence (days_on / days_off) for skipped scheduled days.
    2. Audits Skills & Development daily drills for days with 0 logged practice.
    3. Audits all recurring_routines across every department & period (daily, weekdays, weekly, every N days):
       - Any missed past scheduled date -> auto-logs DISHONOURED commitment + -1.0 PT penalty + resets streak.
       - Any scheduled date == today -> auto-spawns PENDING commitment if not yet created.
    Returns True if any new commitments or profile penalties were written (caller should refresh data).
    """
    today = date.today()
    mutated = False
    breaches_added = 0

    # Index existing commitments for fast O(1) duplicate prevention
    existing_keys = set()
    for c in existing_commitments:
        existing_keys.add((c.get("department_name"), c.get("due_date"), c.get("title")))
        if c.get("routine_id"):
            existing_keys.add(("ROUTINE", str(c["routine_id"]), c.get("due_date")))

    # =========================================================
    # 1. AUDIT FITNESS CADENCE (e.g., 2-on / 1-off)
    # =========================================================
    proto_res = supabase.table("fitness_protocols").select("*").eq("user_id", user_id).execute()
    if proto_res.data:
        proto = proto_res.data[0]
        proto_name = proto.get("protocol_name", "Chest & Abs Standard")
        days_on = int(proto.get("workout_days_on", 2))
        days_off = int(proto.get("rest_days_off", 1))

        w_logs = (
            supabase.table("workout_logs")
            .select("workout_date, created_at")
            .eq("user_id", user_id)
            .order("workout_date", desc=False)
            .execute()
            .data
            or []
        )

        if w_logs:
            logged_dates = sorted({_to_date(r["workout_date"]) for r in w_logs if r.get("workout_date")})
            first_dt = logged_dates[0]
            logged_set = set(logged_dates)

            # Simulate cadence day-by-day from first workout up to yesterday
            consecutive_on = 0
            mandatory_rest_left = 0
            cursor = first_dt

            while cursor < today:
                if mandatory_rest_left > 0:
                    # Scheduled rest day — no workout expected
                    mandatory_rest_left -= 1
                    consecutive_on = 0
                else:
                    # Workout day expected
                    if cursor in logged_set:
                        consecutive_on += 1
                        if consecutive_on >= days_on and days_off > 0:
                            mandatory_rest_left = days_off
                            consecutive_on = 0
                    else:
                        # Skipped scheduled workout day!
                        due_iso = cursor.isoformat()
                        title = f"{proto_name} (Scheduled Session Missed)"
                        already_logged = any(
                            c.get("department_name") == "Fitness" and c.get("due_date") == due_iso
                            for c in existing_commitments
                        )
                        if not already_logged and ("Fitness", due_iso, title) not in existing_keys:
                            supabase.table("commitments").insert(
                                {
                                    "user_id": user_id,
                                    "department_name": "Fitness",
                                    "title": title,
                                    "due_date": due_iso,
                                    "is_done": False,
                                    "completion_ratio": 0.0,
                                    "failure_reason": f"Skipped scheduled workout day ({days_on}-on / {days_off}-off cadence) — no session logged.",
                                }
                            ).execute()
                            existing_keys.add(("Fitness", due_iso, title))
                            breaches_added += 1
                            mutated = True

                        # Advance cadence cleanly after a missed workout day
                        consecutive_on += 1
                        if consecutive_on >= days_on and days_off > 0:
                            mandatory_rest_left = days_off
                            consecutive_on = 0

                cursor += timedelta(days=1)

    # =========================================================
    # 2. AUDIT SKILLS & DEVELOPMENT DAILY DRILLS
    # =========================================================
    skills = supabase.table("user_skills").select("*").eq("user_id", user_id).execute().data or []
    s_logs = supabase.table("skill_practice_logs").select("*").eq("user_id", user_id).execute().data or []

    # Map (skill_id, date) -> total minutes logged
    skill_day_mins: dict[tuple[str, date], int] = {}
    for row in s_logs:
        d = _to_date(row.get("practice_date") or row.get("created_at"))
        if d and row.get("skill_id"):
            key = (str(row["skill_id"]), d)
            skill_day_mins[key] = skill_day_mins.get(key, 0) + int(row.get("duration_mins", 0))

    for sk in skills:
        daily_target = int(sk.get("daily_target_mins") or 0)
        if daily_target <= 0:
            continue
        start_dt = _to_date(sk.get("created_at")) or today
        sk_id = str(sk["id"])
        sk_name = sk.get("skill_name", "Skill Track")

        cursor = start_dt
        while cursor < today:
            mins_done = skill_day_mins.get((sk_id, cursor), 0)
            if mins_done < daily_target:
                due_iso = cursor.isoformat()
                title = f"[{sk_name}] Daily Drill ({daily_target}m Target)"
                already_exists = any(
                    c.get("department_name") == "Skills & Development"
                    and c.get("due_date") == due_iso
                    and sk_name in (c.get("title") or "")
                    for c in existing_commitments
                )
                if not already_exists and ("Skills & Development", due_iso, title) not in existing_keys:
                    ratio = round(min(0.99, mins_done / daily_target), 2) if mins_done > 0 else 0.0
                    reason = (
                        f"Logged only {mins_done}/{daily_target} mins on scheduled daily drill."
                        if mins_done > 0
                        else f"Skipped scheduled daily drill (0/{daily_target} mins logged)."
                    )
                    supabase.table("commitments").insert(
                        {
                            "user_id": user_id,
                            "department_name": "Skills & Development",
                            "title": title,
                            "due_date": due_iso,
                            "is_done": False,
                            "completion_ratio": ratio,
                            "failure_reason": reason,
                        }
                    ).execute()
                    existing_keys.add(("Skills & Development", due_iso, title))
                    if mins_done == 0:
                        breaches_added += 1
                    mutated = True
            cursor += timedelta(days=1)

    # =========================================================
    # 3. AUDIT UNIVERSAL RECURRING ROUTINES (ALL DEPARTMENTS)
    # =========================================================
    routines = (
        supabase.table("recurring_routines")
        .select("*")
        .eq("user_id", user_id)
        .eq("is_active", True)
        .execute()
        .data
        or []
    )

    for rt in routines:
        rt_id = str(rt["id"])
        dept = rt["department_name"]
        rt_title = rt["title"]
        cadence = rt.get("cadence_type", "daily")
        interval = int(rt.get("interval_days") or 1)
        start_dt = _to_date(rt.get("start_date")) or today

        cursor = start_dt
        while cursor <= today:
            if _is_scheduled_day(cursor, start_dt, cadence, interval):
                due_iso = cursor.isoformat()
                if ("ROUTINE", rt_id, due_iso) not in existing_keys:
                    if cursor < today:
                        # Missed past scheduled routine occurrence -> DISHONOURED
                        supabase.table("commitments").insert(
                            {
                                "user_id": user_id,
                                "department_name": dept,
                                "routine_id": rt_id,
                                "title": f"[ROUTINE] {rt_title}",
                                "due_date": due_iso,
                                "is_done": False,
                                "completion_ratio": 0.0,
                                "failure_reason": f"Missed scheduled {cadence.replace('_', ' ')} routine — not completed on {cursor.strftime('%b %d, %Y')}.",
                            }
                        ).execute()
                        breaches_added += 1
                        mutated = True
                    else:
                        # Today's scheduled routine occurrence -> spawn active PENDING commitment
                        supabase.table("commitments").insert(
                            {
                                "user_id": user_id,
                                "department_name": dept,
                                "routine_id": rt_id,
                                "title": f"[ROUTINE] {rt_title}",
                                "due_date": due_iso,
                                "is_done": False,
                                "completion_ratio": 0.0,
                            }
                        ).execute()
                        mutated = True
                    existing_keys.add(("ROUTINE", rt_id, due_iso))
            cursor += timedelta(days=1)

    # Apply streak reset & penalty points if any full days were skipped
    if breaches_added > 0:
        new_penalty = float(profile.get("penalty_points") or 0.0) + (breaches_added * 1.0)
        supabase.table("profiles").update(
            {
                "streak_days": 0,
                "penalty_points": new_penalty,
            }
        ).eq("id", user_id).execute()

    return mutated