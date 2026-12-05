import time
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import streamlit as st
from components.branding import render_page_heading


def _parse_utc(ts_str: str) -> datetime:
    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_academic_performance(units: list[dict], tasks: list[dict], logs: list[dict]) -> dict:
    """
    Computes cumulative study hours, grade variance, and deadline timing variance:
    - Study deficit (< target) -> negative points; surplus (> target) -> proportional bonus.
    - Assessment score < target -> negative points; > target -> proportional bonus.
    - Early submission -> proportional bonus; overdue/late -> negative penalty.
    """
    now = datetime.now(timezone.utc)
    today = date.today()
    week_ago = now - timedelta(days=7)

    # 1. Study Hours Variance (7-day logged vs committed weekly target)
    weekly_mins = sum(
        row["duration_minutes"]
        for row in logs
        if row.get("completed_at") and _parse_utc(row["completed_at"]) >= week_ago
    )
    weekly_hrs = weekly_mins / 60.0
    committed_hrs = sum(float(u.get("weekly_hours_target", 0.0)) for u in units)

    if committed_hrs > 0:
        hrs_diff = weekly_hrs - committed_hrs
        if hrs_diff < 0:
            hours_mod = max(-10.0, (hrs_diff / committed_hrs) * 10.0)
        else:
            hours_mod = (hrs_diff / committed_hrs) * 8.0
    else:
        hrs_diff = 0.0
        hours_mod = 0.0

    # 2. Assessment Score Variance (Actual vs Target)
    grade_mod = 0.0
    for t in tasks:
        if t.get("is_done") and t.get("actual_score") is not None:
            max_sc = float(t.get("max_score") or 100.0)
            tgt_sc = float(t.get("target_score") or 80.0)
            act_sc = float(t["actual_score"])
            if max_sc > 0:
                pct_diff = ((act_sc - tgt_sc) / max_sc) * 100.0
                grade_mod += (pct_diff * 0.25) if pct_diff >= 0 else (pct_diff * 0.35)

    # 3. Deadline Timing Variance (Early submission bonus vs Overdue/Late penalty)
    deadline_mod = 0.0
    for t in tasks:
        due_dt = date.fromisoformat(t["due_date"])
        if t.get("is_done"):
            sub_date = (
                _parse_utc(t["submitted_at"]).date()
                if t.get("submitted_at")
                else today
            )
            days_early = (due_dt - sub_date).days
            if days_early > 0:
                deadline_mod += min(7, days_early) * 0.6
            elif days_early < 0:
                deadline_mod += days_early * 1.2
        else:
            days_overdue = (today - due_dt).days
            if days_overdue > 0:
                deadline_mod -= days_overdue * 1.5

    net_modifier = round(hours_mod + grade_mod + deadline_mod, 2)
    return {
        "weekly_hrs": round(weekly_hrs, 2),
        "committed_hrs": round(committed_hrs, 2),
        "hrs_diff": round(hrs_diff, 2),
        "hours_mod": round(hours_mod, 2),
        "grade_mod": round(grade_mod, 2),
        "deadline_mod": round(deadline_mod, 2),
        "net_modifier": net_modifier,
    }


