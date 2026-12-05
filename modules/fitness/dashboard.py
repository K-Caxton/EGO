import time
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import streamlit as st
from components.branding import render_page_heading

DEFAULT_EXERCISES = [
    {"step": "01", "name": "Standard Push-Ups", "target": "15 Reps", "sets": 1, "focus": "Mid Chest & Triceps"},
    {"step": "02", "name": "Bicycle Crunches", "target": "20 Reps (10/side)", "sets": 1, "focus": "Obliques & Upper Abs"},
    {"step": "03", "name": "Decline Push-Ups", "target": "15 Reps", "sets": 1, "focus": "Upper Chest & Front Delts"},
    {"step": "04", "name": "Leg Raises", "target": "10 Reps", "sets": 1, "focus": "Lower Abs"},
    {"step": "05", "name": "Wide-Arm Push-Ups", "target": "15 Reps", "sets": 1, "focus": "Outer Chest"},
    {"step": "06", "name": "Forearm Plank", "target": "60 Seconds", "sets": 1, "focus": "Deep Core Stability"},
    {"step": "07", "name": "Diamond Push-Ups", "target": "10 Reps", "sets": 1, "focus": "Inner Chest & Triceps"},
]


def _get_or_init_protocol(supabase, user_id: str) -> dict:
    """Fetch user's custom protocol or initialize with the EGO 7-Exercise Standard."""
    res = supabase.table("fitness_protocols").select("*").eq("user_id", user_id).execute()
    if res.data:
        return res.data[0]

    default_payload = {
        "user_id": user_id,
        "protocol_name": "Chest & Abs Standard",
        "rounds": 3,
        "exercise_rest_sec": 45,
        "round_rest_sec": 180,
        "workout_days_on": 2,
        "rest_days_off": 1,
        "cooldown_hours": 20,
        "exercises": DEFAULT_EXERCISES,
    }
    inserted = supabase.table("fitness_protocols").insert(default_payload).execute()
    return inserted.data[0] if inserted.data else default_payload


def _parse_utc(ts_str: str) -> datetime:
    """Parse ISO timestamp from Supabase into timezone-aware UTC datetime."""
    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_fitness_performance(commitments: list[dict]) -> dict:
    """
    Calculates Fitness score modifier:
    - Partial workout sessions (0 < completion_ratio < 1.0): awards small partial effort credit
      (+0.4 * ratio) minus a mild shortfall penalty (-0.5 * (1 - ratio)) so effort is recognized
      without rewarding quitting.
    - Overdue unattempted fitness commitments (completion_ratio == 0 and past due): -1.0 pt penalty.
    """
    today = date.today()
    fitness_mod = 0.0
    partial_count = 0

    for c in commitments:
        if c.get("department_name") != "Fitness":
            continue
        ratio = float(c.get("completion_ratio") or (1.0 if c.get("is_done") else 0.0))
        if not c.get("is_done") and 0.0 < ratio < 1.0:
            partial_count += 1
            effort_bonus = ratio * 0.4
            shortfall_penalty = (1.0 - ratio) * 0.5
            fitness_mod += effort_bonus - shortfall_penalty
        elif not c.get("is_done") and ratio == 0.0 and c.get("due_date"):
            due_dt = date.fromisoformat(c["due_date"])
            if today > due_dt:
                fitness_mod -= 1.0

    return {
        "partial_count": partial_count,
        "net_modifier": round(fitness_mod, 2),
    }


def _format_remaining(td: timedelta) -> str:
    total_secs = max(0, int(td.total_seconds()))
    hours, rem = divmod(total_secs, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hours:02d}h {mins:02d}m {secs:02d}s"


