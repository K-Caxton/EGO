import hashlib
import io
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import pandas as pd
import requests
import streamlit as st
from PIL import Image
from pypdf import PdfReader
from components.branding import render_page_heading

try:
    import pytesseract
    HAS_OCR = True
except ImportError:
    HAS_OCR = False


def _parse_utc(ts_str: str) -> datetime:
    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_mastery_tier(total_hours: float) -> tuple[str, float]:
    tiers = [
        ("INITIATE", 10.0),
        ("APPRENTICE", 25.0),
        ("PRACTITIONER", 50.0),
        ("SPECIALIST", 100.0),
        ("CRAFTSMAN", 250.0),
        ("MASTER", 500.0),
        ("GRANDMASTER", 1000.0),
    ]
    for label, threshold in tiers:
        if total_hours < threshold:
            return label, threshold
    return "APEX VIRTUOSO", total_hours


def _extract_file_text(file_bytes: bytes, filename: str) -> str:
    """Extracts text from PDF or image (via OCR if Tesseract is available)."""
    lower = filename.lower()
    if lower.endswith(".pdf"):
        try:
            reader = PdfReader(io.BytesIO(file_bytes))
            return " ".join((page.extract_text() or "") for page in reader.pages).lower()
        except Exception:
            return ""
    if HAS_OCR:
        try:
            img = Image.open(io.BytesIO(file_bytes))
            return pytesseract.image_to_string(img).lower()
        except Exception:
            return ""
    return ""


