import io
import os
import re
import datetime as dt
from typing import List, Dict, Optional

import altair as alt
import pandas as pd
import pdfplumber
import streamlit as st
from dateutil import parser as date_parser
from openai import OpenAI
from dotenv import load_dotenv
import plotly.express as px

load_dotenv()

st.set_page_config(page_title="Expense Dashboard", layout="wide")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

CATEGORY_SET = [
    "Groceries",
    "Restaurants",
    "Gas",
    "Shopping",
    "Utilities",
    "Travel",
    "Entertainment",
    "Subscriptions",
    "Healthcare",
    "Education",
    "Fees",
    "Other",
]


def clean_amount(val) -> Optional[float]:
    if pd.isna(val):
        return None
    text = str(val).strip().replace("\u00a0", " ")
    text = text.replace(",", "")
    if text.endswith("-"):
        text = f"-{text[:-1]}"
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    text = re.sub(r"[a-zA-Z$€£₹]", "", text).strip()
    matches = re.findall(r"-?\d+(?:\.\d+)?", text)
    match = matches[-1] if matches else None
    try:
        return float(match) if match else float(text)
    except Exception:
        return None


def infer_date(text: str) -> Optional[pd.Timestamp]:
    if not text or pd.isna(text):
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return pd.to_datetime(text, format=fmt)
        except Exception:
            continue
    try:
        parsed = date_parser.parse(text, default=dt.datetime(dt.date.today().year, 1, 1))
        return pd.to_datetime(parsed.date())
    except Exception:
        return None


def normalize_table(df: pd.DataFrame, card_name: str) -> pd.DataFrame:
    # If single-column lines, try regex parse
    if df.shape[1] <= 1:
        rows = []
        for cell in df.iloc[:, 0].astype(str):
            m = re.match(r"(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+(.*)\s+(-?\d[\d,]*\.?\d*)$", cell.strip())
            if m:
                rows.append(
                    {
                        "date": infer_date(m.group(1)),
                        "description": m.group(2).strip(),
                        "amount": clean_amount(m.group(3)),
                        "card_name": card_name,
                    }
                )
        if rows:
            out = pd.DataFrame(rows)
            out["category"] = None
            out["month"] = out["date"].dt.month
            out["year"] = out["date"].dt.year
            return out[["date", "description", "amount", "card_name", "category", "month", "year"]]
    df = df.copy()
    df = df.copy()
    df = df.dropna(how="all").dropna(axis=1, how="all")
    if df.empty:
        return pd.DataFrame()
    df.columns = [str(c).strip().lower() for c in df.columns]
    col_map = {
        "date": "date",
        "transaction date": "date",
        "posting date": "date",
        "posted date": "date",
        "description": "description",
        "merchant": "description",
        "transaction merchant name or transaction description": "description",
        "details": "description",
        "amount": "amount",
        "$ amount": "amount",
        "transaction amount": "amount",
    }
    renamed = {}
    for c in df.columns:
        if c in col_map:
            renamed[c] = col_map[c]
        elif "amount" in c and "amount" not in renamed.values():
            renamed[c] = "amount"
        elif "date" in c and "date" not in renamed.values():
            renamed[c] = "date"
        elif ("desc" in c or "merchant" in c) and "description" not in renamed.values():
            renamed[c] = "description"
    df = df.rename(columns=renamed)
    if "date" not in df.columns and df.shape[1] >= 1:
        df["date"] = df.iloc[:, 0]
    if "description" not in df.columns and df.shape[1] >= 2:
        df["description"] = df.iloc[:, 1]
    if "amount" not in df.columns and df.shape[1] >= 3:
        df["amount"] = df.iloc[:, 2]

    if "date" not in df.columns and "description" in df.columns:
        dates, descs = [], []
        for txt in df["description"].astype(str):
            m = re.match(r"(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+(.*)", txt)
            if m:
                dates.append(m.group(1))
                descs.append(m.group(2))
            else:
                dates.append(None)
                descs.append(txt)
        df["description"] = descs
        df["date"] = dates

    df["date"] = df["date"].apply(lambda x: infer_date(str(x)) if pd.notna(x) else None)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["amount"] = df["amount"].apply(clean_amount)
    df = df.dropna(subset=["date", "amount", "description"])
    df["card_name"] = card_name
    df["category"] = None
    df["month"] = df["date"].dt.month
    df["year"] = df["date"].dt.year
    df["description"] = df["description"].astype(str).str.strip()
    df["amount"] = df["amount"].astype(float)
    return df[["date", "description", "amount", "card_name", "category", "month", "year"]]


