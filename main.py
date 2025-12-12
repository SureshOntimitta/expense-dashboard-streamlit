"""
Personal expense dashboard backend with FastAPI + SQLite.

Run locally:
    uvicorn main:app --reload
Open frontend:
    http://localhost:8000
"""

import io
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pdfplumber
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from sqlmodel import Field, Session, SQLModel, create_engine, select

# Basic category mapping; extendable by the user.
CATEGORY_KEYWORDS: Dict[str, List[str]] = {
    "Transport": ["uber", "lyft", "ride", "taxi", "shell", "exxon"],
    "Groceries": ["walmart", "costco", "heb", "whole foods", "trader joe", "aldi"],
    "Entertainment": ["netflix", "disney", "hulu", "spotify", "movie", "cinema"],
    "Restaurants": ["restaurant", "cafe", "coffee", "mcdonald", "starbucks", "chipotle"],
    "Travel": ["airlines", "hotel", "marriott", "hilton", "airbnb"],
    "Shopping": ["amazon", "target", "walmart.com", "best buy", "etsy"],
    "Health": ["pharmacy", "walgreens", "cvs", "doctor", "clinic", "dentist"],
}


class Transaction(SQLModel, table=True):
    """Table for all transactions."""

    id: Optional[int] = Field(default=None, primary_key=True)
    date: date
    description: str
    amount: float
    category: str
    card_name: Optional[str] = Field(default=None, index=True)
    month: int = Field(index=True)
    year: int = Field(index=True)
    raw_source: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=datetime.utcnow)


DATABASE_URL = "sqlite:///./expenses.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

app = FastAPI(title="Expense Dashboard API")

# Allow local static frontend + API usage.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


def create_db():
    SQLModel.metadata.create_all(engine)


def ensure_schema() -> None:
    with engine.connect() as conn:
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(transactions);").fetchall()}
        if "raw_source" not in columns:
            try:
                conn.exec_driver_sql("ALTER TABLE transactions ADD COLUMN raw_source TEXT;")
            except Exception:
                pass
        if "created_at" not in columns:
            try:
                conn.exec_driver_sql("ALTER TABLE transactions ADD COLUMN created_at DATETIME;")
            except Exception:
                pass


def categorize(description: str) -> str:
    desc = description.lower()
    for cat, keywords in CATEGORY_KEYWORDS.items():
        if any(keyword in desc for keyword in keywords):
            return cat
    return "Other"