def verify_and_upload_proof(
    supabase,
    user_id: str,
    username: str,
    skill_name: str,
    title: str,
    proof_str: str,
    artifact_type: str,
    uploaded_file=None,
    existing_hashes: set[str] | None = None,
) -> tuple[bool, str, str, str | None, str | None]:
    """
    Validates proof-of-work before granting EGO points:
    1. File Upload (.png/.jpg/.pdf):
       - SHA-256 hash check (blocks duplicate files even if renamed).
       - Image resolution / PDF integrity check.
       - OCR / PDF keyword check matching deliverable title, skill, or username.
       - Uploads binary to Supabase Storage bucket 'proof-artifacts'.
       - Awards +0.5 PTS provisional credit.
    2. GitHub Repo / Live URL:
       - Live GitHub REST API check (non-empty repo + push timestamp) or HTTP 200-399 check.
       - Awards full +1.5 PTS verified credit.
    Returns (is_valid, status_tier, meta_summary, sha256_hash, public_url).
    """
    raw = (proof_str or "").strip()
    existing_hashes = existing_hashes or set()

    # =====================================================
    # PATH A: UPLOADED SCREENSHOT / CERTIFICATE PDF (+0.5 PTS)
    # =====================================================
    if uploaded_file is not None:
        file_bytes = uploaded_file.getvalue()
        if len(file_bytes) < 8 * 1024:
            return False, "REJECTED", "File is too small (<8 KB) to be valid proof.", None, None

        file_hash = hashlib.sha256(file_bytes).hexdigest()
        if file_hash in existing_hashes:
            return False, "REJECTED", "Duplicate file detected (SHA-256 match). Upload unique proof.", None, None

        fname = uploaded_file.name
        is_pdf = fname.lower().endswith(".pdf")

        # Validate image dimensions or PDF structure
        if not is_pdf:
            try:
                img = Image.open(io.BytesIO(file_bytes))
                w, h = img.size
                if w < 300 or h < 200:
                    return False, "REJECTED", f"Image resolution too low ({w}x{h}px). Upload a clear full screenshot.", None, None
            except Exception:
                return False, "REJECTED", "Corrupted or invalid image file.", None, None

        # Keyword verification against extracted text
        extracted = _extract_file_text(file_bytes, fname)
        keywords = {
            w.lower()
            for w in re.findall(r"[a-zA-Z0-9]{3,}", f"{title} {skill_name} {username}")
        }
        if extracted and keywords:
            matched = [kw for kw in keywords if kw in extracted]
            if not matched:
                return (
                    False,
                    "REJECTED",
                    "OCR / PDF check found no keywords matching your deliverable title, skill, or username.",
                    None,
                    None,
                )

        # Upload to Supabase Storage
        storage_path = f"{user_id}/{file_hash[:16]}_{re.sub(r'[^a-zA-Z0-9._-]', '_', fname)}"
        try:
            supabase.storage.from_("proof-artifacts").upload(
                path=storage_path,
                file=file_bytes,
                file_options={"content-type": uploaded_file.type or "application/octet-stream"},
            )
            public_url = supabase.storage.from_("proof-artifacts").get_public_url(storage_path)
        except Exception as exc:
            return False, "REJECTED", f"Storage upload failed: {exc}", None, None

        ocr_tag = "OCR/Text Matched" if extracted else "Stored & Hash-Locked"
        return (
            True,
            "FILE_PROVISIONAL",
            f"Proof Uploaded ({ocr_tag}) · SHA256:{file_hash[:10]}",
            file_hash,
            public_url,
        )

    # =====================================================
    # PATH B: LIVE URL / GITHUB REPO (+1.5 PTS)
    # =====================================================
    if not raw:
        return (
            False,
            "REJECTED",
            "Proof is required. Provide a GitHub repo / live URL (+1.5 PTS) or upload a screenshot/PDF (+0.5 PTS).",
            None,
            None,
        )

    candidate_url = (
        raw
        if raw.startswith(("http://", "https://"))
        else (f"https://{raw}" if "." in raw and " " not in raw else "")
    )

    if candidate_url:
        parsed = urlparse(candidate_url)
        host = (parsed.hostname or "").lower()
        if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "example.com"}:
            return False, "REJECTED", "Localhost or placeholder domains cannot be used as proof.", None, None

        gh_match = re.match(r"^github\.com/([^/]+)/([^/#?]+)", f"{host}{parsed.path}")
        if gh_match:
            owner, repo = gh_match.group(1), gh_match.group(2).removesuffix(".git")
            api_url = f"https://api.github.com/repos/{owner}/{repo}"
            try:
                resp = requests.get(api_url, timeout=6, headers={"Accept": "application/vnd.github+json"})
                if resp.status_code == 404:
                    return False, "REJECTED", f"GitHub repo '{owner}/{repo}' does not exist or is private.", None, None
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("size", 0) == 0:
                        return False, "REJECTED", f"GitHub repo '{owner}/{repo}' is empty (0 KB).", None, None
                    lang = data.get("language") or "Code"
                    pushed = (data.get("pushed_at") or "")[:10]
                    return (
                        True,
                        "VERIFIED",
                        f"GitHub Verified: {owner}/{repo} ({lang} · Last push {pushed})",
                        None,
                        candidate_url,
                    )
            except requests.RequestException:
                return False, "REJECTED", "Could not reach GitHub API to verify repository.", None, None

        try:
            resp = requests.head(candidate_url, allow_redirects=True, timeout=6)
            if resp.status_code >= 400:
                resp = requests.get(candidate_url, allow_redirects=True, timeout=6)
            if 200 <= resp.status_code < 400:
                return (
                    True,
                    "VERIFIED",
                    f"Live URL Verified (HTTP {resp.status_code}): {host}",
                    None,
                    candidate_url,
                )
            return False, "REJECTED", f"URL returned HTTP {resp.status_code} — deliverable is not live.", None, None
        except requests.RequestException:
            return False, "REJECTED", f"Could not connect to '{host}'. Ensure the link is publicly reachable.", None, None

    if artifact_type == "Certification Earned":
        if len(raw) < 8 or not any(ch.isdigit() for ch in raw):
            return False, "REJECTED", "Enter a valid Credential ID (min 8 chars with numbers) or verification URL.", None, None
        return True, "FILE_PROVISIONAL", f"Credential ID Recorded: {raw}", None, None

    return (
        False,
        "REJECTED",
        "Projects, repos, and articles require a live reachable URL or an uploaded screenshot/PDF.",
        None,
        None,
    )