def _evaluate_lock_and_cadence(
    logs: list[dict],
    days_on: int,
    days_off: int,
    cooldown_hours: int,
    rounds: int,
    exercise_count: int,
) -> dict:
    """
    Anti-cheat & cadence engine unique to each account:
    1. Enforces cooldown_hours after any logged session (prevents double-logging).
    2. Tracks consecutive sessions in the current block (e.g. 2 days on -> 1 day off).
    3. Locks tracker during mandatory rest days until the rest window expires.
    """
    now = datetime.now(timezone.utc)
    if not logs:
        return {
            "is_locked": False,
            "status_title": "WORKOUT DAY 01",
            "status_sub": f"Start your {days_on}-on / {days_off}-off cycle ({exercise_count} exercises × {rounds} rounds).",
            "lock_reason": "",
            "countdown": "",
            "day_in_cycle": 1,
        }

    parsed_logs = []
    for row in logs:
        raw_ts = row.get("completed_at") or row.get("created_at")
        if raw_ts:
            parsed_logs.append(_parse_utc(raw_ts))
    parsed_logs.sort(reverse=True)

    last_dt = parsed_logs[0]
    cooldown_end = last_dt + timedelta(hours=cooldown_hours)

    consecutive_sessions = 1
    for i in range(len(parsed_logs) - 1):
        gap = parsed_logs[i] - parsed_logs[i + 1]
        if gap <= timedelta(hours=36):
            consecutive_sessions += 1
        else:
            break

    block_pos = consecutive_sessions % days_on
    completed_full_block = (consecutive_sessions >= days_on) and (block_pos == 0)

    if now < cooldown_end:
        remaining = cooldown_end - now
        next_phase = (
            f"Mandatory Rest Day ({days_off}d)"
            if completed_full_block
            else f"Workout Day {block_pos + 1:02d} of {days_on:02d}"
        )
        return {
            "is_locked": True,
            "status_title": "SESSION LOCKED · LOGGED",
            "status_sub": f"Session recorded. Next phase ({next_phase}) unlocks after cooldown.",
            "lock_reason": "Anti-Cheat Lock: You have already logged this session. Checkboxes remain locked until your recovery window clears.",
            "countdown": _format_remaining(remaining),
            "day_in_cycle": days_on if completed_full_block else block_pos,
        }

    if completed_full_block:
        rest_end = last_dt + timedelta(hours=max(cooldown_hours, days_off * 24))
        if now < rest_end:
            remaining = rest_end - now
            return {
                "is_locked": True,
                "status_title": "MANDATORY REST DAY",
                "status_sub": f"{days_on} consecutive workout days logged. Recovery is non-negotiable.",
                "lock_reason": f"Rest Day Active ({days_off}-Day Recovery Window). Tracker unlocks automatically for Day 01.",
                "countdown": _format_remaining(remaining),
                "day_in_cycle": 0,
            }

        return {
            "is_locked": False,
            "status_title": "WORKOUT DAY 01",
            "status_sub": f"Rest complete. Fresh {days_on}-on / {days_off}-off cycle unlocked.",
            "lock_reason": "",
            "countdown": "",
            "day_in_cycle": 1,
        }

    next_day_num = block_pos + 1
    return {
        "is_locked": False,
        "status_title": f"WORKOUT DAY {next_day_num:02d} OF {days_on:02d}",
        "status_sub": (
            f"Final day before your {days_off}-day rest window. Execute all {rounds} rounds."
            if next_day_num == days_on
            else f"Execute {exercise_count} exercises × {rounds} rounds."
        ),
        "lock_reason": "",
        "countdown": "",
        "day_in_cycle": next_day_num,
    }


