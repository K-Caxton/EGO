import streamlit as st
from core.database import get_supabase_client
from components.branding import render_branding


def render_auth_gate():
    """Render login/signup screen if user is not authenticated."""
    supabase = get_supabase_client()

    if "user" in st.session_state and st.session_state.user is not None:
        return st.session_state.user

    render_branding()

    col_left, col_center, col_right = st.columns([1, 1.4, 1])
    with col_center:
        tab_login, tab_signup = st.tabs(["SIGN IN", "CREATE ACCOUNT"])

        with tab_login:
            with st.form("login_form"):
                email = st.text_input("Email")
                password = st.text_input("Password", type="password")
                if st.form_submit_button("ENTER EGO", use_container_width=True):
                    try:
                        res = supabase.auth.sign_in_with_password(
                            {"email": email, "password": password}
                        )
                        st.session_state.user = res.user
                        st.rerun()
                    except Exception as e:
                        st.error(f"Authentication failed: {e}")

        with tab_signup:
            with st.form("signup_form"):
                username = st.text_input("Public Handle (e.g., apex_ke)")
                country = st.selectbox(
                    "Country (National Leaderboard)",
                    ["Kenya", "Uganda", "Tanzania", "Nigeria", "South Africa", "United Kingdom", "United States", "Other"],
                )
                email = st.text_input("Email")
                password = st.text_input("Password (min 6 chars)", type="password")

                if st.form_submit_button("CLAIM YOUR STANDARD", use_container_width=True):
                    if not username.strip():
                        st.warning("Choose a public handle for the leaderboards.")
                    else:
                        try:
                            res = supabase.auth.sign_up(
                                {
                                    "email": email,
                                    "password": password,
                                    "options": {
                                        "data": {
                                            "username": username.strip().lower(),
                                            "country": country,
                                        }
                                    },
                                }
                            )
                            if res.session:
                                st.session_state.user = res.user
                                st.rerun()
                            else:
                                st.success("Account created! Switch to SIGN IN above to enter EGO.")
                        except Exception as e:
                            st.error(f"Registration failed: {e}")

    st.stop()