def compute_skills_performance(
    skills: list[dict], practice_logs: list[dict], artifacts: list[dict]
) -> dict:
    now = datetime.now(timezone.utc)
    week_ago = now - timedelta(days=7)

    weekly_mins = sum(
        row["duration_minutes"]
        for row in practice_logs
        if row.get("completed_at") and _parse_utc(row["completed_at"]) >= week_ago
    )
    weekly_hrs = weekly_mins / 60.0
    committed_hrs = sum(float(s.get("weekly_hours_target", 0.0)) for s in skills)

    if committed_hrs > 0:
        hrs_diff = weekly_hrs - committed_hrs
        if hrs_diff < 0:
            hours_mod = max(-10.0, (hrs_diff / committed_hrs) * 10.0)
        else:
            hours_mod = (hrs_diff / committed_hrs) * 8.0
    else:
        hrs_diff = 0.0
        hours_mod = 0.0

    # +1.5 PTS for live URL/GitHub verified; +0.5 PTS for uploaded file/credential proofs
    artifact_mod = 0.0
    for art in artifacts:
        status = art.get("verification_status") or "VERIFIED"
        artifact_mod += 1.5 if status == "VERIFIED" else 0.5

    weekly_drills = sum(
        1
        for row in practice_logs
        if row.get("drill_completed")
        and row.get("completed_at")
        and _parse_utc(row["completed_at"]) >= week_ago
    )
    drill_mod = weekly_drills * 0.4

    net_modifier = round(hours_mod + artifact_mod + drill_mod, 2)
    return {
        "weekly_hrs": round(weekly_hrs, 2),
        "committed_hrs": round(committed_hrs, 2),
        "hrs_diff": round(hrs_diff, 2),
        "hours_mod": round(hours_mod, 2),
        "artifact_mod": round(artifact_mod, 2),
        "drill_mod": round(drill_mod, 2),
        "net_modifier": net_modifier,
    }


