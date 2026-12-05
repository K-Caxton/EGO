from datetime import date as dt_date, datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
from postgrest.exceptions import APIError
import streamlit as st

from components.branding import render_branding, render_page_heading
from core.auditor import run_routine_auditor
from core.authentication import clear_auth_session, render_auth_gate
from core.database import get_supabase_client
from core.ranking import (
    EgoMetrics,
    calculate_ego_score,
    get_next_rank_info,
    get_rank_from_score,
)
from modules.academics.dashboard import compute_academic_performance, render_academics_module
from modules.fitness.dashboard import compute_fitness_performance, render_fitness_module
from modules.skills.dashboard import compute_skills_performance, render_skills_module

# Application configuration
st.set_page_config(
    page_title="EGO. | Your Standards. Your Commitment.",
    page_icon="🔴",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Load global styling
css_path = Path(__file__).parent / "assets" / "styles.css"
if css_path.exists():
    st.markdown(f"<style>{css_path.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)

# --- AUTHENTICATION GATE ---
user = render_auth_gate()
supabase = get_supabase_client()

# --- FETCH USER PROFILE, DEPARTMENTS & COMMITMENTS ---
profile = supabase.table("profiles").select("*").eq("id", user.id).single().execute().data
depts_res = supabase.table("departments").select("*").eq("user_id", user.id).order("created_at").execute()
departments = [row["name"] for row in depts_res.data] or ["Personal"]

commitments = (
    supabase.table("commitments")
    .select("*")
    .eq("user_id", user.id)
    .order("created_at", desc=True)
    .execute()
    .data
    or []
)

# --- RUN UNIVERSAL ROUTINE & CADENCE AUDITOR ON LOAD ---
if run_routine_auditor(supabase, user.id, profile, commitments):
    profile = supabase.table("profiles").select("*").eq("id", user.id).single().execute().data
    commitments = (
        supabase.table("commitments")
        .select("*")
        .eq("user_id", user.id)
        .order("created_at", desc=True)
        .execute()
        .data
        or []
    )

# --- COMPUTE & SYNC LIVE EGO SCORE + UNCAPPED SSS RANK (HARD FLOOR = 0.0) ---
total_tasks = len(commitments)
completed_tasks = sum(1 for c in commitments if c["is_done"])

weighted_completed = sum(
    1.0 if c["is_done"] else float(c.get("completion_ratio") or 0.0)
    for c in commitments
)
fulfilment = (weighted_completed / total_tasks * 100) if total_tasks > 0 else 0.0

streak = profile.get("streak_days", 0)
real_consistency = min(100.0, (streak / 30.0) * 100.0)
real_goal_progress = min(100.0, (weighted_completed / 25.0) * 100.0)

active_depts = len(
    {
        c["department_name"]
        for c in commitments
        if c["is_done"] or float(c.get("completion_ratio") or 0.0) > 0
    }
)
total_depts = max(1, len(departments))
real_improvement = min(100.0, (active_depts / total_depts) * 100.0)

current_metrics = EgoMetrics(
    fulfilment_rate=fulfilment,
    consistency_rate=real_consistency,
    goal_progress=real_goal_progress,
    improvement_delta=real_improvement,
    streak_days=streak,
    hard_standards_done=completed_tasks,
)

fit_perf = compute_fitness_performance(commitments)

acad_units = supabase.table("academic_units").select("*").eq("user_id", user.id).execute().data or []
acad_tasks = supabase.table("academic_tasks").select("*").eq("user_id", user.id).execute().data or []
acad_logs = supabase.table("study_logs").select("*").eq("user_id", user.id).execute().data or []
acad_perf = compute_academic_performance(acad_units, acad_tasks, acad_logs)

user_skills = supabase.table("user_skills").select("*").eq("user_id", user.id).execute().data or []
skill_logs = supabase.table("skill_practice_logs").select("*").eq("user_id", user.id).execute().data or []
skill_artifacts = supabase.table("skill_artifacts").select("*").eq("user_id", user.id).execute().data or []
skills_perf = compute_skills_performance(user_skills, skill_logs, skill_artifacts)

retraction_penalty = float(profile.get("penalty_points") or 0.0)

raw_total = (
    calculate_ego_score(current_metrics)
    + fit_perf["net_modifier"]
    + acad_perf["net_modifier"]
    + skills_perf["net_modifier"]
    - retraction_penalty
)
monthly_score = round(max(0.0, raw_total), 2)
monthly_rank, rank_desc = get_rank_from_score(monthly_score)
next_rank, pts_needed = get_next_rank_info(monthly_score)

rank_order = ["E", "D", "C", "B", "A", "S", "SS", "SSS"]
current_all_time = profile.get("all_time_rank", "E")
best_all_time = (
    monthly_rank
    if rank_order.index(monthly_rank) > rank_order.index(current_all_time)
    else current_all_time
)

if (
    float(profile.get("monthly_score", 0.0)) != monthly_score
    or profile.get("monthly_rank") != monthly_rank
    or profile.get("all_time_rank") != best_all_time
):
    supabase.table("profiles").update(
        {
            "monthly_score": monthly_score,
            "monthly_rank": monthly_rank,
            "all_time_rank": best_all_time,
        }
    ).eq("id", user.id).execute()

# --- SIDEBAR NAVIGATION ---
with st.sidebar:
    st.markdown(
        f"""
        <div style="font-size: 32px; font-weight: 950; color: #E32636; letter-spacing: -2px;">EGO.</div>
        <div style="font-size: 11px; color: #A1A1AA; font-weight: 700; letter-spacing: 1.5px; margin-bottom: 6px;">
            YOUR STANDARDS. YOUR COMMITMENT.
        </div>
        <div style="font-size: 12px; color: #FFFFFF; font-weight: 700; margin-bottom: 16px;">
            @{profile['username']} · {profile['country']}
        </div>
        """,
        unsafe_allow_html=True,
    )

    page = st.radio(
        "NAVIGATION",
        [
            "Command Center",
            "Fitness",
            "Academics",
            "Skills & Development",
            "Departments",
            "Leaderboards",
            "EGO Wrapped (Monthly)",
        ],
        label_visibility="collapsed",
    )

    st.markdown("<hr class='ego-divider'>", unsafe_allow_html=True)

    st.markdown(
        f"""
        <div class="ego-card" style="padding: 16px;">
            <div class="ego-rank-label">MONTHLY CLASSIFICATION</div>
            <div style="display: flex; align-items: baseline; justify-content: space-between;">
                <span style="font-size: 36px; font-weight: 950; color: #E32636;">{monthly_rank}</span>
                <span style="font-size: 14px; font-weight: 800; color: #FFFFFF;">{monthly_score} PTS</span>
            </div>
            <div style="font-size: 12px; color: #A1A1AA; margin-top: 6px;">
                All-Time Prestige: <strong style="color: #FFFFFF;">Rank {best_all_time}</strong>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if st.button("SIGN OUT", width="stretch"):
        supabase.auth.sign_out()
        clear_auth_session()
        st.rerun()

# --- PERSISTENT HEADER ---
render_branding()

# =========================================================
# PAGE 1: COMMAND CENTER
# =========================================================
if page == "Command Center":
    render_page_heading(
        "COMMAND CENTER.",
        "Your personal space for standards, commitments and progress.",
    )
    st.write("")

    col1, col2, col3 = st.columns([1.1, 1.1, 1.8])

    with col1:
        rank_subtext = (
            f"{pts_needed} pts to Rank {next_rank}"
            if pts_needed > 0
            else "UNCAPPED APEX LADDER · CLIMBING"
        )
        st.markdown(
            f"""
            <div class="ego-rank-box">
                <div class="ego-rank-label">CURRENT MONTHLY RANK</div>
                <div class="ego-rank-letter">{monthly_rank}</div>
                <div style="margin-top: 10px; font-weight: 800; font-size: 15px;">{monthly_score} PTS</div>
                <div style="font-size: 12px; color: #A1A1AA; margin-top: 4px;">
                    {rank_subtext}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with col2:
        st.markdown(
            f"""
            <div class="ego-rank-box" style="border-top-color: #FFFFFF;">
                <div class="ego-rank-label">ALL-TIME PRESTIGE</div>
                <div class="ego-rank-letter" style="color: #FFFFFF; text-shadow: none;">{best_all_time}</div>
                <div style="margin-top: 10px; font-weight: 800; font-size: 15px;">Lifetime Standing</div>
                <div style="font-size: 12px; color: #A1A1AA; margin-top: 4px;">
                    Public Profile · {profile['country']}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with col3:
        st.markdown(
            f"""
            <div class="ego-card ego-card-accent" style="height: 100%;">
                <div class="ego-rank-label">THE EGO STANDARD</div>
                <div class="ego-number">{completed_tasks} / {total_tasks}</div>
                <div style="font-size: 14px; color: #E4E4E7; margin-top: 6px; font-weight: 600;">
                    {rank_desc}
                </div>
                <div style="font-size: 12px; color: #A1A1AA; margin-top: 14px;">
                    You don't have to outperform anyone. You have to honour the standards you set for yourself.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.write("")
    st.subheader("ACTIVE COMMITMENTS")
    st.caption(
        "Immutable audit ledger across all departments. Skipped scheduled routines auto-log as DISHONOURED (-1.0 PT & streak reset). Honoured, dishonoured, and overdue records are permanently locked."
    )

    with st.form("new_commitment_form", clear_on_submit=True):
        c_col1, c_col2, c_col3, c_col4 = st.columns([1.1, 2.3, 1.0, 0.8])
        with c_col1:
            dept_choice = st.selectbox("Department", departments)
        with c_col2:
            new_title = st.text_input(
                "Commitment / Standard",
                placeholder="Define a non-negotiable one-off commitment...",
            )
        with c_col3:
            due_choice = st.date_input("Due Date", value=dt_date.today())
        with c_col4:
            st.write("")
            st.write("")
            if st.form_submit_button("LOCK IN", width="stretch") and new_title.strip():
                supabase.table("commitments").insert(
                    {
                        "user_id": user.id,
                        "department_name": dept_choice,
                        "title": new_title.strip(),
                        "due_date": due_choice.isoformat(),
                        "is_done": False,
                        "completion_ratio": 0.0,
                    }
                ).execute()
                st.rerun()

    if not commitments:
        st.info("No standards locked in yet. Add a one-off commitment above, schedule recurring routines in Departments, or log inside Fitness, Academics, and Skills.")
    else:
        today_dt = dt_date.today()
        now_utc = datetime.now(timezone.utc)
        for item in commitments:
            dept_name = item["department_name"]
            due_str = item.get("due_date")
            due_parsed = dt_date.fromisoformat(due_str) if due_str else None
            is_overdue = (not item["is_done"]) and (due_parsed is not None) and (today_dt > due_parsed)
            failure_reason = (item.get("failure_reason") or "").strip()
            ratio = float(item.get("completion_ratio") or 0.0)
            is_dishonoured = (not item["is_done"]) and (is_overdue or bool(failure_reason))
            is_routine_item = bool(item.get("routine_id"))

            created_raw = item.get("created_at")
            within_grace = False
            if created_raw and not item["is_done"] and not is_dishonoured and ratio == 0.0 and not is_routine_item:
                created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                if created_dt.tzinfo is None:
                    created_dt = created_dt.replace(tzinfo=timezone.utc)
                within_grace = (now_utc - created_dt) <= timedelta(minutes=15)

            c1, c2, c3 = st.columns([0.70, 0.18, 0.12])
            with c1:
                st.checkbox(
                    f"**[{dept_name.upper()} 🔒]** — {item['title']}",
                    value=item["is_done"],
                    key=f"chk_{item['id']}",
                    disabled=True,
                    help=f"Auto-verified upon completion in {dept_name} or Departments.",
                )

                if is_dishonoured:
                    reasons = []
                    if is_overdue:
                        days_late = (today_dt - due_parsed).days
                        reasons.append(f"Exceeded due date ({due_parsed.strftime('%b %d, %Y')}) by {days_late} day(s)")
                    if failure_reason:
                        reasons.append(failure_reason)
                    elif is_overdue:
                        reasons.append(f"Not completed in {dept_name} before deadline.")
                    if 0.0 < ratio < 1.0:
                        reasons.append(f"Partial effort ({round(ratio * 100)}%) credited")

                    st.markdown(
                        f"""
                        <div style="margin: -6px 0 8px 28px; padding: 6px 10px; background: rgba(227, 38, 54, 0.10); border-left: 2px solid #E32636; border-radius: 4px; font-size: 12px; color: #FCA5A5;">
                            <strong>DISHONOURED:</strong> {' · '.join(reasons)}
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

            with c2:
                if item["is_done"]:
                    status_text = "HONOURED"
                    color = "#22C55E"
                elif is_dishonoured:
                    status_text = "DISHONOURED"
                    color = "#E32636"
                else:
                    status_text = f"DUE {due_parsed.strftime('%b %d')}" if due_parsed else "PENDING"
                    color = "#A1A1AA"

                st.markdown(
                    f"<div style='text-align:right; font-size:12px; font-weight:800; color:{color}; padding-top:6px;'>{status_text}</div>",
                    unsafe_allow_html=True,
                )

            with c3:
                if item["is_done"] or is_dishonoured or is_overdue or is_routine_item:
                    st.markdown(
                        "<div style='text-align:center; font-size:12px; color:#52525B; padding-top:6px;' title='Immutable audit record — cannot be removed'>🔒</div>",
                        unsafe_allow_html=True,
                    )
                elif within_grace:
                    if st.button("✕", key=f"del_{item['id']}", help="Remove within 15-min grace window"):
                        supabase.table("commitments").delete().eq("id", item["id"]).execute()
                        st.rerun()
                else:
                    if st.button("ABANDON", key=f"abn_{item['id']}", help="Abandon prior to due date (-1.0 PT penalty)"):
                        supabase.table("commitments").update(
                            {
                                "failure_reason": "Abandoned prior to due date (-1.0 PT penalty).",
                            }
                        ).eq("id", item["id"]).execute()
                        new_pen = retraction_penalty + 1.0
                        supabase.table("profiles").update({"penalty_points": new_pen}).eq("id", user.id).execute()
                        st.rerun()

elif page == "Fitness":
    render_fitness_module(supabase, user, profile)

elif page == "Academics":
    render_academics_module(supabase, user, profile)

elif page == "Skills & Development":
    render_skills_module(supabase, user, profile)

# =========================================================
# PAGE 2: DEPARTMENTS & RECURRING ROUTINES
# =========================================================
elif page == "Departments":
    render_page_heading(
        "YOUR LIFE. YOUR DIRECTION.",
        "Create custom departments and enforce recurring routines across any schedule.",
    )
    st.write("")

    with st.expander("+ CREATE CUSTOM DEPARTMENT", expanded=False):
        with st.form("add_dept_form", clear_on_submit=True):
            d_col1, d_col2 = st.columns([3, 1])
            with d_col1:
                new_dept = st.text_input(
                    "Department Name",
                    placeholder="e.g., Trading, Research, Music, Reading, Finance...",
                )
            with d_col2:
                st.write("")
                st.write("")
                if st.form_submit_button("CREATE", width="stretch") and new_dept.strip():
                    clean_name = new_dept.strip()
                    if clean_name not in departments:
                        supabase.table("departments").insert(
                            {"user_id": user.id, "name": clean_name}
                        ).execute()
                        st.rerun()

    cols = st.columns(3)
    for i, dept in enumerate(departments):
        dept_tasks = [c for c in commitments if c["department_name"] == dept]
        dept_done = sum(1 for c in dept_tasks if c["is_done"])
        with cols[i % 3]:
            st.markdown(
                f"""
                <div class="ego-card ego-card-accent">
                    <div class="ego-rank-label">DEPARTMENT 0{i+1}</div>
                    <div style="font-size: 20px; font-weight: 900; margin-bottom: 8px;">{dept.upper()}</div>
                    <div style="font-size: 13px; color: #A1A1AA;">
                        Commitments Honoured: <strong style="color:#FFFFFF;">{dept_done} / {len(dept_tasks)}</strong>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

    st.write("")
    st.subheader("RECURRING ROUTINES & CADENCE ENFORCEMENT")
    st.caption(
        "Any scheduled routine missed on its designated day automatically generates a DISHONOURED record (-1.0 PT & streak reset) on the next load."
    )

    with st.form("new_routine_form", clear_on_submit=True):
        r1, r2, r3, r4, r5 = st.columns([1.2, 2.0, 1.2, 0.8, 0.9])
        with r1:
            rt_dept = st.selectbox("Department", departments, key="rt_dept")
        with r2:
            rt_title = st.text_input("Routine Standard", placeholder="e.g., Journal 1 Page / Review Trades")
        with r3:
            rt_cadence = st.selectbox(
                "Period / Cadence",
                ["daily", "weekdays", "weekly", "every_n_days"],
                format_func=lambda x: {
                    "daily": "Daily",
                    "weekdays": "Weekdays (Mon–Fri)",
                    "weekly": "Weekly (Every 7 Days)",
                    "every_n_days": "Every N Days",
                }[x],
            )
        with r4:
            rt_interval = st.number_input("N Days", min_value=1, max_value=30, value=2)
        with r5:
            st.write("")
            st.write("")
            if st.form_submit_button("ENFORCE", width="stretch") and rt_title.strip():
                try:
                    supabase.table("recurring_routines").insert(
                        {
                            "user_id": user.id,
                            "department_name": rt_dept,
                            "title": rt_title.strip(),
                            "cadence_type": rt_cadence,
                            "interval_days": int(rt_interval),
                            "start_date": dt_date.today().isoformat(),
                            "is_active": True,
                        }
                    ).execute()
                    st.rerun()
                except APIError:
                    st.error("Database migration pending: run the `recurring_routines` SQL script in Supabase first.")

    try:
        active_routines = (
            supabase.table("recurring_routines")
            .select("*")
            .eq("user_id", user.id)
            .eq("is_active", True)
            .order("created_at", desc=True)
            .execute()
            .data
            or []
        )
    except APIError:
        st.warning("Database migration pending: run the `recurring_routines` SQL script in Supabase to enable recurring routines.")
        active_routines = []

    if not active_routines:
        st.info("No recurring routines active yet. Lock in a daily, weekday, weekly, or custom-interval routine above.")
    else:
        today_iso = dt_date.today().isoformat()
        for rt in active_routines:
            rt_id = str(rt["id"])
            cadence_label = (
                f"Every {rt['interval_days']} days"
                if rt["cadence_type"] == "every_n_days"
                else rt["cadence_type"].replace("_", " ").title()
            )
            todays_comm = next(
                (c for c in commitments if str(c.get("routine_id")) == rt_id and c.get("due_date") == today_iso),
                None,
            )

            rc1, rc2, rc3 = st.columns([0.62, 0.22, 0.16])
            with rc1:
                st.markdown(
                    f"**[{rt['department_name'].upper()}] {rt['title']}** · `{cadence_label}` · Started `{rt['start_date']}`"
                )
            with rc2:
                if todays_comm:
                    if todays_comm["is_done"]:
                        st.markdown(
                            "<div style='color:#22C55E; font-weight:800; font-size:12px; padding-top:6px;'>✓ TODAY HONOURED</div>",
                            unsafe_allow_html=True,
                        )
                    else:
                        if st.button("HONOUR TODAY", key=f"hon_rt_{rt_id}", width="stretch"):
                            supabase.table("commitments").update(
                                {"is_done": True, "completion_ratio": 1.0}
                            ).eq("id", todays_comm["id"]).execute()
                            new_streak = int(profile.get("streak_days", 0)) + 1
                            supabase.table("profiles").update({"streak_days": new_streak}).eq("id", user.id).execute()
                            st.rerun()
                else:
                    st.markdown(
                        "<div style='color:#A1A1AA; font-size:12px; padding-top:6px;'>REST / OFF-CYCLE TODAY</div>",
                        unsafe_allow_html=True,
                    )
            with rc3:
                if st.button("RETIRE", key=f"ret_rt_{rt_id}", help="Stop future occurrences (past history stays locked)", width="stretch"):
                    try:
                        supabase.table("recurring_routines").update({"is_active": False}).eq("id", rt_id).execute()
                        st.rerun()
                    except APIError:
                        st.error("Could not update routine — verify `recurring_routines` table exists in Supabase.")

# =========================================================
# PAGE 3: LIVE LEADERBOARDS (Friends / National / Global)
# =========================================================
elif page == "Leaderboards":
    render_page_heading(
        "GLOBAL & NATIONAL STANDINGS.",
        "Live public rankings. E–SS have fixed thresholds; SSS (97.0+) is uncapped.",
    )
    st.write("")

    tab_friends, tab_national, tab_global = st.tabs(
        ["FRIENDS", f"{profile['country'].upper()} (NATIONAL)", "WORLDWIDE"]
    )

    def format_board(rows):
        if not rows:
            return pd.DataFrame(columns=["Pos", "User", "Country", "Monthly Rank", "All-Time", "Rating"])
        formatted = []
        for idx, r in enumerate(rows, start=1):
            label = f"@{r['username']} (YOU)" if r["id"] == user.id else f"@{r['username']}"
            formatted.append(
                {
                    "Pos": f"#{idx}",
                    "User": label,
                    "Country": r["country"],
                    "Monthly Rank": r["monthly_rank"],
                    "All-Time": r["all_time_rank"],
                    "Rating": f"{r['monthly_score']} PTS",
                }
            )
        return pd.DataFrame(formatted)

    with tab_friends:
        with st.form("add_friend_form", clear_on_submit=True):
            f_col1, f_col2 = st.columns([3, 1])
            with f_col1:
                friend_handle = st.text_input(
                    "Add Friend by Username",
                    placeholder="Enter friend's exact username (without @)...",
                )
            with f_col2:
                st.write("")
                st.write("")
                if st.form_submit_button("ADD FRIEND", width="stretch") and friend_handle.strip():
                    target = (
                        supabase.table("profiles")
                        .select("id")
                        .eq("username", friend_handle.strip().lower())
                        .execute()
                    )
                    if not target.data:
                        st.warning("User not found.")
                    elif target.data[0]["id"] == user.id:
                        st.warning("You're already on your own board.")
                    else:
                        supabase.table("friendships").upsert(
                            {"user_id": user.id, "friend_id": target.data[0]["id"]}
                        ).execute()
                        st.success(f"Added @{friend_handle.strip().lower()}.")
                        st.rerun()

        friend_links = supabase.table("friendships").select("friend_id").eq("user_id", user.id).execute()
        friend_ids = [f["friend_id"] for f in friend_links.data] + [user.id]
        friends_rows = (
            supabase.table("profiles")
            .select("*")
            .in_("id", friend_ids)
            .order("monthly_score", desc=True)
            .execute()
            .data
        )
        st.dataframe(format_board(friends_rows), width="stretch", hide_index=True)

    with tab_national:
        nat_rows = (
            supabase.table("profiles")
            .select("*")
            .eq("country", profile["country"])
            .order("monthly_score", desc=True)
            .limit(100)
            .execute()
            .data
        )
        st.dataframe(format_board(nat_rows), width="stretch", hide_index=True)

    with tab_global:
        glob_rows = (
            supabase.table("profiles")
            .select("*")
            .order("monthly_score", desc=True)
            .limit(100)
            .execute()
            .data
        )
        st.dataframe(format_board(glob_rows), width="stretch", hide_index=True)

# =========================================================
# PAGE 4: EGO WRAPPED (Monthly Review)
# =========================================================
elif page == "EGO Wrapped (Monthly)":
    render_page_heading(
        "EGO WRAPPED · DECEMBER 2026.",
        "Track your actions, review your growth and understand your consistency.",
    )
    st.write("")

    dept_counts = {}
    for c in commitments:
        if c["is_done"]:
            dept_counts[c["department_name"]] = dept_counts.get(c["department_name"], 0) + 1
    top_dept = max(dept_counts, key=dept_counts.get) if dept_counts else "None yet"

    st.markdown(
        f"""
        <div class="wrapped-hero">
            <div class="ego-badge-pill">MONTHLY REVIEW · @{profile['username'].upper()}</div>
            <div style="font-size: 38px; font-weight: 950; margin-top: 14px; letter-spacing: -1px;">
                YOU ACHIEVED <span style="color: #E32636;">RANK {monthly_rank}</span> THIS MONTH.
            </div>
            <div style="font-size: 15px; color: #D4D4D8; margin-top: 8px; max-width: 650px;">
                Across {len(departments)} active departments, you recorded an EGO Rating of
                <strong>{monthly_score} PTS</strong> with {completed_tasks} standards honoured.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    w1, w2, w3 = st.columns(3)
    with w1:
        st.metric("DOMINANT DEPARTMENT", top_dept, f"{dept_counts.get(top_dept, 0)} Honoured")
    with w2:
        st.metric("COMPLETION RATE", f"{round(fulfilment, 1)}%", f"{completed_tasks}/{total_tasks} Tasks")
    with w3:
        st.metric("ALL-TIME PRESTIGE", f"Rank {best_all_time}", profile["country"])