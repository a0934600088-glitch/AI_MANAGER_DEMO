"""Super-admin finance ledger backed by PostgreSQL.

Amounts are stored as NUMERIC and never mixed across currencies. Every write
creates an immutable audit entry containing before/after snapshots.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal
from threading import Lock
from typing import Any

from . import analytics

_READY = False
_LOCK = Lock()
_CURRENCIES = {"UAH", "USD", "EUR"}


def ensure_schema() -> None:
    global _READY
    if _READY:
        return
    with _LOCK:
        if _READY:
            return
        with analytics._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_manager_finance_transactions (
                    id BIGSERIAL PRIMARY KEY,
                    kind TEXT NOT NULL CHECK (kind IN ('income','expense')),
                    category TEXT NOT NULL,
                    amount NUMERIC(18,2) NOT NULL CHECK (amount > 0),
                    currency CHAR(3) NOT NULL CHECK (currency IN ('UAH','USD','EUR')),
                    occurred_on DATE NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    counterparty TEXT NOT NULL DEFAULT '',
                    payment_method TEXT NOT NULL DEFAULT '',
                    is_recurring BOOLEAN NOT NULL DEFAULT FALSE,
                    recurrence TEXT NOT NULL DEFAULT 'none'
                      CHECK (recurrence IN ('none','monthly','annually')),
                    created_by BIGINT REFERENCES ai_manager_users(id),
                    updated_by BIGINT REFERENCES ai_manager_users(id),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS ix_finance_date ON ai_manager_finance_transactions (occurred_on DESC, id DESC)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_manager_finance_audit (
                    id BIGSERIAL PRIMARY KEY,
                    transaction_id BIGINT NOT NULL,
                    action TEXT NOT NULL CHECK (action IN ('created','updated','deleted')),
                    actor_id BIGINT REFERENCES ai_manager_users(id),
                    before_data JSONB,
                    after_data JSONB,
                    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS ix_finance_audit_time ON ai_manager_finance_audit (occurred_at DESC)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_manager_finance_budgets (
                    id BIGSERIAL PRIMARY KEY,
                    month DATE NOT NULL,
                    category TEXT NOT NULL,
                    amount NUMERIC(18,2) NOT NULL CHECK (amount > 0),
                    currency CHAR(3) NOT NULL CHECK (currency IN ('UAH','USD','EUR')),
                    updated_by BIGINT REFERENCES ai_manager_users(id),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(month, category, currency)
                )
            """)
        _READY = True


def _validate(kind: str, category: str, amount: Decimal, currency: str,
              occurred_on: date, description: str, counterparty: str,
              payment_method: str, recurrence: str) -> None:
    if kind not in {"income", "expense"}:
        raise ValueError("Тип операции должен быть income или expense")
    if not category or len(category) > 80:
        raise ValueError("Категория обязательна и не должна превышать 80 символов")
    if not amount.is_finite() or amount <= 0 or amount > Decimal("9999999999999999.99"):
        raise ValueError("Сумма должна быть больше нуля и не превышать допустимый предел")
    if currency not in _CURRENCIES:
        raise ValueError("Поддерживаются только UAH, USD и EUR")
    if not isinstance(occurred_on, date):
        raise ValueError("Укажите корректную дату операции")
    if len(description) > 500 or len(counterparty) > 160 or len(payment_method) > 80:
        raise ValueError("Превышена допустимая длина текстового поля")
    if recurrence not in {"none", "monthly", "annually"}:
        raise ValueError("Недопустимая периодичность")


def _row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: (value.isoformat() if isinstance(value, (date, datetime)) else
                  str(value) if isinstance(value, Decimal) else value)
            for key, value in row.items()}


def list_transactions(start: date | None = None, end: date | None = None,
                      kind: str | None = None, category: str | None = None,
                      limit: int = 500) -> list[dict[str, Any]]:
    ensure_schema()
    if kind not in (None, "income", "expense"):
        raise ValueError("Недопустимый тип операции")
    limit = max(1, min(int(limit), 1000))
    with analytics._connect() as conn:
        rows = conn.execute("""
            SELECT id,kind,category,amount,currency,occurred_on,description,
                   counterparty,payment_method,is_recurring,recurrence,
                   created_by,updated_by,created_at,updated_at
            FROM ai_manager_finance_transactions
            WHERE (%s::date IS NULL OR occurred_on >= %s)
              AND (%s::date IS NULL OR occurred_on <= %s)
              AND (%s::text IS NULL OR kind=%s)
              AND (%s::text IS NULL OR category=%s)
            ORDER BY occurred_on DESC,id DESC LIMIT %s
        """, (start,start,end,end,kind,kind,category,category,limit)).fetchall()
    return [_row(row) for row in rows]


def summary(start: date | None = None, end: date | None = None) -> dict[str, Any]:
    ensure_schema()
    with analytics._connect() as conn:
        rows = conn.execute("""
            SELECT currency,
              COALESCE(SUM(amount) FILTER (WHERE kind='income'),0) AS income,
              COALESCE(SUM(amount) FILTER (WHERE kind='expense'),0) AS expenses,
              COUNT(*) AS operations
            FROM ai_manager_finance_transactions
            WHERE (%s::date IS NULL OR occurred_on >= %s)
              AND (%s::date IS NULL OR occurred_on <= %s)
            GROUP BY currency ORDER BY currency
        """, (start,start,end,end)).fetchall()
        categories = conn.execute("""
            SELECT kind,category,currency,SUM(amount) AS total,COUNT(*) AS operations
            FROM ai_manager_finance_transactions
            WHERE (%s::date IS NULL OR occurred_on >= %s)
              AND (%s::date IS NULL OR occurred_on <= %s)
            GROUP BY kind,category,currency ORDER BY kind,category,currency
        """, (start,start,end,end)).fetchall()
    totals = []
    for row in rows:
        item = _row(row)
        item["net"] = str(Decimal(item["income"]) - Decimal(item["expenses"]))
        totals.append(item)
    return {"totals_by_currency": totals, "by_category": [_row(row) for row in categories],
            "start": start.isoformat() if start else None, "end": end.isoformat() if end else None}


