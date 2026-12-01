import os
import sys

import pandas as pd
import streamlit as st

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "db"))
import database as db  # noqa: E402

st.set_page_config(layout="wide")
st.title("JOB TRACKER — Seoul")


@st.cache_data(ttl=600)
def load(sql):
    with db.get_connection() as conn:
        return db.query_df(conn, sql)


df = load("SELECT * FROM v_offers")
evaluated = df[df["evaluated_at"].notna()]

# --- KPIs superiores, siempre visibles ---
col1, col2, col3, col4 = st.columns(4)
col1.metric("Tracked offers", len(df))
col2.metric("Avg. visa likelihood", f"{evaluated['visa_sponsorship_likelihood'].mean():.0f}%")
col3.metric("Unique companies", df["company"].nunique())
col4.metric("Last update", pd.to_datetime(df["last_seen"]).max().strftime("%d/%m/%Y") if not df.empty else "N/D")

tab1, tab2, tab3, tab4 = st.tabs(["Skills", "Trends", "Companies & languages", "Filterable table"])

with tab1:
    st.subheader("Most requested skills")
    st.caption("Only offers evaluated with full skill extraction (evaluation_version >= 2).")
    skills = load("SELECT * FROM v_skill_ranking")
    if skills.empty:
        st.info("No skills extracted yet: they will appear as new offers are evaluated.")
    else:
        st.bar_chart(skills.head(25).set_index("skill")["offers"])
        st.dataframe(skills, width="stretch")

with tab2:
    st.subheader("Demand by month")
    demand = load("SELECT * FROM v_monthly_demand")
    if not demand.empty:
        st.markdown("**Active offers per month** (seen at least one day that month)")
        st.bar_chart(demand.pivot_table(index="month", columns="role_category", values="active_offers", aggfunc="sum"))
        st.markdown("**New offers per month**")
        st.bar_chart(demand.pivot_table(index="month", columns="role_category", values="new_offers", aggfunc="sum"))

with tab3:
    col_a, col_b = st.columns(2)
    with col_a:
        st.subheader("Top hiring companies")
        st.dataframe(load("SELECT * FROM v_top_companies"), width="stretch")
    with col_b:
        st.subheader("English & visa openness")
        st.dataframe(load("SELECT * FROM v_language_visa"), width="stretch")

with tab4:
    st.subheader("Explore the tracked offers, ranked by match score")
    col_f1, col_f2, col_f3 = st.columns(3)
    with col_f1:
        role_filter = st.multiselect("Role category", sorted(evaluated["role_category"].dropna().unique()))
    with col_f2:
        company_filter = st.multiselect("Company", sorted(df["company"].dropna().unique()))
    with col_f3:
        min_visa_likelihood = st.slider("Minimum visa likelihood (%)", 0, 100, 0)

    df_filtered = evaluated.sort_values("match_score", ascending=False)
    if role_filter:
        df_filtered = df_filtered[df_filtered["role_category"].isin(role_filter)]
    if company_filter:
        df_filtered = df_filtered[df_filtered["company"].isin(company_filter)]
    df_filtered = df_filtered[df_filtered["visa_sponsorship_likelihood"].fillna(0) >= min_visa_likelihood]

    st.dataframe(df_filtered, width="stretch")
