from datetime import datetime, timedelta, timezone
import time
import extra_streamlit_components as stx
import streamlit as st
from core.database import get_supabase_client

SESSION_TIMEOUT_HOURS = 0.25  # 15 minutes


def _get_cookie_manager():
    return stx.CookieManager(key="ego_auth_cookies")


def clear_auth_session():
    """Clears both Streamlit session state and persistent browser cookies on sign-out."""
    cookies = _get_cookie_manager()
    for name in ("ego_access_token", "ego_refresh_token"):
        try:
            cookies.delete(name, key=f"del_{name}")
        except Exception:
            pass
    st.session_state.user = None
    st.session_state.pop("_auth_cookie_pending", None)


def render_auth_gate():
    """
    Persistent authentication gate:
    1. Checks active st.session_state.user first (instant).
    2. Waits for CookieManager frontend hydration on page reload so cookies aren't read as None prematurely.
    3. Restores session from browser cookies and rotates refreshed tokens cleanly.
    """
    supabase = get_supabase_client()
    cookies = _get_cookie_manager()

    # If cookies were just written on the previous run, allow the browser 1 cycle to commit them before rerunning
    if st.session_state.pop("_auth_cookie_pending", False):
        time.sleep(0.15)
        st.rerun()

    # 1. Already active in current memory session
    if st.session_state.get("user") is not None:
        return st.session_state.user

    # 2. Wait for CookieManager to hydrate on initial page reload (get_all() is None before frontend mounts)
    all_cookies = cookies.get_all()
    if all_cookies is None:
        st.stop()

    access_token = all_cookies.get("ego_access_token")
    refresh_token = all_cookies.get("ego_refresh_token")

    if access_token and refresh_token:
        try:
            res = supabase.auth.set_session(access_token, refresh_token)
            if res and res.user and res.session:
                st.session_state.user = res.user
                expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_TIMEOUT_HOURS)
                cookies.set(
                    "ego_access_token",
                    res.session.access_token,
                    expires_at=expires,
                    key="set_acc_refresh",
                )
                cookies.set(
                    "ego_refresh_token",
                    res.session.refresh_token,
                    expires_at=expires,
                    key="set_ref_refresh",
                )
                return res.user
        except Exception:
            clear_auth_session()

    # 3. Render Login / Registration Gate
    st.markdown(
        """
        <div style="max-width: 460px; margin: 40px auto 16px auto; text-align: center;">
            <div style="font-size: 42px; font-weight: 950; color: #E32636; letter-spacing: -2px;">EGO.</div>
            <div style="font-size: 12px; color: #A1A1AA; font-weight: 700; letter-spacing: 1.5px;">
                YOUR STANDARDS. YOUR COMMITMENT.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    _, mid, _ = st.columns([1, 1.4, 1])
    with mid:
        tab_login, tab_signup = st.tabs(["SIGN IN", "CREATE ACCOUNT"])

        with tab_login:
            with st.form("ego_login_form"):
                email = st.text_input("Email", placeholder="you@example.com")
                password = st.text_input("Password", type="password", placeholder="••••••••")
                mins = int(SESSION_TIMEOUT_HOURS * 60)
                remember = st.checkbox(f"Keep me signed in for {mins} minutes", value=True)

                if st.form_submit_button("ENTER COMMAND CENTER", width="stretch"):
                    if not email.strip() or not password:
                        st.warning("Enter both email and password.")
                    else:
                        try:
                            auth_res = supabase.auth.sign_in_with_password(
                                {"email": email.strip(), "password": password}
                            )
                            if auth_res and auth_res.user and auth_res.session:
                                st.session_state.user = auth_res.user
                                if remember:
                                    expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_TIMEOUT_HOURS)
                                    cookies.set(
                                        "ego_access_token",
                                        auth_res.session.access_token,
                                        expires_at=expires,
                                        key="set_acc_login",
                                    )
                                    cookies.set(
                                        "ego_refresh_token",
                                        auth_res.session.refresh_token,
                                        expires_at=expires,
                                        key="set_ref_login",
                                    )
                                    st.session_state["_auth_cookie_pending"] = True
                                else:
                                    st.rerun()
                        except Exception as exc:
                            st.error(f"Sign-in failed: {exc}")

        with tab_signup:
            with st.form("ego_signup_form"):
                new_username = st.text_input("Username (Public Handle)", placeholder="e.g., kayce")
                new_country = st.text_input("Country", value="Kenya")
                new_email = st.text_input("Email", placeholder="you@example.com")
                new_password = st.text_input("Password (min 6 chars)", type="password")

                if st.form_submit_button("LOCK IN IDENTITY", width="stretch"):
                    if not new_username.strip() or not new_email.strip() or len(new_password) < 6:
                        st.warning("Provide a username, valid email, and password (at least 6 characters).")
                    else:
                        try:
                            reg_res = supabase.auth.sign_up(
                                {
                                    "email": new_email.strip(),
                                    "password": new_password,
                                    "options": {
                                        "data": {
                                            "username": new_username.strip().lower(),
                                            "country": new_country.strip() or "Global",
                                        }
                                    },
                                }
                            )
                            if reg_res and reg_res.user:
                                supabase.table("profiles").upsert(
                                    {
                                        "id": reg_res.user.id,
                                        "username": new_username.strip().lower(),
                                        "country": new_country.strip() or "Global",
                                        "monthly_score": 0.0,
                                        "monthly_rank": "E",
                                        "all_time_rank": "E",
                                        "streak_days": 0,
                                    }
                                ).execute()

                                for dept in ["Fitness", "Academics", "Skills & Development"]:
                                    supabase.table("departments").insert(
                                        {"user_id": reg_res.user.id, "name": dept}
                                    ).execute()

                                if reg_res.session:
                                    st.session_state.user = reg_res.user
                                    expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_TIMEOUT_HOURS)
                                    cookies.set(
                                        "ego_access_token",
                                        reg_res.session.access_token,
                                        expires_at=expires,
                                        key="set_acc_reg",
                                    )
                                    cookies.set(
                                        "ego_refresh_token",
                                        reg_res.session.refresh_token,
                                        expires_at=expires,
                                        key="set_ref_reg",
                                    )
                                    st.session_state["_auth_cookie_pending"] = True
                                else:
                                    st.success("Account created! Check your email to confirm, then sign in.")
                        except Exception as exc:
                            st.error(f"Registration failed: {exc}")

    st.stop()