def clean_amount(value) -> Optional[float]:
    if pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("\u00a0", " ").strip()  # non-breaking space
    lower = text.lower()
    # Strip currency symbols and codes
    lower = re.sub(r"[a-z]{2,5}\s*", "", lower)
    lower = lower.replace("$", "").replace("€", "").replace("£", "").replace("₹", "")
    # Remove trailing credit/debit markers
    lower = re.sub(r"\s*(cr|credit)\.?$", "", lower)
    lower = re.sub(r"\s*(dr|debit)\.?$", "", lower)
    if lower.endswith("-"):
        lower = f"-{lower[:-1]}"
    if lower.startswith("(") and lower.endswith(")"):
        lower = f"-{lower[1:-1]}"
    # Find a numeric token
    match = re.search(r"-?\\d[\\d,]*\\.?\\d*", lower)
    if match:
        candidate = match.group(0).replace(",", "")
        try:
            return float(candidate)
        except ValueError:
            return None
    try:
        return float(lower.replace(",", ""))
    except ValueError:
        return None


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df = df.dropna(how="all").dropna(axis=1, how="all")
    df.columns = [col.strip().lower() for col in df.columns]
    base_cols = {col: idx for idx, col in enumerate(df.columns)}
    if "debit" in base_cols and "credit" in base_cols:
        debit_vals = df.iloc[:, base_cols["debit"]].apply(clean_amount).fillna(0)
        credit_vals = df.iloc[:, base_cols["credit"]].apply(clean_amount).fillna(0)
        df["__computed_amount"] = debit_vals - credit_vals
    col_map = {
        "date": "date",
        "transaction date": "date",
        "posting date": "date",
        "posted date": "date",
        "description": "description",
        "merchant": "description",
        "details": "description",
        "narration": "description",
        "amount": "amount",
        "debit": "amount",
        "credit": "amount",
        "charge amount": "amount",
        "transaction amount": "amount",
        "amount ($)": "amount",
        "amount usd": "amount",
        "amount rs": "amount",
        "amt": "amount",
        "debit amt": "amount",
        "credit amt": "amount",
        "$ amount": "amount",
        "category": "category",
        "card": "card_name",
        "card name": "card_name",
        "account": "card_name",
        "transaction merchant name or transaction description": "description",
        "charges": "debit",
        "charge": "debit",
        "purchases": "debit",
        "payments": "credit",
        "credits": "credit",
        "refund": "credit",
        "payment/credit": "credit",
        "payments/credits": "credit",
    }
    renamed = {}
    for col in df.columns:
        if col in col_map:
            renamed[col] = col_map[col]
        elif "amount" in col and "amount" not in renamed.values():
            renamed[col] = "amount"
        elif "amt" in col and "amount" not in renamed.values():
            renamed[col] = "amount"
        elif "date" in col and "date" not in renamed.values():
            renamed[col] = "date"
        elif ("desc" in col or "merchant" in col or "details" in col) and "description" not in renamed.values():
            renamed[col] = "description"
        elif ("card" in col or "account" in col) and "card_name" not in renamed.values():
            renamed[col] = "card_name"
    df = df.rename(columns=renamed)

    # If still missing both, try first row as header and retry.
    if ("date" not in df.columns and "amount" not in df.columns) and len(df) > 1:
        first_row = [str(x).strip().lower() for x in df.iloc[0]]
        if any(token in " ".join(first_row) for token in ["date", "amount", "description", "merchant"]):
            df.columns = first_row
            df = df[1:]
            return normalize_columns(df)
        # Fallback: assume last column is amount if it looks numeric-like.
        last_col = df.columns[-1]
        if "amount" not in df.columns:
            df["amount"] = df[last_col]
        if "date" not in df.columns and len(df.columns) >= 2:
            df["date"] = df[df.columns[0]]
        if "description" not in df.columns and len(df.columns) >= 3:
            df["description"] = df[df.columns[1]]

    if "date" not in df.columns:
        for col in df.columns:
            parsed = pd.to_datetime(df[col], errors="coerce", infer_datetime_format=True)
            if parsed.notna().sum() >= max(2, int(len(parsed) * 0.4)):
                df["date"] = parsed.dt.date
                break
    if "date" not in df.columns and len(df.columns) >= 1:
        parsed = pd.to_datetime(df.iloc[:, 0], errors="coerce", infer_datetime_format=True)
        if parsed.notna().any():
            df["date"] = parsed.dt.date
    if "date" not in df.columns:
        best_col = None
        best_count = 0
        for col in df.columns:
            parsed = pd.to_datetime(df[col], errors="coerce", infer_datetime_format=True)
            count = parsed.notna().sum()
            if count > best_count:
                best_count = count
                best_col = parsed
        if best_col is not None and best_count > 0:
            df["date"] = best_col.dt.date

    if "__computed_amount" in df.columns:
        if "amount" in df.columns:
            existing_amount = df["amount"].apply(clean_amount)
            df["amount"] = df["__computed_amount"].combine_first(existing_amount)
        else:
            df["amount"] = df["__computed_amount"]
        df = df.drop(columns=["__computed_amount"])

    if "amount" not in df.columns:
        for col in df.columns:
            numeric = df[col].apply(clean_amount)
            if numeric.notna().sum() >= max(2, int(len(df) * 0.4)):
                df["amount"] = numeric
                break
    if "amount" not in df.columns and len(df.columns) >= 1:
        numeric = df.iloc[:, -1].apply(clean_amount)
        if numeric.notna().any():
            df["amount"] = numeric
    if "amount" not in df.columns:
        best_col = None
        best_count = 0
        for col in df.columns:
            numeric = df[col].apply(clean_amount)
            count = numeric.notna().sum()
            if count > best_count:
                best_count = count
                best_col = numeric
        if best_col is not None and best_count > 0:
            df["amount"] = best_col

    if "description" not in df.columns and len(df.columns) >= 1:
        non_numeric_cols = [c for c in df.columns if c not in {"date", "amount"}]
        if non_numeric_cols:
            desc_col = max(non_numeric_cols, key=lambda c: df[c].astype(str).str.len().mean())
            df["description"] = df[desc_col]
    if "description" not in df.columns:
        df["description"] = [f"Transaction {i+1}" for i in range(len(df))]

    # If date exists only as prefix in description, split it out.
    if "description" in df.columns and ("date" not in df.columns or df["date"].isna().all()):
        extracted_dates = []
        cleaned_desc = []
        today = date.today()
        for desc in df["description"].astype(str):
            m = re.match(r"(\d{1,2}/\d{1,2})(?:/\d{2,4})?\s+(.*)", desc)
            if m:
                month_day = m.group(1)
                rest = m.group(2).strip()
                try:
                    parsed = pd.to_datetime(month_day, format="%m/%d", errors="coerce")
                    parsed = parsed.replace(year=today.year)
                    if parsed.date() > today:
                        parsed = parsed - pd.DateOffset(years=1)
                    extracted_dates.append(parsed.date())
                    cleaned_desc.append(rest or desc)
                    continue
                except Exception:
                    pass
            cleaned_desc.append(desc)
            extracted_dates.append(None)
        if any(extracted_dates):
            df["description"] = cleaned_desc
            if "date" not in df.columns or df["date"].isna().all():
                df["date"] = extracted_dates
                df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    if "date" not in df.columns:
        today = date.today()
        df["date"] = [today for _ in range(len(df))]

    missing = [field for field in ["date", "description", "amount"] if field not in df.columns]
    if missing:
        raise HTTPException(
            status_code=400,
            detail={
                "message": f"File missing required columns: {', '.join(missing)}",
                "columns_seen": list(df.columns),
            },
        )

    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df["amount"] = df["amount"].apply(clean_amount)
    df = df.dropna(subset=["date", "amount", "description"])
    return df