def create_transaction(data: dict[str, Any], actor_id: int) -> dict[str, Any]:
    ensure_schema()
    _validate(**data)
    with analytics._connect() as conn:
        row = conn.execute("""
            INSERT INTO ai_manager_finance_transactions
              (kind,category,amount,currency,occurred_on,description,counterparty,
               payment_method,is_recurring,recurrence,created_by,updated_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING *
        """, (data["kind"],data["category"],data["amount"],data["currency"],data["occurred_on"],
              data["description"],data["counterparty"],data["payment_method"],
              data["is_recurring"],data["recurrence"],actor_id,actor_id)).fetchone()
        conn.execute("""
            INSERT INTO ai_manager_finance_audit(transaction_id,action,actor_id,after_data)
            VALUES (%s,'created',%s,%s::jsonb)
        """, (row["id"],actor_id,io.StringIO().getvalue() or __import__("json").dumps(_row(row))))
    return _row(row)


def update_transaction(transaction_id: int, data: dict[str, Any], actor_id: int) -> dict[str, Any]:
    ensure_schema()
    _validate(**data)
    import json
    with analytics._connect() as conn:
        before = conn.execute("SELECT * FROM ai_manager_finance_transactions WHERE id=%s FOR UPDATE",
                              (transaction_id,)).fetchone()
        if not before:
            raise LookupError("Операция не найдена")
        row = conn.execute("""
            UPDATE ai_manager_finance_transactions SET
              kind=%s,category=%s,amount=%s,currency=%s,occurred_on=%s,
              description=%s,counterparty=%s,payment_method=%s,
              is_recurring=%s,recurrence=%s,updated_by=%s,updated_at=NOW()
            WHERE id=%s RETURNING *
        """, (data["kind"],data["category"],data["amount"],data["currency"],data["occurred_on"],
              data["description"],data["counterparty"],data["payment_method"],
              data["is_recurring"],data["recurrence"],actor_id,transaction_id)).fetchone()
        conn.execute("""
            INSERT INTO ai_manager_finance_audit(transaction_id,action,actor_id,before_data,after_data)
            VALUES (%s,'updated',%s,%s::jsonb,%s::jsonb)
        """, (transaction_id,actor_id,json.dumps(_row(before)),json.dumps(_row(row))))
    return _row(row)


def delete_transaction(transaction_id: int, actor_id: int) -> None:
    ensure_schema()
    import json
    with analytics._connect() as conn:
        row = conn.execute("SELECT * FROM ai_manager_finance_transactions WHERE id=%s FOR UPDATE",
                           (transaction_id,)).fetchone()
        if not row:
            raise LookupError("Операция не найдена")
        conn.execute("""
            INSERT INTO ai_manager_finance_audit(transaction_id,action,actor_id,before_data)
            VALUES (%s,'deleted',%s,%s::jsonb)
        """, (transaction_id,actor_id,json.dumps(_row(row))))
        conn.execute("DELETE FROM ai_manager_finance_transactions WHERE id=%s", (transaction_id,))


def audit_history(limit: int = 300) -> list[dict[str, Any]]:
    ensure_schema()
    with analytics._connect() as conn:
        rows = conn.execute("""
            SELECT id,transaction_id,action,actor_id,before_data,after_data,occurred_at
            FROM ai_manager_finance_audit ORDER BY occurred_at DESC,id DESC LIMIT %s
        """, (max(1,min(int(limit),1000)),)).fetchall()
    return [_row(row) for row in rows]


def list_budgets(month: date | None = None) -> list[dict[str, Any]]:
    ensure_schema()
    with analytics._connect() as conn:
        rows = conn.execute("""
            SELECT id,month,category,amount,currency,updated_by,updated_at
            FROM ai_manager_finance_budgets
            WHERE (%s::date IS NULL OR month=%s)
            ORDER BY month DESC,category,currency
        """, (month,month)).fetchall()
    return [_row(row) for row in rows]


def upsert_budget(month: date, category: str, amount: Decimal, currency: str, actor_id: int) -> dict[str, Any]:
    ensure_schema()
    if month.day != 1 or not category or len(category) > 80:
        raise ValueError("Для бюджета укажите первый день месяца и категорию")
    if not amount.is_finite() or amount <= 0 or amount > Decimal("9999999999999999.99"):
        raise ValueError("Сумма бюджета должна быть больше нуля")
    if currency not in _CURRENCIES:
        raise ValueError("Поддерживаются только UAH, USD и EUR")
    with analytics._connect() as conn:
        row = conn.execute("""
            INSERT INTO ai_manager_finance_budgets(month,category,amount,currency,updated_by)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT(month,category,currency) DO UPDATE SET
              amount=EXCLUDED.amount,updated_by=EXCLUDED.updated_by,updated_at=NOW()
            RETURNING *
        """, (month,category,amount,currency,actor_id)).fetchone()
    return _row(row)


def export_csv(start: date | None = None, end: date | None = None) -> str:
    rows = list_transactions(start=start,end=end,limit=1000)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID","Тип","Категория","Сумма","Валюта","Дата","Описание","Контрагент","Способ оплаты","Регулярный","Периодичность"])
    for row in rows:
        writer.writerow([row["id"],row["kind"],row["category"],row["amount"],row["currency"],
                         row["occurred_on"],row["description"],row["counterparty"],
                         row["payment_method"],row["is_recurring"],row["recurrence"]])
    return output.getvalue()
