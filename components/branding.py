
import streamlit as st


def render_branding():
    """Display the official EGO brand identity."""

    st.markdown(
        """
        <div class="ego-brand">EGO.</div>

        <div class="ego-statement">
            Not because you think you're better than others,
            but because you refuse to keep betraying the
            standards you've set for yourself.
        </div>

        <div class="ego-tagline">
            YOUR STANDARDS. YOUR COMMITMENT.
        </div>

        <hr class="ego-divider">
        """,
        unsafe_allow_html=True
    )


def render_page_heading(title, subtitle=None):
    """Display a consistent heading across EGO pages."""

    st.markdown(
        f"""
        <div class="ego-page-title">{title}</div>
        <div class="ego-page-subtitle">
            {subtitle or ""}
        </div>
        """,
        unsafe_allow_html=True
    )