def dataframe_to_transactions(
    df: pd.DataFrame, source_label: str, fallback_card: str
) -> List[Transaction]:
    df = normalize_columns(df)

    if "category" not in df.columns:
        df["category"] = df["description"].apply(categorize)
    else:
        df["category"] = df["category"].fillna(df["description"].apply(categorize))

    if "card_name" not in df.columns:
        df["card_name"] = fallback_card
    df["card_name"] = df["card_name"].fillna(fallback_card).replace("", fallback_card)

    transactions: List[Transaction] = []
    for _, row in df.iterrows():
        transactions.append(
            Transaction(
                date=row["date"],
                description=str(row["description"]).strip(),
                amount=float(row["amount"]),
                category=str(row["category"]).strip() or categorize(str(row["description"])),
                card_name=str(row["card_name"]),
                month=row["date"].month,
                year=row["date"].year,
                raw_source=source_label,
            )
        )
    return transactions


def parse_pdf_tables(content: bytes, filename: str) -> List[Tuple[pd.DataFrame, str]]:
    tables: List[Tuple[pd.DataFrame, str]] = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            extracted = page.extract_tables() or []
            for table in extracted:
                df = pd.DataFrame(table)
                df = df.dropna(how="all").dropna(axis=1, how="all")
                if df.empty:
                    continue
                header_candidates = df.iloc[0].astype(str).str.lower()
                if any(
                    keyword in " ".join(header_candidates)
                    for keyword in ["date", "description", "merchant", "amount", "category"]
                ):
                    df.columns = [str(col).strip() for col in df.iloc[0]]
                    df = df[1:]
                else:
                    df.columns = [f"col{idx}" for idx in range(len(df.columns))]
                tables.append((df, f"{filename}-p{page_num}"))
    if not tables:
        raise HTTPException(
            status_code=400,
            detail="No tables detected in the PDF. Try a statement with tabular transactions.",
        )
    return tables


def parse_upload(upload: UploadFile) -> List[Transaction]:
    filename = upload.filename or "upload"
    content = upload.file.read()
    upload.file.seek(0)
    ext = filename.lower()
    fallback_card = filename.rsplit(".", 1)[0]

    if ext.endswith(".pdf"):
        transactions: List[Transaction] = []
        for df, source_label in parse_pdf_tables(content, filename):
            transactions.extend(dataframe_to_transactions(df, source_label, fallback_card))
        return transactions

    try:
        if ext.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(content))
        elif ext.endswith(".xlsx"):
            df = pd.read_excel(io.BytesIO(content))
        else:
            raise HTTPException(
                status_code=400, detail="Unsupported file type. Use PDF, CSV, or XLSX."
            )
    except Exception as exc:  # pragma: no cover - informative error path
        raise HTTPException(status_code=400, detail=f"Could not parse file: {exc}") from exc
    return dataframe_to_transactions(df, filename, fallback_card)