def render_academics_module(supabase, user, profile: dict):
    render_page_heading(
        "ACADEMICS DEPARTMENT.",
        "Commit your hours, set your grade targets, and earn bonuses—or take the penalty.",
    )
    st.write("")

    units = (
        supabase.table("academic_units")
        .select("*")
        .eq("user_id", user.id)
        .order("created_at")
        .execute()
        .data
        or []
    )

    tasks = (
        supabase.table("academic_tasks")
        .select("*")
        .eq("user_id", user.id)
        .order("due_date")
        .execute()
        .data
        or []
    )

    logs = (
        supabase.table("study_logs")
        .select("*")
        .eq("user_id", user.id)
        .order("completed_at", desc=True)
        .execute()
        .data
        or []
    )

    now = datetime.now(timezone.utc)
    total_mins = sum(row["duration_minutes"] for row in logs)
    perf = compute_academic_performance(units, tasks, logs)

    # Top Metrics Row
    m1, m2, m3 = st.columns([1.6, 1, 1])
    with m1:
        diff = perf["hrs_diff"]
        diff_label = f"+{diff}h SURPLUS BONUS" if diff >= 0 else f"{diff}h DEFICIT PENALTY"
        diff_color = "#22C55E" if diff >= 0 else "#E32636"
        st.markdown(
            f"""
            <div class="ego-card ego-card-accent" style="margin-bottom:0;">
                <div class="ego-rank-label">7-DAY COMMITTED STUDY BALANCE</div>
                <div style="font-size: 24px; font-weight: 950; color: #FFFFFF;">
                    {perf['weekly_hrs']} / {perf['committed_hrs']} HRS
                </div>
                <div style="font-size: 12px; font-weight: 800; color: {diff_color}; margin-top: 4px;">
                    {diff_label} ({perf['hours_mod']:+.2f} PTS)
                </div>
                <div style="font-size: 12px; color: #A1A1AA; margin-top: 4px;">
                    All-Time Cumulative: <strong>{round(total_mins / 60.0, 1)} Hours</strong> across {len(logs)} sessions.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with m2:
        net = perf["net_modifier"]
        st.metric(
            "NET EGO SCORE IMPACT",
            f"{net:+.2f} PTS",
            f"Grades {perf['grade_mod']:+.1f} · Deadlines {perf['deadline_mod']:+.1f}",
        )
    with m3:
        pending_tasks = [t for t in tasks if not t["is_done"]]
        st.metric("ACTIVE UNITS / TASKS", f"{len(units)} Units", f"{len(pending_tasks)} Pending Deliverables")

    st.write("")
    tab_focus, tab_deadlines, tab_units, tab_history = st.tabs(
        ["LOG STUDY HOURS", "CATS & DEADLINES", "UNIT ROSTER", "STUDY AUDIT LOG"]
    )

    # =========================================================
    # TAB 1: LOG STUDY HOURS
    # =========================================================
    with tab_focus:
        if not units:
            st.info("Add at least one unit in **UNIT ROSTER** first and set the weekly hours you commit to it.")
        else:
            unit_options = [f"{u['unit_code']} — {u['unit_name']}" for u in units]

            last_log_dt = _parse_utc(logs[0]["completed_at"]) if logs and logs[0].get("completed_at") else None
            cooldown_active = False
            wait_mins = 0
            if last_log_dt and (now - last_log_dt) < timedelta(minutes=10):
                cooldown_active = True
                wait_mins = max(1, int((timedelta(minutes=10) - (now - last_log_dt)).total_seconds() // 60) + 1)

            c_left, c_right = st.columns([1.25, 1])

            with c_left:
                st.markdown(
                    """
                    <div class="ego-card">
                        <div class="ego-rank-label">KEY IN YOUR STUDY TIME</div>
                        <div style="font-size: 13px; color: #A1A1AA;">
                            Enter the exact hours & minutes you studied. Cumulative time is tracked per unit against your committed weekly target.
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if cooldown_active:
                    st.warning(f"Integrity Cooldown: Next study entry unlocks in {wait_mins} min(s).")

                with st.form("log_study_form", clear_on_submit=True):
                    selected_unit = st.selectbox("Select Course / Unit", unit_options)

                    t_col1, t_col2 = st.columns(2)
                    with t_col1:
                        hrs_input = st.number_input(
                            "Hours Studied",
                            min_value=0.0,
                            max_value=12.0,
                            value=1.5,
                            step=0.5,
                            help="Enter hours studied (e.g., 1.5 for 1 hr 30 mins, 2.0 for 2 hrs).",
                        )
                    with t_col2:
                        extra_mins = st.number_input(
                            "Additional Minutes",
                            min_value=0,
                            max_value=59,
                            value=0,
                            step=5,
                            help="Optional extra minutes on top of hours.",
                        )

                    topic = st.text_input(
                        "Topic / Work Completed",
                        placeholder="e.g., Past Paper 2024, Chapter 4 Problem Set...",
                    )

                    if st.form_submit_button("COMMIT HOURS & UPDATE RANK", width="stretch", disabled=cooldown_active):
                        total_session_mins = int(round(hrs_input * 60)) + int(extra_mins)
                        if total_session_mins < 10:
                            st.warning("Minimum valid study entry is 10 minutes.")
                        else:
                            unit_code = selected_unit.split(" — ")[0].strip()
                            now_iso = datetime.now(timezone.utc).isoformat()
                            hrs_display = round(total_session_mins / 60.0, 2)

                            supabase.table("study_logs").insert(
                                {
                                    "user_id": user.id,
                                    "unit_code": unit_code,
                                    "duration_minutes": total_session_mins,
                                    "topic": topic.strip() or None,
                                    "completed_at": now_iso,
                                }
                            ).execute()

                            supabase.table("commitments").insert(
                                {
                                    "user_id": user.id,
                                    "department_name": "Academics",
                                    "title": f"[{unit_code}] Logged {hrs_display}h Study" + (f": {topic.strip()}" if topic.strip() else ""),
                                    "is_done": True,
                                }
                            ).execute()

                            new_streak = profile.get("streak_days", 0) + 1
                            supabase.table("profiles").update({"streak_days": new_streak}).eq("id", user.id).execute()

                            st.success(f"Logged {hrs_display} hrs ({total_session_mins} mins) for {unit_code}!")
                            st.rerun()

            with c_right:
                st.markdown(
                    """
                    <div class="ego-card">
                        <div class="ego-rank-label">OPTIONAL FOCUS STOPWATCH / TIMER</div>
                        <div style="font-size: 13px; color: #A1A1AA;">
                            Use a live countdown block if you want enforced deep-work pacing before logging your hours.
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                preset_mins = st.selectbox(
                    "Countdown Block",
                    [25, 45, 50, 60, 90],
                    index=2,
                    format_func=lambda x: f"{x} Minutes Focus Block",
                )
                if st.button("START FOCUS COUNTDOWN", width="stretch"):
                    timer_box = st.empty()
                    for remaining in range(preset_mins * 60, -1, -1):
                        mins, secs = divmod(remaining, 60)
                        timer_box.markdown(
                            f"""
                            <div class="ego-rank-box" style="margin-top: 12px;">
                                <div class="ego-rank-label">DEEP WORK IN PROGRESS</div>
                                <div class="ego-rank-letter">{mins:02d}:{secs:02d}</div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                        if remaining > 0:
                            time.sleep(1)
                    st.success("BLOCK COMPLETE — KEY IN YOUR HOURS ON THE LEFT.")

    # =========================================================
    # TAB 2: CATS & DEADLINES (1-to-1 Command Center Sync)
    # =========================================================
    with tab_deadlines:
        unit_codes = [u["unit_code"] for u in units] if units else ["GENERAL"]

        with st.form("add_academic_task_form", clear_on_submit=True):
            r1_c1, r1_c2, r1_c3 = st.columns([1.1, 1.2, 2.7])
            with r1_c1:
                t_unit = st.selectbox("Unit Code", unit_codes)
            with r1_c2:
                t_type = st.selectbox("Type", ["CAT", "Assignment", "Lab / Project", "Final Exam"])
            with r1_c3:
                t_title = st.text_input("Title", placeholder="e.g., CAT 1, Research Proposal...")

            r2_c1, r2_c2, r2_c3, r2_c4 = st.columns([1.2, 1.2, 1.3, 1.3])
            with r2_c1:
                t_max = st.number_input(
                    "Out Of (Max Marks / %)",
                    min_value=1.0,
                    max_value=500.0,
                    value=15.0,
                    step=1.0,
                )
            with r2_c2:
                t_target = st.number_input(
                    "Your Target Score",
                    min_value=0.0,
                    max_value=500.0,
                    value=13.0,
                    step=0.5,
                )
            with r2_c3:
                t_due = st.date_input("Deadline / Exam Date", value=date.today() + timedelta(days=3))
            with r2_c4:
                st.write("")
                st.write("")
                if st.form_submit_button("ADD DELIVERABLE", width="stretch") and t_title.strip():
                    safe_target = min(float(t_target), float(t_max))
                    target_pct = round((safe_target / float(t_max)) * 100, 1)

                    inserted_task = (
                        supabase.table("academic_tasks")
                        .insert(
                            {
                                "user_id": user.id,
                                "unit_code": t_unit,
                                "task_type": t_type,
                                "title": t_title.strip(),
                                "max_score": float(t_max),
                                "target_score": safe_target,
                                "due_date": t_due.isoformat(),
                                "is_done": False,
                            }
                        )
                        .execute()
                    )
                    task_id = inserted_task.data[0]["id"] if inserted_task.data else None

                    supabase.table("commitments").insert(
                        {
                            "user_id": user.id,
                            "department_name": "Academics",
                            "title": f"[{t_unit} · {t_type}] {t_title.strip()} — Target: {safe_target:g}/{t_max:g} ({target_pct}%)",
                            "due_date": t_due.isoformat(),
                            "source_ref": f"acad_task_{task_id}" if task_id else None,
                            "is_done": False,
                        }
                    ).execute()
                    st.rerun()

        st.write("")
        if not tasks:
            st.info("No CATs, assignments, or exams scheduled yet.")
        else:
            today = date.today()
            for task in tasks:
                due_dt = date.fromisoformat(task["due_date"])
                days_left = (due_dt - today).days

                max_sc = float(task.get("max_score") or 100.0)
                tgt_sc = float(task.get("target_score") or 80.0)
                tgt_pct = round((tgt_sc / max_sc) * 100, 1) if max_sc > 0 else 0.0
                act_sc = task.get("actual_score")

                if task["is_done"]:
                    sub_date = (
                        _parse_utc(task["submitted_at"]).date()
                        if task.get("submitted_at")
                        else today
                    )
                    days_early = (due_dt - sub_date).days
                    timing_tag = (
                        f"+{days_early}d EARLY BONUS"
                        if days_early > 0
                        else ("ON TIME" if days_early == 0 else f"{abs(days_early)}d LATE PENALTY")
                    )

                    if act_sc is not None:
                        act_val = float(act_sc)
                        act_pct = round((act_val / max_sc) * 100, 1) if max_sc > 0 else 0.0
                        diff_sc = act_val - tgt_sc
                        grade_tag = f"{diff_sc:+g} vs Target"
                        badge = f"{act_val:g}/{max_sc:g} ({act_pct}%) · {grade_tag} · {timing_tag}"
                        badge_color = "#22C55E" if (diff_sc >= 0 and days_early >= 0) else "#E32636"
                    else:
                        badge = f"SUBMITTED ({timing_tag}) · ENTER GRADE"
                        badge_color = "#22C55E" if days_early >= 0 else "#E32636"
                elif days_left < 0:
                    badge = f"OVERDUE ({abs(days_left)}d PENALTY)"
                    badge_color = "#E32636"
                elif days_left == 0:
                    badge = "DUE TODAY"
                    badge_color = "#E32636"
                else:
                    badge = f"{days_left}d LEFT (EARLY BONUS WINDOW)"
                    badge_color = "#FFFFFF" if days_left <= 3 else "#A1A1AA"

                col_chk, col_score, col_due, col_del = st.columns([0.50, 0.22, 0.22, 0.06])
                with col_chk:
                    done = st.checkbox(
                        f"**[{task['unit_code']} · {task['task_type'].upper()}]** {task['title']} — `Target: {tgt_sc:g}/{max_sc:g} ({tgt_pct}%)`",
                        value=task["is_done"],
                        key=f"acad_task_{task['id']}",
                    )
                    if done != task["is_done"]:
                        sub_ts = datetime.now(timezone.utc).isoformat() if done else None
                        supabase.table("academic_tasks").update(
                            {"is_done": done, "submitted_at": sub_ts}
                        ).eq("id", task["id"]).execute()

                        # Sync the exact linked commitment in Command Center
                        supabase.table("commitments").update({"is_done": done}).eq(
                            "source_ref", f"acad_task_{task['id']}"
                        ).execute()
                        st.rerun()

                with col_score:
                    if task["is_done"]:
                        sc_in, sc_btn = st.columns([0.65, 0.35])
                        with sc_in:
                            entered = st.number_input(
                                "Actual Score",
                                min_value=0.0,
                                max_value=max_sc,
                                value=float(act_sc) if act_sc is not None else tgt_sc,
                                step=0.5,
                                key=f"sc_in_{task['id']}",
                                label_visibility="collapsed",
                            )
                        with sc_btn:
                            if st.button("OK", key=f"sc_save_{task['id']}", help="Save actual score"):
                                supabase.table("academic_tasks").update({"actual_score": float(entered)}).eq("id", task["id"]).execute()
                                st.rerun()

                with col_due:
                    st.markdown(
                        f"<div style='text-align:right; font-size:11px; font-weight:800; color:{badge_color}; padding-top:6px;'>{badge}</div>",
                        unsafe_allow_html=True,
                    )
                with col_del:
                    if st.button("✕", key=f"del_acad_{task['id']}"):
                        supabase.table("academic_tasks").delete().eq("id", task["id"]).execute()
                        supabase.table("commitments").delete().eq(
                            "source_ref", f"acad_task_{task['id']}"
                        ).execute()
                        st.rerun()

    # =========================================================
    # TAB 3: UNIT ROSTER
    # =========================================================
    with tab_units:
        st.markdown(
            """
            <div class="ego-card">
                <div class="ego-rank-label">COMMIT YOUR WEEKLY STUDY HOURS</div>
                <div style="font-size: 13px; color: #D4D4D8;">
                    Set how many hours per week you commit to studying each unit outside lectures. Falling short incurs a negative penalty; exceeding your commitment earns a proportional surplus bonus.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.form("add_unit_form", clear_on_submit=True):
            u1, u2, u3, u4, u5 = st.columns([1.2, 2.2, 1.5, 1.1, 1.0])
            with u1:
                u_code = st.text_input("Unit Code", placeholder="e.g., CSC 301")
            with u2:
                u_name = st.text_input("Course / Unit Name", placeholder="e.g., Data Structures & Algorithms")
            with u3:
                u_hrs = st.number_input(
                    "Committed Study Hrs / Week",
                    min_value=0.5,
                    max_value=40.0,
                    value=4.0,
                    step=0.5,
                )
            with u4:
                u_grade = st.selectbox("Target Final Grade", ["A", "A-", "B+", "B"])
            with u5:
                st.write("")
                st.write("")
                if st.form_submit_button("COMMIT UNIT", width="stretch") and u_code.strip() and u_name.strip():
                    supabase.table("academic_units").insert(
                        {
                            "user_id": user.id,
                            "unit_code": u_code.strip().upper(),
                            "unit_name": u_name.strip(),
                            "weekly_hours_target": float(u_hrs),
                            "target_grade": u_grade,
                        }
                    ).execute()
                    st.rerun()

        st.write("")
        if not units:
            st.info("No units committed yet. Add your semester courses above.")
        else:
            week_ago = datetime.now(timezone.utc) - timedelta(days=7)
            u_cols = st.columns(3)
            for idx, u in enumerate(units):
                all_unit_mins = sum(r["duration_minutes"] for r in logs if r["unit_code"] == u["unit_code"])
                wk_unit_mins = sum(
                    r["duration_minutes"]
                    for r in logs
                    if r["unit_code"] == u["unit_code"]
                    and r.get("completed_at")
                    and _parse_utc(r["completed_at"]) >= week_ago
                )
                all_unit_hrs = round(all_unit_mins / 60.0, 2)
                wk_unit_hrs = round(wk_unit_mins / 60.0, 2)
                committed = float(u.get("weekly_hours_target", 4.0))
                unit_diff = round(wk_unit_hrs - committed, 2)

                status_text = (
                    f"+{unit_diff}h SURPLUS BONUS"
                    if unit_diff >= 0
                    else f"{unit_diff}h DEFICIT (NEGATIVE)"
                )
                status_color = "#22C55E" if unit_diff >= 0 else "#E32636"

                with u_cols[idx % 3]:
                    st.markdown(
                        f"""
                        <div class="ego-card ego-card-accent">
                            <div class="ego-rank-label">{u['unit_code']} · TARGET GRADE {u['target_grade']}</div>
                            <div style="font-size: 18px; font-weight: 900; margin-bottom: 8px;">{u['unit_name']}</div>
                            <div style="font-size: 13px; color: #D4D4D8;">
                                This Week: <strong>{wk_unit_hrs} / {committed} hrs</strong>
                            </div>
                            <div style="font-size: 12px; font-weight: 800; color: {status_color}; margin-top: 4px;">
                                {status_text}
                            </div>
                            <div style="font-size: 12px; color: #A1A1AA; margin-top: 6px;">
                                Cumulative Logged: <strong style="color:#FFFFFF;">{all_unit_hrs} hrs</strong>
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

    # =========================================================
    # TAB 4: STUDY AUDIT LOG
    # =========================================================
    with tab_history:
        if not logs:
            st.info("No study hours logged yet.")
        else:
            df = pd.DataFrame(
                [
                    {
                        "Date": row["completed_at"][:10] if row.get("completed_at") else "—",
                        "Unit": row["unit_code"],
                        "Hours": round(row["duration_minutes"] / 60.0, 2),
                        "Minutes": row["duration_minutes"],
                        "Topic": row.get("topic") or "—",
                    }
                    for row in logs
                ]
            )
            st.dataframe(df, width="stretch", hide_index=True)