def parse_pdf(file_bytes: bytes, filename: str) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    line_rows: List[Dict] = []
    try:
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page in pdf.pages:
                for tbl in page.extract_tables() or []:
                    df = pd.DataFrame(tbl)
                    if df.empty:
                        continue
                    header = " ".join(df.iloc[0].astype(str).str.lower())
                    if any(k in header for k in ["date", "description", "amount", "$"]):
                        df.columns = df.iloc[0]
                        df = df[1:]
                    frames.append(df)
                for line in (page.extract_text() or "").splitlines():
                    m = re.match(r"(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+(.*)\s+(-?\d[\d,]*\.?\d*)$", line.strip())
                    if m:
                        line_rows.append(
                            {
                                "date": infer_date(m.group(1)),
                                "description": m.group(2).strip(),
                                "amount": clean_amount(m.group(3)),
                                "card_name": os.path.splitext(filename)[0],
                                "category": None,
                            }
                        )
    except Exception:
        return pd.DataFrame()
    if not frames and not line_rows:
        return pd.DataFrame()
    card_guess = os.path.splitext(filename)[0]
    tables_df = pd.concat([normalize_table(f, card_guess) for f in frames], ignore_index=True) if frames else pd.DataFrame()
    lines_df = pd.DataFrame(line_rows)
    if not lines_df.empty:
        lines_df["month"] = lines_df["date"].dt.month
        lines_df["year"] = lines_df["date"].dt.year
        lines_df = lines_df[["date", "description", "amount", "card_name", "category", "month", "year"]]
    combined = pd.concat([tables_df, lines_df], ignore_index=True)
    combined = combined.dropna(subset=["amount"])
    combined = filter_noise(combined)
    return combined


def filter_noise(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    month_names = (
        "january|february|march|april|may|june|july|august|september|october|november|december"
    )
    noise_mask = (
        df["description"].str.lower().str.fullmatch(rf"({month_names})\s+\d{{4}}", na=False)
        & df["amount"].between(1900, 2105)
    )
    numeric_desc = df["description"].str.fullmatch(r"\d{4}", na=False)
    df = df[~(noise_mask | numeric_desc)]
    return df


def dedupe(new_df: pd.DataFrame, existing: pd.DataFrame) -> pd.DataFrame:
    if existing is None or existing.empty:
        return new_df
    merged = new_df.merge(
        existing[["date", "description", "amount", "card_name"]],
        on=["date", "description", "amount", "card_name"],
        how="left",
        indicator=True,
    )
    return merged[merged["_merge"] == "left_only"].drop(columns=["_merge"])


def categorize_rows(df: pd.DataFrame, cache: Dict[str, str]) -> pd.DataFrame:
    if df.empty:
        return df
    if client is None:
        df["category"] = df["category"].fillna("Other")
        return df
    to_fill = df[df["category"].isna()]
    for idx, row in to_fill.iterrows():
        key = row["description"].strip().lower()
        if key in cache:
            df.at[idx, "category"] = cache[key]
            continue
        prompt = (
            "Classify this transaction into one of: "
            + ", ".join(CATEGORY_SET)
            + ". Return ONLY the category.\n"
            f"Description: {row['description']}\nAmount: {row['amount']}\nCard: {row['card_name']}"
        )
        try:
            resp = client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                max_tokens=4,
            )
            cat = resp.choices[0].message.content.strip()
            if cat not in CATEGORY_SET:
                cat = "Other"
        except Exception:
            cat = "Other"
        cache[key] = cat
        df.at[idx, "category"] = cat
    return df