def apply_filters(
    stmt,
    start_date: Optional[date],
    end_date: Optional[date],
    card: Optional[str],
    category: Optional[str],
    month: Optional[int],
    year: Optional[int],
):
    if start_date:
        stmt = stmt.where(Transaction.date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.date <= end_date)
    if card:
        stmt = stmt.where(Transaction.card_name == card)
    if category:
        stmt = stmt.where(Transaction.category == category)
    if month:
        stmt = stmt.where(Transaction.month == month)
    if year:
        stmt = stmt.where(Transaction.year == year)
    return stmt


def parse_question(question: str):
    q = question.lower()
    today = date.today()
    start_date = end_date = None
    category = None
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
    for name, num in month_map.items():
        if name in q:
            match = re.search(r"(20\d{2})", q)
            year_val = int(match.group(1)) if match else today.year
            start_date = date(year_val, num, 1)
            next_month = num + 1 if num < 12 else 1
            next_year = year_val if num < 12 else year_val + 1
            end_date = date(next_year, next_month, 1) - timedelta(days=1)
            break

    if "this month" in q:
        start_date = date(today.year, today.month, 1)
        end_date = today
    if "last month" in q:
        prev_month = today.month - 1 or 12
        prev_year = today.year if today.month > 1 else today.year - 1
        start_date = date(prev_year, prev_month, 1)
        end_date = date(today.year, today.month, 1) - timedelta(days=1)

    range_match = re.search(r"last (\d+) months?", q)
    if range_match:
        months = int(range_match.group(1))
        end_date = today
        start_date = (today.replace(day=1) - timedelta(days=months * 30)).replace(day=1)

    year_match = re.search(r"(20\d{2})", q)
    if year_match and not start_date:
        y = int(year_match.group(1))
        start_date = date(y, 1, 1)
        end_date = date(y, 12, 31)

    for cat in CATEGORY_KEYWORDS.keys():
        if cat.lower() in q:
            category = cat
            break

    intent = "total"
    if "highest" in q or "most" in q or "where did i spend more" in q:
        intent = "highest_category"

    return intent, start_date, end_date, category


@app.on_event("startup")
def on_startup():
    create_db()
    ensure_schema()


@app.get("/", response_class=HTMLResponse)
def serve_frontend():
    return FileResponse("static/index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/categories")
def list_categories():
    return sorted(set(list(CATEGORY_KEYWORDS.keys()) + ["Other"]))


def insert_transactions(transactions: List[Transaction]) -> Tuple[int, int, List[Transaction]]:
    if not transactions:
        return 0, 0, []
    with Session(engine) as session:
        card_names = {t.card_name for t in transactions if t.card_name}
        stmt = select(
            Transaction.date, Transaction.description, Transaction.amount, Transaction.card_name
        )
        if card_names:
            stmt = stmt.where(Transaction.card_name.in_(card_names))
        existing_rows = session.exec(stmt).all()
        existing_keys = {
            (row[0], str(row[1]).strip().lower(), round(float(row[2]), 2), (row[3] or "").lower())
            for row in existing_rows
        }

        inserted = 0
        duplicates = 0
        inserted_rows: List[Transaction] = []
        for tx in transactions:
            key = (
                tx.date,
                tx.description.strip().lower(),
                round(float(tx.amount), 2),
                (tx.card_name or "").lower(),
            )
            if key in existing_keys:
                duplicates += 1
                continue
            existing_keys.add(key)
            session.add(tx)
            session.flush()  # assign PK
            inserted += 1
            inserted_rows.append(tx)
        session.commit()
    return inserted, duplicates, inserted_rows