def render_fitness_module(supabase, user, profile: dict):
    protocol = _get_or_init_protocol(supabase, user.id)
    exercises = protocol.get("exercises") or DEFAULT_EXERCISES
    num_rounds = int(protocol.get("rounds", 3))
    ex_rest = int(protocol.get("exercise_rest_sec", 45))
    rnd_rest = int(protocol.get("round_rest_sec", 180))
    days_on = int(protocol.get("workout_days_on", 2))
    days_off = int(protocol.get("rest_days_off", 1))
    cooldown_hours = int(protocol.get("cooldown_hours", 20))
    proto_name = protocol.get("protocol_name", "Chest & Abs Standard")

    render_page_heading(
        "FITNESS DEPARTMENT.",
        f"{proto_name} · {len(exercises)} Exercises · {num_rounds} Rounds · {days_on} Days On / {days_off} Day Off.",
    )
    st.write("")

    logs_res = (
        supabase.table("workout_logs")
        .select("*")
        .eq("user_id", user.id)
        .order("created_at", desc=True)
        .execute()
    )
    logs = logs_res.data or []
    state = _evaluate_lock_and_cadence(
        logs, days_on, days_off, cooldown_hours, num_rounds, len(exercises)
    )

    # Top Metrics Row
    m1, m2, m3 = st.columns([1.7, 1, 1])
    with m1:
        countdown_html = (
            f"<div style='font-size: 12px; font-weight: 800; color: #FFFFFF; margin-top: 8px;'>UNLOCKS IN: <span style='color:#E32636;'>{state['countdown']}</span></div>"
            if state["is_locked"]
            else ""
        )
        st.markdown(
            f"""
            <div class="ego-card ego-card-accent" style="margin-bottom:0;">
                <div class="ego-rank-label">TODAY'S CADENCE STATUS</div>
                <div style="font-size: 22px; font-weight: 950; color: #E32636;">{state['status_title']}</div>
                <div style="font-size: 13px; color: #D4D4D8; margin-top: 6px;">{state['status_sub']}</div>
                {countdown_html}
            </div>
            """,
            unsafe_allow_html=True,
        )
    with m2:
        st.metric("TOTAL SESSIONS", len(logs), f"{days_on} On / {days_off} Off Split")
    with m3:
        total_rounds = sum(row.get("rounds_completed", num_rounds) for row in logs)
        st.metric("FULL ROUNDS LOGGED", total_rounds, f"Cooldown: {cooldown_hours}h Between Sessions")

    st.write("")
    tab_session, tab_customize, tab_timer, tab_history = st.tabs(
        ["LIVE SESSION TRACKER", "CUSTOMIZE PROTOCOL", "REST TIMERS", "WORKOUT HISTORY"]
    )

    # =========================================================
    # TAB 1: LIVE DYNAMIC SESSION TRACKER (Strict Round Enforcement)
    # =========================================================
    with tab_session:
        if state["is_locked"]:
            st.markdown(
                f"""
                <div class="ego-rank-box" style="margin-bottom: 18px;">
                    <div class="ego-rank-label">ACCESS RESTRICTED · INTEGRITY ENFORCED</div>
                    <div style="font-size: 28px; font-weight: 950; color: #FFFFFF; margin: 6px 0;">
                        NEXT SESSION UNLOCKS IN {state['countdown']}
                    </div>
                    <div style="font-size: 13px; color: #A1A1AA; max-width: 620px; margin: 0 auto;">
                        {state['lock_reason']}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        st.markdown(
            f"""
            <div style="font-size: 13px; color: #A1A1AA; margin-bottom: 14px;">
                <strong>Active Rules:</strong> {ex_rest}s rest between exercises · {rnd_rest // 60}m {rnd_rest % 60}s rest between rounds.
                All <strong>{num_rounds}/{num_rounds} rounds</strong> must be completed for the standard to be marked <strong>HONOURED</strong>; partial sessions award fractional credit but are recorded as <strong>DISHONOURED</strong>.
            </div>
            """,
            unsafe_allow_html=True,
        )

        if "fitness_checks" not in st.session_state:
            st.session_state.fitness_checks = {}
        if "fitness_session_id" not in st.session_state:
            st.session_state.fitness_session_id = 0

        sid = st.session_state.fitness_session_id
        completed_boxes = 0
        total_boxes = len(exercises) * num_rounds
        round_checked_counts = {r: 0 for r in range(1, num_rounds + 1)}

        for start_idx in range(0, num_rounds, 3):
            chunk = range(start_idx + 1, min(start_idx + 4, num_rounds + 1))
            r_cols = st.columns(len(chunk))
            for col_i, round_num in enumerate(chunk):
                with r_cols[col_i]:
                    st.markdown(
                        f"""
                        <div class="ego-card" style="padding: 16px; margin-bottom: 10px;">
                            <div class="ego-rank-label">ROUND {round_num:02d} OF {num_rounds:02d}</div>
                            <div style="font-size: 13px; color: #A1A1AA;">
                                {"Final round. Finish strong." if round_num == num_rounds else f"Follow with {rnd_rest}s rest."}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                    for idx, ex in enumerate(exercises):
                        step_label = f"{idx + 1:02d}"
                        sets_suffix = f" ({ex.get('sets', 1)} sets)" if int(ex.get("sets", 1)) > 1 else ""
                        key = f"s{sid}_r{round_num}_ex{idx}_{ex['name']}"
                        checked = st.checkbox(
                            f"**{step_label}. {ex['name']}** — `{ex['target']}{sets_suffix}`",
                            value=False if state["is_locked"] else st.session_state.fitness_checks.get(key, False),
                            key=key,
                            disabled=state["is_locked"],
                        )
                        if not state["is_locked"]:
                            st.session_state.fitness_checks[key] = checked
                            if checked:
                                completed_boxes += 1
                                round_checked_counts[round_num] += 1

        st.write("")
        if not state["is_locked"]:
            progress_pct = (completed_boxes / total_boxes) if total_boxes > 0 else 0.0
            st.progress(progress_pct)
            st.caption(
                f"Session Progress: {completed_boxes} / {total_boxes} exercise blocks completed ({round(progress_pct * 100)}%)"
            )

            ex_per_round = len(exercises)
            full_rounds = sum(1 for c in round_checked_counts.values() if c == ex_per_round)
            partial_rounds = sum(1 for c in round_checked_counts.values() if 0 < c < ex_per_round)
            missed_rounds = sum(1 for c in round_checked_counts.values() if c == 0)
            standard_met = (full_rounds == num_rounds) and (completed_boxes == total_boxes)

            if not standard_met and completed_boxes > 0:
                st.warning(
                    f"Incomplete Standard ({full_rounds} full, {partial_rounds} partial, {missed_rounds} unattempted out of {num_rounds} rounds). Logging now records partial effort credit while marking the commitment DISHONOURED."
                )

            with st.form("complete_workout_form"):
                notes = st.text_input(
                    "Session Notes (Optional)",
                    placeholder="Form quality, fatigue level, or reason for stopping early...",
                )
                btn_label = (
                    "LOG COMPLETED WORKOUT (HONOUR STANDARD)"
                    if standard_met
                    else "END & LOG INCOMPLETE SESSION (DISHONOUR STANDARD)"
                )
                if st.form_submit_button(btn_label, width="stretch"):
                    if completed_boxes == 0:
                        st.error("Check at least one completed exercise block before logging a session.")
                    else:
                        now_iso = datetime.now(timezone.utc).isoformat()
                        effective_rounds = round(completed_boxes / ex_per_round, 1)
                        completion_ratio = round(completed_boxes / total_boxes, 2) if total_boxes > 0 else 0.0

                        if standard_met:
                            failure_note = None
                            title_tag = f"{num_rounds}/{num_rounds} Rounds Completed"
                        else:
                            breakdown_parts = []
                            if full_rounds > 0:
                                breakdown_parts.append(f"{full_rounds} full round(s)")
                            if partial_rounds > 0:
                                breakdown_parts.append(f"{partial_rounds} partial round(s)")
                            if missed_rounds > 0:
                                breakdown_parts.append(f"{missed_rounds} round(s) not done")
                            failure_note = (
                                f"Completed only {effective_rounds:g}/{num_rounds} rounds "
                                f"({', '.join(breakdown_parts)} — {completed_boxes}/{total_boxes} exercises)."
                            )
                            title_tag = f"{effective_rounds:g}/{num_rounds} Rounds — INCOMPLETE"

                        supabase.table("workout_logs").insert(
                            {
                                "user_id": user.id,
                                "workout_date": date.today().isoformat(),
                                "completed_at": now_iso,
                                "session_type": f"{proto_name} ({len(exercises)} Exercises)",
                                "rounds_completed": full_rounds,
                                "notes": notes.strip() or failure_note,
                            }
                        ).execute()

                        supabase.table("commitments").insert(
                            {
                                "user_id": user.id,
                                "department_name": "Fitness",
                                "title": f"{proto_name} ({title_tag})",
                                "due_date": date.today().isoformat(),
                                "is_done": standard_met,
                                "completion_ratio": 1.0 if standard_met else completion_ratio,
                                "failure_reason": failure_note,
                            }
                        ).execute()

                        if standard_met:
                            new_streak = profile.get("streak_days", 0) + 1
                            supabase.table("profiles").update({"streak_days": new_streak}).eq("id", user.id).execute()
                            st.success("100% Standard Honoured! Session locked until your next scheduled window.")
                        else:
                            st.error(f"Session logged as DISHONOURED (partial credit applied): {failure_note}")

                        st.session_state.fitness_checks = {}
                        st.session_state.fitness_session_id += 1
                        st.rerun()

    # =========================================================
    # TAB 2: CUSTOMIZE PROTOCOL (Structure, Cadence & Exercises)
    # =========================================================
    with tab_customize:
        st.markdown(
            """
            <div class="ego-card">
                <div class="ego-rank-label">SCALE YOUR STANDARD & CADENCE</div>
                <div style="font-size: 14px; color: #D4D4D8;">
                    Customize rounds, rest intervals, your workout-to-rest day split (default 2 days on / 1 day off), and cooldown lock duration.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.form("protocol_settings_form"):
            s1, s2, s3, s4 = st.columns([2, 1, 1, 1])
            with s1:
                new_proto_name = st.text_input("Routine Name", value=proto_name)
            with s2:
                new_rounds = st.number_input("Rounds", min_value=1, max_value=12, value=num_rounds)
            with s3:
                new_ex_rest = st.number_input("Exercise Rest (s)", min_value=10, max_value=300, value=ex_rest, step=5)
            with s4:
                new_rnd_rest = st.number_input("Round Rest (s)", min_value=30, max_value=600, value=rnd_rest, step=15)

            c1, c2, c3 = st.columns(3)
            with c1:
                new_days_on = st.number_input(
                    "Workout Days On (Before Rest)", min_value=1, max_value=14, value=days_on
                )
            with c2:
                new_days_off = st.number_input(
                    "Mandatory Rest Days Off", min_value=0, max_value=7, value=days_off
                )
            with c3:
                new_cooldown = st.number_input(
                    "Session Lock Cooldown (Hours)", min_value=6, max_value=48, value=cooldown_hours, step=1
                )

            if st.form_submit_button("SAVE ROUTINE & CADENCE RULES", width="stretch"):
                supabase.table("fitness_protocols").update(
                    {
                        "protocol_name": new_proto_name.strip() or "Chest & Abs Standard",
                        "rounds": int(new_rounds),
                        "exercise_rest_sec": int(new_ex_rest),
                        "round_rest_sec": int(new_rnd_rest),
                        "workout_days_on": int(new_days_on),
                        "rest_days_off": int(new_days_off),
                        "cooldown_hours": int(new_cooldown),
                    }
                ).eq("user_id", user.id).execute()
                st.success("Routine structure & cadence lock rules updated.")
                st.rerun()

        st.write("")
        st.subheader("EXERCISE LINEUP")

        with st.form("add_exercise_form", clear_on_submit=True):
            e1, e2, e3, e4, e5 = st.columns([2.2, 1.5, 0.8, 1.8, 0.9])
            with e1:
                ex_name = st.text_input("Exercise", placeholder="e.g., Archer Push-Ups / Pull-Ups")
            with e2:
                ex_target = st.text_input("Target", placeholder="e.g., 12 Reps or 90s")
            with e3:
                ex_sets = st.number_input("Sets", min_value=1, max_value=10, value=1)
            with e4:
                ex_focus = st.text_input("Focus", placeholder="Muscle group / focus")
            with e5:
                st.write("")
                st.write("")
                if st.form_submit_button("ADD", width="stretch") and ex_name.strip():
                    updated_list = list(exercises)
                    updated_list.append(
                        {
                            "step": f"{len(updated_list) + 1:02d}",
                            "name": ex_name.strip(),
                            "target": ex_target.strip() or "15 Reps",
                            "sets": int(ex_sets),
                            "focus": ex_focus.strip() or "Custom",
                        }
                    )
                    supabase.table("fitness_protocols").update({"exercises": updated_list}).eq("user_id", user.id).execute()
                    st.rerun()

        for idx, ex in enumerate(exercises):
            c_info, c_del = st.columns([0.9, 0.1])
            with c_info:
                st.markdown(
                    f"**{idx + 1:02d}. {ex['name']}** · `{ex['target']}` · `{ex.get('sets', 1)} set(s)` — *{ex.get('focus', '')}*"
                )
            with c_del:
                if len(exercises) > 1 and st.button("✕", key=f"rm_ex_{idx}", help="Remove exercise"):
                    updated_list = [item for j, item in enumerate(exercises) if j != idx]
                    for j, item in enumerate(updated_list):
                        item["step"] = f"{j + 1:02d}"
                    supabase.table("fitness_protocols").update({"exercises": updated_list}).eq("user_id", user.id).execute()
                    st.rerun()

        st.write("")
        if st.button("RESET TO EGO DEFAULT STANDARD (7 EXERCISES × 3 ROUNDS · 2 ON / 1 OFF)"):
            supabase.table("fitness_protocols").update(
                {
                    "protocol_name": "Chest & Abs Standard",
                    "rounds": 3,
                    "exercise_rest_sec": 45,
                    "round_rest_sec": 180,
                    "workout_days_on": 2,
                    "rest_days_off": 1,
                    "cooldown_hours": 20,
                    "exercises": DEFAULT_EXERCISES,
                }
            ).eq("user_id", user.id).execute()
            st.session_state.fitness_checks = {}
            st.session_state.fitness_session_id += 1
            st.success("Restored to the original EGO 7-Exercise Chest & Abs Standard.")
            st.rerun()

    # =========================================================
    # TAB 3: BUILT-IN REST & PLANK TIMERS
    # =========================================================
    with tab_timer:
        st.markdown(
            """
            <div class="ego-card">
                <div class="ego-rank-label">PRECISION INTERVALS</div>
                <div style="font-size: 14px; color: #D4D4D8;">
                    Timers automatically sync with your protocol's custom rest intervals, plus a custom seconds timer for timed holds.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        t1, t2, t3 = st.columns(3)
        duration = 0
        label = ""

        with t1:
            if st.button(f"{ex_rest}s EXERCISE REST", width="stretch"):
                duration, label = ex_rest, "EXERCISE REST"
        with t2:
            if st.button("60s PLANK / HOLD", width="stretch"):
                duration, label = 60, "TIMED HOLD"
        with t3:
            if st.button(f"{rnd_rest}s ROUND BREAK", width="stretch"):
                duration, label = rnd_rest, "ROUND RECOVERY BREAK"

        c_sec, c_btn = st.columns([2, 1])
        with c_sec:
            custom_sec = st.number_input("Custom Timer (seconds)", min_value=5, max_value=900, value=90, step=5)
        with c_btn:
            st.write("")
            st.write("")
            if st.button("START CUSTOM TIMER", width="stretch"):
                duration, label = int(custom_sec), f"{custom_sec}s CUSTOM INTERVAL"

        if duration > 0:
            timer_placeholder = st.empty()
            for remaining in range(duration, -1, -1):
                mins, secs = divmod(remaining, 60)
                timer_placeholder.markdown(
                    f"""
                    <div class="ego-rank-box" style="margin-top: 16px;">
                        <div class="ego-rank-label">{label}</div>
                        <div class="ego-rank-letter">{mins:02d}:{secs:02d}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if remaining > 0:
                    time.sleep(1)
            st.success(f"{label} COMPLETE — NEXT SET.")

    # =========================================================
    # TAB 4: WORKOUT HISTORY
    # =========================================================
    with tab_history:
        if not logs:
            st.info("No workout sessions logged yet. Complete your first session in Tab 1.")
        else:
            df = pd.DataFrame(
                [
                    {
                        "Date": row["workout_date"],
                        "Protocol": row["session_type"],
                        "Full Rounds": row["rounds_completed"],
                        "Notes / Audit": row.get("notes") or "—",
                    }
                    for row in logs
                ]
            )
            st.dataframe(df, width="stretch", hide_index=True)