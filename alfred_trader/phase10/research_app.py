"""Safe standalone Streamlit entry point, with no trading or evidence cycles."""
import streamlit as st
from alfred_trader.phase10.dashboard_ui import render_research_dashboard


def main() -> None:
    st.set_page_config(page_title="ALFRED Research v0.11", page_icon="◈", layout="wide")
    render_research_dashboard()


if __name__ == "__main__":
    main()