@app.post("/upload-statements")
async def upload_statements(files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="Upload at least one PDF/CSV/XLSX file.")

    all_transactions: List[Transaction] = []
    for upload in files:
        if not upload.filename:
            continue
        all_transactions.extend(parse_upload(upload))

    if not all_transactions:
        raise HTTPException(status_code=400, detail="No valid transactions found in the files.")

    inserted, duplicates, inserted_rows = insert_transactions(all_transactions)
    sample = [
        {
            "id": t.id,
            "date": t.date.isoformat(),
            "description": t.description,
            "amount": t.amount,
            "category": t.category,
            "card_name": t.card_name,
        }
        for t in inserted_rows[:5]
    ]
    return {
        "received": len(all_transactions),
        "inserted": inserted,
        "duplicates": duplicates,
        "preview": sample,
    }


@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    return await upload_statements([file])


@app.get("/transactions")
def list_transactions(
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    card: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
):
    stmt = select(Transaction)
    stmt = apply_filters(stmt, start_date, end_date, card, category, month, year)
    with Session(engine) as session:
        results = session.exec(stmt.order_by(Transaction.date.desc(), Transaction.id.desc())).all()
    return results


@app.patch("/transactions/{tx_id}/category")
def update_category(tx_id: int, category: str = Body(..., embed=True)):
    with Session(engine) as session:
        tx = session.get(Transaction, tx_id)
        if not tx:
            raise HTTPException(status_code=404, detail="Transaction not found.")
        tx.category = category
        session.add(tx)
        session.commit()
        session.refresh(tx)
        return {"id": tx.id, "category": tx.category}


@app.get("/summary/category")
@app.get("/summary/by-category")
def summary_by_category(
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    card: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
):
    stmt = select(Transaction.category, func.sum(Transaction.amount).label("total")).group_by(
        Transaction.category
    )
    stmt = apply_filters(stmt, start_date, end_date, card, category, month, year)
    with Session(engine) as session:
        rows = session.exec(stmt).all()
    return [{"category": row[0], "total": row[1]} for row in rows]


@app.get("/summary/month")
@app.get("/summary/by-month")
def summary_by_month(
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    card: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
):
    stmt = (
        select(Transaction.year, Transaction.month, func.sum(Transaction.amount).label("total"))
        .group_by(Transaction.year, Transaction.month)
        .order_by(Transaction.year, Transaction.month)
    )
    stmt = apply_filters(stmt, start_date, end_date, card, category, month, year)
    with Session(engine) as session:
        rows = session.exec(stmt).all()
    return [{"label": f"{row[0]}-{row[1]:02d}", "total": row[2]} for row in rows]


@app.get("/summary/merchants")
def top_merchants(
    start_date: Optional[date] = Query(None),
    end_date: Optional[date] = Query(None),
    card: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
    limit: int = Query(5, ge=1, le=50),
):
    stmt = (
        select(Transaction.description, func.sum(Transaction.amount).label("total"))
        .group_by(Transaction.description)
        .order_by(func.sum(Transaction.amount).desc())
        .limit(limit)
    )
    stmt = apply_filters(stmt, start_date, end_date, card, category, month, year)
    with Session(engine) as session:
        rows = session.exec(stmt).all()
    return [{"merchant": row[0], "total": row[1]} for row in rows]


@app.post("/qa")
async def qa(question: str = Body(..., embed=True)):
    intent, start_date, end_date, category = parse_question(question)
    filters = {
        "start_date": start_date.isoformat() if start_date else None,
        "end_date": end_date.isoformat() if end_date else None,
        "category": category,
    }

    if intent == "highest_category":
        data = summary_by_category(start_date, end_date, None, None, None, None)
        if not data:
            return {"answer": "No data found for that period.", "data": [], "filters": filters}
        top = sorted(data, key=lambda x: x["total"], reverse=True)[0]
        return {
            "answer": f"Highest spend category is {top['category']} at ${top['total']:.2f}.",
            "data": data,
            "filters": filters,
        }

    stmt = select(func.sum(Transaction.amount))
    stmt = apply_filters(stmt, start_date, end_date, None, category, None, None)
    with Session(engine) as session:
        total = session.exec(stmt).one()
    total_val = total if total else 0

    period = ""
    if start_date and end_date:
        period = f" from {start_date} to {end_date}"
    elif start_date:
        period = f" since {start_date}"

    if category:
        answer = f"Total spend for {category}{period}: ${total_val:.2f}."
    else:
        answer = f"Total spend{period}: ${total_val:.2f}."

    return {"answer": answer, "data": total_val, "filters": filters}