def render_skills_module(supabase, user, profile: dict):
    render_page_heading(
        "SKILLS & DEVELOPMENT.",
        "Deliberate practice, daily non-negotiable drills, and verified proof-of-work.",
    )
    st.write("")

    skills = (
        supabase.table("user_skills")
        .select("*")
        .eq("user_id", user.id)
        .order("created_at")
        .execute()
        .data
        or []
    )

    practice_logs = (
        supabase.table("skill_practice_logs")
        .select("*")
        .eq("user_id", user.id)
        .order("completed_at", desc=True)
        .execute()
        .data
        or []
    )

    artifacts = (
        supabase.table("skill_artifacts")
        .select("*")
        .eq("user_id", user.id)
        .order("shipped_at", desc=True)
        .execute()
        .data
        or []
    )

    now = datetime.now(timezone.utc)
    total_mins = sum(row["duration_minutes"] for row in practice_logs)
    total_hrs = round(total_mins / 60.0, 2)
    perf = compute_skills_performance(skills, practice_logs, artifacts)

    # Top Metrics Row
    m1, m2, m3 = st.columns([1.6, 1, 1])
    with m1:
        diff = perf["hrs_diff"]
        diff_label = f"+{diff}h SURPLUS BONUS" if diff >= 0 else f"{diff}h DEFICIT PENALTY"
        diff_color = "#22C55E" if diff >= 0 else "#E32636"
        st.markdown(
            f"""
            <div class="ego-card ego-card-accent" style="margin-bottom:0;">
                <div class="ego-rank-label">7-DAY DELIBERATE PRACTICE</div>
                <div style="font-size: 24px; font-weight: 950; color: #FFFFFF;">
                    {perf['weekly_hrs']} / {perf['committed_hrs']} HRS
                </div>
                <div style="font-size: 12px; font-weight: 800; color: {diff_color}; margin-top: 4px;">
                    {diff_label} ({perf['hours_mod']:+.2f} PTS)
                </div>
                <div style="font-size: 12px; color: #A1A1AA; margin-top: 4px;">
                    Lifetime Mastery: <strong>{total_hrs} Hours</strong> across {len(practice_logs)} sessions.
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
            f"Artifacts {perf['artifact_mod']:+.1f} · Drills {perf['drill_mod']:+.1f}",
        )
    with m3:
        st.metric(
            "VERIFIED ARTIFACTS",
            len(artifacts),
            f"{len(skills)} Active Skill Tracks",
        )

    st.write("")
    tab_practice, tab_artifacts, tab_roster, tab_audit = st.tabs(
        ["DAILY DRILL & PRACTICE", "SHIPPED ARTIFACTS", "SKILL MASTERY ROSTER", "PRACTICE AUDIT LOG"]
    )

    # =========================================================
    # TAB 1: DAILY NON-NEGOTIABLE DRILL & DELIBERATE PRACTICE
    # =========================================================
    with tab_practice:
        if not skills:
            st.info("Add your first skill and daily drill in **SKILL MASTERY ROSTER** to begin logging deliberate practice.")
        else:
            st.subheader("TODAY'S NON-NEGOTIABLE DRILLS (ANTI-CHEAT LOCKED)")
            st.caption("Each skill's daily drill locks for 20 hours once executed—no double-logging.")

            for sk in skills:
                skill_drills = [
                    r
                    for r in practice_logs
                    if r["skill_id"] == sk["id"] and r.get("drill_completed") and r.get("completed_at")
                ]
                last_drill_dt = _parse_utc(skill_drills[0]["completed_at"]) if skill_drills else None
                drill_locked = False
                rem_str = ""
                if last_drill_dt and (now - last_drill_dt) < timedelta(hours=20):
                    drill_locked = True
                    rem = timedelta(hours=20) - (now - last_drill_dt)
                    hrs_left, r_sec = divmod(int(rem.total_seconds()), 3600)
                    mins_left = r_sec // 60
                    rem_str = f"Unlocks in {hrs_left:02d}h {mins_left:02d}m"

                c_info, c_status, c_btn = st.columns([0.58, 0.22, 0.20])
                with c_info:
                    st.markdown(f"**[{sk['skill_name'].upper()}]** — Daily Drill: `{sk['daily_drill']}`")
                with c_status:
                    badge_txt = f"LOCKED · {rem_str}" if drill_locked else "READY FOR EXECUTION"
                    badge_col = "#71717A" if drill_locked else "#22C55E"
                    st.markdown(
                        f"<div style='font-size:11px; font-weight:800; color:{badge_col}; padding-top:6px;'>{badge_txt}</div>",
                        unsafe_allow_html=True,
                    )
                with c_btn:
                    if st.button("COMPLETE DRILL", key=f"drill_btn_{sk['id']}", width="stretch", disabled=drill_locked):
                        now_iso = datetime.now(timezone.utc).isoformat()
                        supabase.table("skill_practice_logs").insert(
                            {
                                "user_id": user.id,
                                "skill_id": sk["id"],
                                "skill_name": sk["skill_name"],
                                "duration_minutes": 30,
                                "drill_completed": True,
                                "output_summary": f"Daily Drill Completed: {sk['daily_drill']}",
                                "completed_at": now_iso,
                            }
                        ).execute()

                        supabase.table("commitments").insert(
                            {
                                "user_id": user.id,
                                "department_name": "Skills & Development",
                                "title": f"[{sk['skill_name']}] Daily Drill: {sk['daily_drill']}",
                                "is_done": True,
                            }
                        ).execute()

                        new_streak = profile.get("streak_days", 0) + 1
                        supabase.table("profiles").update({"streak_days": new_streak}).eq("id", user.id).execute()

                        st.success(f"Drill locked for {sk['skill_name']}!")
                        st.rerun()

            st.markdown("<hr class='ego-divider'>", unsafe_allow_html=True)
            st.subheader("LOG DELIBERATE PRACTICE SESSION")

            last_any_dt = (
                _parse_utc(practice_logs[0]["completed_at"])
                if practice_logs and practice_logs[0].get("completed_at")
                else None
            )
            log_cooldown = False
            wait_m = 0
            if last_any_dt and (now - last_any_dt) < timedelta(minutes=10):
                log_cooldown = True
                wait_m = max(1, int((timedelta(minutes=10) - (now - last_any_dt)).total_seconds() // 60) + 1)

            if log_cooldown:
                st.warning(f"Integrity Cooldown: Next practice block can be logged in {wait_m} min(s).")

            skill_map = {f"{s['skill_name']} ({s['category']})": s for s in skills}
            with st.form("log_skill_practice_form", clear_on_submit=True):
                p1, p2, p3 = st.columns([1.8, 1.0, 1.0])
                with p1:
                    chosen_label = st.selectbox("Skill Track", list(skill_map.keys()))
                with p2:
                    p_hrs = st.number_input("Hours Practiced", min_value=0.0, max_value=12.0, value=1.0, step=0.5)
                with p3:
                    p_mins = st.number_input("Additional Minutes", min_value=0, max_value=59, value=0, step=5)

                proof_note = st.text_input(
                    "Concrete Output / What You Built or Practiced (Required)",
                    placeholder="e.g., Built auth middleware, solved 4 LeetCode mediums, rehearsed 10-min pitch...",
                )

                if st.form_submit_button("COMMIT PRACTICE & UPDATE MASTERY", width="stretch", disabled=log_cooldown):
                    total_session_mins = int(round(p_hrs * 60)) + int(p_mins)
                    if total_session_mins < 15:
                        st.warning("Minimum deliberate practice session is 15 minutes.")
                    elif len(proof_note.strip()) < 5:
                        st.warning("Passive time doesn't count—describe the concrete output or drill you executed.")
                    else:
                        sk_obj = skill_map[chosen_label]
                        now_iso = datetime.now(timezone.utc).isoformat()
                        hrs_disp = round(total_session_mins / 60.0, 2)

                        supabase.table("skill_practice_logs").insert(
                            {
                                "user_id": user.id,
                                "skill_id": sk_obj["id"],
                                "skill_name": sk_obj["skill_name"],
                                "duration_minutes": total_session_mins,
                                "drill_completed": False,
                                "output_summary": proof_note.strip(),
                                "completed_at": now_iso,
                            }
                        ).execute()

                        supabase.table("commitments").insert(
                            {
                                "user_id": user.id,
                                "department_name": "Skills & Development",
                                "title": f"[{sk_obj['skill_name']}] {hrs_disp}h Deliberate Practice: {proof_note.strip()}",
                                "is_done": True,
                            }
                        ).execute()

                        new_streak = profile.get("streak_days", 0) + 1
                        supabase.table("profiles").update({"streak_days": new_streak}).eq("id", user.id).execute()

                        st.success(f"Logged {hrs_disp} hrs of deliberate practice for {sk_obj['skill_name']}!")
                        st.rerun()

    # =========================================================
    # TAB 2: SHIPPED ARTIFACTS (GITHUB API + STORAGE + OCR)
    # =========================================================
    with tab_artifacts:
        st.markdown(
            """
            <div class="ego-card">
                <div class="ego-rank-label">MULTI-LAYER PROOF-OF-WORK VERIFICATION</div>
                <div style="font-size: 13px; color: #D4D4D8;">
                    <strong>Live GitHub Repo / Live URL = +1.5 PTS</strong> (API/HTTP verified) ·
                    <strong>Uploaded Screenshot / Certificate PDF = +0.5 PTS</strong> (SHA-256 deduplicated, OCR-checked & stored in Supabase Storage).
                    Requires at least <strong>2.0 hrs</strong> logged on the selected skill track.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        if not skills:
            st.info("Create a Skill Track in **SKILL MASTERY ROSTER** and log at least 2.0 hours of practice before submitting artifacts.")
        else:
            skill_names = [s["skill_name"] for s in skills]

            with st.form("ship_artifact_form", clear_on_submit=True):
                a1, a2, a3 = st.columns([1.3, 1.3, 2.4])
                with a1:
                    art_skill = st.selectbox("Skill Track", skill_names)
                with a2:
                    art_type = st.selectbox(
                        "Artifact Type",
                        [
                            "Project Shipped",
                            "Feature / Repo Deployed",
                            "Certification Earned",
                            "Case Study / Article",
                            "Competition / Hackathon",
                        ],
                    )
                with a3:
                    art_title = st.text_input(
                        "Deliverable Title",
                        placeholder="e.g., EGO v1.0 Full-Stack App, AWS Solutions Architect...",
                    )

                u_col1, u_col2 = st.columns([1.5, 1.5])
                with u_col1:
                    art_proof = st.text_input(
                        "Live URL / GitHub Repo / Credential ID (+1.5 PTS)",
                        placeholder="e.g., https://github.com/username/repo",
                    )
                with u_col2:
                    uploaded_proof = st.file_uploader(
                        "Or Upload Screenshot / Certificate PDF (+0.5 PTS)",
                        type=["png", "jpg", "jpeg", "pdf"],
                    )

                if st.form_submit_button("VERIFY & LOG SHIPPED ARTIFACT", width="stretch"):
                    if not art_title.strip():
                        st.warning("Enter a deliverable title.")
                    else:
                        # 1. Minimum 2.0 hours practice gate
                        skill_mins = sum(
                            r["duration_minutes"] for r in practice_logs if r["skill_name"] == art_skill
                        )
                        if skill_mins < 120:
                            hrs_logged = round(skill_mins / 60.0, 2)
                            st.error(
                                f"Practice Gate Locked: You have {hrs_logged}h logged on '{art_skill}'. Log at least 2.0h of deliberate practice before shipping an artifact."
                            )
                        else:
                            # 2. Duplicate URL / Hash check
                            clean_ref = (art_proof or "").strip().lower()
                            existing_refs = {
                                (a.get("proof_reference") or "").strip().lower()
                                for a in artifacts
                                if a.get("proof_reference")
                            }
                            existing_hashes = {
                                a["proof_hash"] for a in artifacts if a.get("proof_hash")
                            }

                            if clean_ref and clean_ref in existing_refs:
                                st.error("Duplicate Proof Rejected: This URL or credential ID has already been claimed.")
                            else:
                                with st.spinner("Running verification & storage checks..."):
                                    ok, status_tier, meta_msg, file_hash, public_url = verify_and_upload_proof(
                                        supabase=supabase,
                                        user_id=user.id,
                                        username=profile["username"],
                                        skill_name=art_skill,
                                        title=art_title.strip(),
                                        proof_str=art_proof,
                                        artifact_type=art_type,
                                        uploaded_file=uploaded_proof,
                                        existing_hashes=existing_hashes,
                                    )

                                if not ok:
                                    st.error(f"Verification Failed: {meta_msg}")
                                else:
                                    now_iso = datetime.now(timezone.utc).isoformat()
                                    pts_earned = "+1.5 PTS" if status_tier == "VERIFIED" else "+0.5 PTS"
                                    stored_ref = art_proof.strip() if art_proof.strip() else uploaded_proof.name

                                    supabase.table("skill_artifacts").insert(
                                        {
                                            "user_id": user.id,
                                            "skill_name": art_skill,
                                            "artifact_type": art_type,
                                            "title": art_title.strip(),
                                            "proof_reference": stored_ref,
                                            "verification_status": status_tier,
                                            "verification_meta": meta_msg,
                                            "proof_hash": file_hash,
                                            "proof_url": public_url,
                                            "shipped_at": now_iso,
                                        }
                                    ).execute()

                                    supabase.table("commitments").insert(
                                        {
                                            "user_id": user.id,
                                            "department_name": "Skills & Development",
                                            "title": f"SHIPPED [{art_skill} · {status_tier}]: {art_title.strip()}",
                                            "is_done": True,
                                        }
                                    ).execute()

                                    st.success(f"{meta_msg} — {pts_earned} credited to your EGO Score!")
                                    st.rerun()

        st.write("")
        if not artifacts:
            st.info("No verified artifacts logged yet. Ship something real and verify it above.")
        else:
            for art in artifacts:
                shipped_date = art["shipped_at"][:10] if art.get("shipped_at") else "—"
                status = art.get("verification_status") or "VERIFIED"
                badge_col = "#22C55E" if status == "VERIFIED" else "#F59E0B"
                meta = art.get("verification_meta") or art.get("proof_reference") or ""
                link_md = f" · [Inspect Proof]({art['proof_url']})" if art.get("proof_url") else ""

                c_a1, c_a2, c_a3 = st.columns([0.74, 0.18, 0.08])
                with c_a1:
                    st.markdown(
                        f"**[{art['skill_name'].upper()} · {art['artifact_type'].upper()}]** {art['title']} *(Shipped {shipped_date})*{link_md}<br>"
                        f"<span style='font-size:12px; color:#A1A1AA;'>{meta}</span>",
                        unsafe_allow_html=True,
                    )
                with c_a2:
                    st.markdown(
                        f"<div style='text-align:right; font-size:11px; font-weight:800; color:{badge_col}; padding-top:6px;'>{status}</div>",
                        unsafe_allow_html=True,
                    )
                with c_a3:
                    if st.button("✕", key=f"del_art_{art['id']}", help="Delete artifact"):
                        supabase.table("skill_artifacts").delete().eq("id", art["id"]).execute()
                        st.rerun()

    # =========================================================
    # TAB 3: SKILL MASTERY ROSTER
    # =========================================================
    with tab_roster:
        with st.form("add_skill_form", clear_on_submit=True):
            s1, s2, s3 = st.columns([1.6, 1.2, 1.2])
            with s1:
                sk_name = st.text_input("Skill Name", placeholder="e.g., Python & AI Engineering")
            with s2:
                sk_cat = st.selectbox(
                    "Domain",
                    ["Technical / Coding", "Finance / Trading", "Communication / Sales", "Design / Creative", "Language", "Leadership"],
                )
            with s3:
                sk_hrs = st.number_input(
                    "Committed Practice Hrs / Week",
                    min_value=0.5,
                    max_value=40.0,
                    value=5.0,
                    step=0.5,
                )

            sk_drill = st.text_input(
                "Daily Non-Negotiable Drill (Locked 20h per execution)",
                placeholder="e.g., Write & push 50 lines of production code, or solve 2 algorithm problems",
            )

            if st.form_submit_button("LOCK IN SKILL STANDARD", width="stretch") and sk_name.strip() and sk_drill.strip():
                supabase.table("user_skills").insert(
                    {
                        "user_id": user.id,
                        "skill_name": sk_name.strip(),
                        "category": sk_cat,
                        "weekly_hours_target": float(sk_hrs),
                        "daily_drill": sk_drill.strip(),
                    }
                ).execute()
                st.rerun()

        st.write("")
        if not skills:
            st.info("No skill tracks defined yet. Lock in your first skill above.")
        else:
            week_ago = datetime.now(timezone.utc) - timedelta(days=7)
            s_cols = st.columns(3)
            for idx, sk in enumerate(skills):
                sk_all_mins = sum(r["duration_minutes"] for r in practice_logs if r["skill_id"] == sk["id"])
                sk_wk_mins = sum(
                    r["duration_minutes"]
                    for r in practice_logs
                    if r["skill_id"] == sk["id"]
                    and r.get("completed_at")
                    and _parse_utc(r["completed_at"]) >= week_ago
                )
                sk_all_hrs = round(sk_all_mins / 60.0, 2)
                sk_wk_hrs = round(sk_wk_mins / 60.0, 2)
                committed = float(sk.get("weekly_hours_target", 5.0))
                diff_h = round(sk_wk_hrs - committed, 2)

                tier_name, next_milestone = _get_mastery_tier(sk_all_hrs)
                tier_pct = min(1.0, sk_all_hrs / next_milestone) if next_milestone > 0 else 1.0

                bal_txt = f"+{diff_h}h SURPLUS" if diff_h >= 0 else f"{diff_h}h DEFICIT"
                bal_col = "#22C55E" if diff_h >= 0 else "#E32636"

                with s_cols[idx % 3]:
                    st.markdown(
                        f"""
                        <div class="ego-card ego-card-accent">
                            <div class="ego-rank-label">{sk['category']} · {tier_name}</div>
                            <div style="font-size: 18px; font-weight: 900; margin-bottom: 6px;">{sk['skill_name']}</div>
                            <div style="font-size: 12px; color: #A1A1AA; margin-bottom: 8px;">
                                Daily Drill: <strong style="color:#E4E4E7;">{sk['daily_drill']}</strong>
                            </div>
                            <div style="font-size: 13px; color: #D4D4D8;">
                                This Week: <strong>{sk_wk_hrs} / {committed} hrs</strong> (<span style="color:{bal_col}; font-weight:800;">{bal_txt}</span>)
                            </div>
                            <div style="font-size: 12px; color: #A1A1AA; margin-top: 6px;">
                                Cumulative Mastery: <strong style="color:#FFFFFF;">{sk_all_hrs} / {next_milestone:g} hrs</strong>
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                    st.progress(tier_pct)

    # =========================================================
    # TAB 4: PRACTICE AUDIT LOG
    # =========================================================
    with tab_audit:
        if not practice_logs:
            st.info("No deliberate practice sessions logged yet.")
        else:
            df = pd.DataFrame(
                [
                    {
                        "Date": row["completed_at"][:10] if row.get("completed_at") else "—",
                        "Skill": row["skill_name"],
                        "Hours": round(row["duration_minutes"] / 60.0, 2),
                        "Type": "Daily Drill" if row.get("drill_completed") else "Deep Practice",
                        "Output / Proof": row["output_summary"],
                    }
                    for row in practice_logs
                ]
            )
            st.dataframe(df, width="stretch", hide_index=True)