def qna_answer(question: str, df: pd.DataFrame) -> str:
    if df.empty:
        return "No data available."

    q_lower = question.lower()
    month_map = {
        "january": 1,
        "february": 2,
        "march": 3,
        "april": 4,
        "may": 5,
        "june": 6,
        "july": 7,
        "august": 8,
        "september": 9,
        "october": 10,
        "november": 11,
        "december": 12,
    }

    month = None
    year = None
    for name, num in month_map.items():
        if name in q_lower:
            month = num
            break
    m_year = re.search(r"(20\d{2})", q_lower)
    if m_year:
        year = int(m_year.group(1))
    if month and not year:
        year = dt.date.today().year

    category = None
    for cat in CATEGORY_SET:
        if cat.lower() in q_lower:
            category = cat
            break

    merchant = None
    merchant_keywords = ["h-e-b", "heb", "h‑e‑b"]
    for kw in merchant_keywords:
        if kw in q_lower:
            merchant = "heb"
            break

    filtered = df.copy()
    if month:
        filtered = filtered[filtered["month"] == month]
    if year:
        filtered = filtered[filtered["year"] == year]
    if category:
        filtered = filtered[filtered["category"] == category]
    if merchant:
        filtered = filtered[filtered["description"].str.lower().str.contains("h-e-b|heb")]

    if filtered.empty:
        return "No matching transactions found for that query."

    total = filtered["amount"].sum()
    top_cat = (
        filtered.groupby("category")["amount"].sum().sort_values(ascending=False).head(1)
    )
    cat_text = top_cat.index[0] if not top_cat.empty else "N/A"
    return f"Total spend: ${total:,.2f}. Top category: {cat_text}."


def render_charts(df: pd.DataFrame):
    if df.empty:
        st.info("No data to display.")
        return

    df = df.copy()
    df["label"] = df["year"].astype(str) + "-" + df["month"].astype(str).str.zfill(2)

    # Overall monthly aggregations
    monthly = (
        df.groupby(["label", "year", "month"])["amount"]
        .agg(total_spend="sum", transaction_count="count")
        .reset_index()
        .sort_values(["year", "month"])
    )
    top_cat_per_month = (
        df.groupby(["label", "category"])["amount"].sum().reset_index().sort_values(["label", "amount"], ascending=[True, False])
    )
    top_cat_map = top_cat_per_month.groupby("label").first()["category"]

    month_options = ["All months"] + monthly["label"].unique().tolist()
    selected_month = st.selectbox("Select month", month_options, index=0)

    # KPI row
    kpi_col1, kpi_col2, kpi_col3 = st.columns(3)
    if selected_month == "All months":
        total_spend = monthly["total_spend"].sum()
        txn_count = monthly["transaction_count"].sum()
        top_cat_global = (
            df.groupby("category")["amount"].sum().sort_values(ascending=False).head(1)
        )
        kpi_col1.metric("Total Spend", f"${total_spend:,.2f}")
        kpi_col2.metric("Transactions", int(txn_count))
        kpi_col3.metric("Top Category", top_cat_global.index[0] if not top_cat_global.empty else "-")
    else:
        month_df = monthly[monthly["label"] == selected_month]
        total_spend = month_df["total_spend"].sum()
        txn_count = month_df["transaction_count"].sum()
        top_cat = top_cat_map.get(selected_month, "-")
        kpi_col1.metric(f"Total Spend ({selected_month})", f"${total_spend:,.2f}")
        kpi_col2.metric("Transactions", int(txn_count))
        kpi_col3.metric("Top Category", top_cat if top_cat else "-")

    # Row 2: Stacked bar by category per month, line of total spend per month
    col1, col2 = st.columns(2)

    cat_month = (
        df.groupby(["label", "category"])["amount"].sum().reset_index()
    )
    stacked_bar = px.bar(
        cat_month,
        x="label",
        y="amount",
        color="category",
        title="Spend by Category per Month",
        labels={"label": "Month", "amount": "Amount"},
    )
    stacked_bar.update_yaxes(tickprefix="$", separatethousands=True)
    stacked_bar.update_layout(xaxis_tickangle=-45, legend_title_text="Category")
    stacked_bar.update_traces(hovertemplate="Month %{x}<br>Category %{legendgroup}<br>$%{y:,.2f}<extra></extra>")
    col1.plotly_chart(stacked_bar, use_container_width=True)

    line_chart = px.line(
        monthly,
        x="label",
        y="total_spend",
        markers=True,
        title="Total Spend per Month",
        labels={"label": "Month", "total_spend": "Amount"},
    )
    line_chart.update_yaxes(tickprefix="$", separatethousands=True)
    line_chart.update_layout(xaxis_tickangle=-45)
    line_chart.update_traces(hovertemplate="Month %{x}<br>$%{y:,.2f}<extra></extra>")
    col2.plotly_chart(line_chart, use_container_width=True)

    # Row 3: single-month view
    col3, col4 = st.columns(2)
    if selected_month != "All months":
        month_df = df[df["label"] == selected_month]
        by_cat = month_df.groupby("category")["amount"].sum().reset_index().sort_values("amount", ascending=False)
        cat_bar = px.bar(
            by_cat,
            x="category",
            y="amount",
            title=f"Spend by Category ({selected_month})",
            labels={"category": "Category", "amount": "Amount"},
        )
        cat_bar.update_yaxes(tickprefix="$", separatethousands=True)
        cat_bar.update_layout(xaxis_tickangle=-30)
        cat_bar.update_traces(hovertemplate="Category %{x}<br>$%{y:,.2f}<extra></extra>")
        col3.plotly_chart(cat_bar, use_container_width=True)

        top_merchants = (
            month_df.groupby("description")["amount"]
            .sum()
            .reset_index()
            .sort_values("amount", ascending=False)
            .head(5)
        )
        col4.subheader(f"Top Merchants ({selected_month})")
        col4.dataframe(top_merchants, use_container_width=True)
    else:
        col3.info("Select a month to see per-category and top merchant details.")
        col4.info("Select a month to see top merchants.")


if "df" not in st.session_state:
    st.session_state.df = pd.DataFrame(
        columns=["date", "description", "amount", "card_name", "category", "month", "year"]
    )
if "cat_cache" not in st.session_state:
    st.session_state.cat_cache = {}

st.title("Personal Expense Dashboard (Streamlit + OpenAI)")

with st.sidebar:
    st.header("Upload PDFs")
    uploads = st.file_uploader("PDF statements", type=["pdf"], accept_multiple_files=True)
    if st.button("Parse PDFs", use_container_width=True):
        new_rows = []
        for f in uploads or []:
            parsed = parse_pdf(f.read(), f.name)
            new_rows.append(parsed)
        if new_rows:
            combined = pd.concat(new_rows, ignore_index=True)
            combined = dedupe(combined, st.session_state.df)
            combined = categorize_rows(combined, st.session_state.cat_cache)
            st.session_state.df = pd.concat([st.session_state.df, combined], ignore_index=True)
            st.success(f"Added {len(combined)} new rows.")
        else:
            st.warning("No transactions parsed.")

    st.header("Filters")
    if not st.session_state.df.empty:
        min_date, max_date = st.session_state.df["date"].min(), st.session_state.df["date"].max()
    else:
        min_date, max_date = dt.date.today(), dt.date.today()
    start_date = st.date_input("Start date", min_value=min_date, max_value=max_date, value=min_date)
    end_date = st.date_input("End date", min_value=min_date, max_value=max_date, value=max_date)
    cards = ["All"] + sorted(st.session_state.df["card_name"].dropna().unique().tolist())
    card_sel = st.selectbox("Card", cards)
    cats = ["All"] + CATEGORY_SET
    cat_sel = st.selectbox("Category", cats)

df = st.session_state.df.copy()
if not df.empty:
    mask = (df["date"].dt.date >= start_date) & (df["date"].dt.date <= end_date)
    if card_sel != "All":
        mask &= df["card_name"] == card_sel
    if cat_sel != "All":
        mask &= df["category"] == cat_sel
    df = df[mask]

st.subheader("KPIs")
col_a, col_b, col_c = st.columns(3)
total_spend = df["amount"].sum() if not df.empty else 0
col_a.metric("Total Spend", f"${total_spend:,.2f}")
col_b.metric("Transactions", len(df))
top_cat = df.groupby("category")["amount"].sum().sort_values(ascending=False).head(1)
col_c.metric("Top Category", top_cat.index[0] if not top_cat.empty else "-")

st.subheader("Charts")
render_charts(df)

st.subheader("Transactions (editable category)")
if not df.empty:
    edited = df.copy()
    edited["category"] = edited["category"].apply(lambda c: c if c in CATEGORY_SET else "Other")
    edited["category"] = edited["category"].astype("category")
    edited = st.data_editor(
        edited,
        column_config={
            "date": st.column_config.DateColumn("Date"),
            "amount": st.column_config.NumberColumn("Amount", format="%.2f"),
            "category": st.column_config.SelectboxColumn("Category", options=CATEGORY_SET),
        },
        hide_index=True,
        use_container_width=True,
        num_rows="fixed",
    )
    st.session_state.df.update(edited)
else:
    st.info("No transactions to show.")

st.subheader("Ask a question about your spending")
question = st.text_input("E.g., 'This month, where did I spend more?'")
if st.button("Ask"):
    answer = qna_answer(question, df)
    st.success(answer if answer else "No answer.")
elif client is None:
    st.warning("OpenAI API key not set. Set OPENAI_API_KEY in .env or env vars and restart.")

st.caption("Set OPENAI_API_KEY in your environment or .env, then run `streamlit run streamlit_app.py`.")
