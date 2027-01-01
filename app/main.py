from contextlib import asynccontextmanager
from datetime import date, datetime, time, timezone
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import SessionLocal, engine
from app.models import AuditEvent, Base, Client, EntryKind, Firm, LedgerEntry
from app.schemas import (
    BalanceOut,
    ClientCreate,
    ClientOut,
    CorrectRequest,
    FirmCreate,
    FirmOut,
    IngestRequest,
    IngestResult,
    IngestRow,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    yield

app = FastAPI(title="The Tenant Ledger Challenge", lifespan=lifespan)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_firm(
    x_firm_id: UUID = Header(...),
    db: Session = Depends(get_db),
) -> Firm:
    firm = db.query(Firm).filter(Firm.id == x_firm_id).first()
    if not firm:
        raise HTTPException(status_code=404, detail="Firm not found")
    return firm


def get_client(db: Session, firm_id: UUID, opaque_ref: str) -> Client:
    client = (
        db.query(Client)
        .filter(Client.firm_id == firm_id, Client.opaque_ref == opaque_ref)
        .first()
    )
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


def get_or_create_client(db: Session, firm_id: UUID, opaque_ref: str) -> Client:
    client = (
        db.query(Client)
        .filter(Client.firm_id == firm_id, Client.opaque_ref == opaque_ref)
        .first()
    )
    if client:
        return client
    client = Client(firm_id=firm_id, opaque_ref=opaque_ref)
    db.add(client)
    db.flush()
    return client


def entry_effect(entry: LedgerEntry) -> tuple[int, int, int]:
    multiplier = -1 if entry.reversal_of_id else 1
    if entry.kind == EntryKind.deposit:
        return multiplier * entry.amount_cents, 0, 0
    if entry.kind == EntryKind.withdrawal:
        return 0, multiplier * entry.amount_cents, 0
    if entry.kind == EntryKind.fee:
        return 0, 0, multiplier * entry.amount_cents
    return 0, 0, 0


def audit(db: Session, firm_id: UUID, actor: str, action: str, entity_id: UUID, details: str):
    db.add(
        AuditEvent(
            firm_id=firm_id,
            actor=actor,
            action=action,
            entity_id=entity_id,
            details=details,
        )
    )


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/firms", response_model=FirmOut, status_code=status.HTTP_201_CREATED)
def create_firm(payload: FirmCreate, db: Session = Depends(get_db)):
    firm = Firm(name=payload.name)
    db.add(firm)
    db.commit()
    db.refresh(firm)
    return firm


@app.post(
    "/clients",
    response_model=ClientOut,
    status_code=status.HTTP_201_CREATED,
)
def create_client(
    payload: ClientCreate,
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
):
    existing = (
        db.query(Client)
        .filter(Client.firm_id == firm.id, Client.opaque_ref == payload.opaque_ref)
        .first()
    )
    if existing:
        raise HTTPException(status_code=409, detail="Opaque client reference already exists")
    client = Client(firm_id=firm.id, opaque_ref=payload.opaque_ref)
    db.add(client)
    db.commit()
    db.refresh(client)
    return client


@app.post("/transactions", response_model=IngestResult)
def ingest_transactions(
    payload: IngestRequest,
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
    x_actor: str = Header(default="api"),
):
    accepted = []
    rejected = []

    for index, raw in enumerate(payload.rows):
        try:
            row = IngestRow.model_validate(raw)
        except Exception as exc:
            rejected.append({"index": index, "error": str(exc)})
            continue

        client = get_or_create_client(db, firm.id, row.client_ref)
        counterparty = None
        if row.counterparty_ref:
            counterparty = get_or_create_client(db, firm.id, row.counterparty_ref)

        existing = None
        if row.external_id:
            existing = (
                db.query(LedgerEntry)
                .filter(
                    LedgerEntry.firm_id == firm.id,
                    LedgerEntry.external_id == row.external_id,
                )
                .first()
            )
        if existing:
            db.rollback()
            rejected.append(
                {
                    "index": index,
                    "error": "duplicate external_id",
                    "external_id": row.external_id,
                }
            )
            continue

        entry = LedgerEntry(
            firm_id=firm.id,
            client_id=client.id,
            counterparty_client_id=counterparty.id if counterparty else None,
            kind=EntryKind(row.kind),
            amount_cents=row.amount_cents,
            external_id=row.external_id,
            occurred_at=row.occurred_at,
        )
        db.add(entry)
        try:
            db.flush()
            audit(
                db,
                firm.id,
                x_actor,
                "transaction_ingested",
                entry.id,
                f"{row.kind} {row.amount_cents}",
            )
            db.commit()
            accepted.append(
                {
                    "index": index,
                    "id": str(entry.id),
                    "external_id": row.external_id,
                }
            )
        except IntegrityError:
            db.rollback()
            rejected.append(
                {
                    "index": index,
                    "error": "duplicate external_id",
                    "external_id": row.external_id,
                }
            )

    return {"accepted": accepted, "rejected": rejected}


@app.get("/balances/{client_ref}", response_model=BalanceOut)
def get_balance(
    client_ref: str,
    as_of: date = Query(...),
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
):
    client = get_client(db, firm.id, client_ref)
    end = datetime.combine(as_of, time.max, tzinfo=timezone.utc)
    entries = (
        db.query(LedgerEntry)
        .filter(
            LedgerEntry.firm_id == firm.id,
            LedgerEntry.occurred_at <= end,
            or_(
                LedgerEntry.client_id == client.id,
                LedgerEntry.counterparty_client_id == client.id,
            ),
        )
        .all()
    )

    balance = 0
    for entry in entries:
        multiplier = -1 if entry.reversal_of_id else 1
        if entry.kind == EntryKind.deposit and entry.client_id == client.id:
            balance += multiplier * entry.amount_cents
        elif entry.kind == EntryKind.withdrawal and entry.client_id == client.id:
            balance -= multiplier * entry.amount_cents
        elif entry.kind == EntryKind.fee and entry.client_id == client.id:
            balance -= multiplier * entry.amount_cents
        elif entry.kind == EntryKind.transfer:
            if entry.client_id == client.id:
                balance -= multiplier * entry.amount_cents
            elif entry.counterparty_client_id == client.id:
                balance += multiplier * entry.amount_cents

    return BalanceOut(
        firm_id=firm.id,
        client_ref=client_ref,
        as_of=as_of,
        balance_cents=balance,
    )


@app.get("/summary/monthly")
def monthly_summary(
    month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
):
    year, month_number = (int(part) for part in month.split("-"))
    start = datetime(year, month_number, 1, tzinfo=timezone.utc)
    if month_number == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month_number + 1, 1, tzinfo=timezone.utc)

    entries = (
        db.query(LedgerEntry)
        .filter(
            LedgerEntry.firm_id == firm.id,
            LedgerEntry.occurred_at >= start,
            LedgerEntry.occurred_at < end,
        )
        .all()
    )
    inflows = outflows = fees = 0
    for entry in entries:
        inflow, outflow, fee = entry_effect(entry)
        inflows += inflow
        outflows += outflow
        fees += fee

    return {
        "firm_id": str(firm.id),
        "month": month,
        "inflows_cents": inflows,
        "outflows_cents": outflows,
        "fees_cents": fees,
        "net_change_cents": inflows - outflows - fees,
    }


@app.post("/transactions/{entry_id}/correct")
def correct_transaction(
    entry_id: UUID,
    payload: CorrectRequest,
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
    x_actor: str = Header(default="api"),
):
    original = (
        db.query(LedgerEntry)
        .filter(LedgerEntry.id == entry_id, LedgerEntry.firm_id == firm.id)
        .first()
    )
    if not original:
        raise HTTPException(status_code=404, detail="Transaction not found")

    reversal = LedgerEntry(
        firm_id=firm.id,
        client_id=original.client_id,
        counterparty_client_id=original.counterparty_client_id,
        kind=original.kind,
        amount_cents=original.amount_cents,
        occurred_at=payload.occurred_at,
        reversal_of_id=original.id,
    )
    client = get_or_create_client(db, firm.id, payload.client_ref)
    counterparty = None
    if payload.counterparty_ref:
        counterparty = get_or_create_client(db, firm.id, payload.counterparty_ref)

    correction = LedgerEntry(
        firm_id=firm.id,
        client_id=client.id,
        counterparty_client_id=counterparty.id if counterparty else None,
        kind=EntryKind(payload.kind),
        amount_cents=payload.amount_cents,
        external_id=payload.external_id,
        occurred_at=payload.occurred_at,
        correction_of_id=original.id,
    )
    db.add_all([reversal, correction])
    db.flush()
    audit(db, firm.id, x_actor, "transaction_corrected", original.id, str(entry_id))
    db.commit()
    return {
        "original_id": str(original.id),
        "reversal_id": str(reversal.id),
        "correction_id": str(correction.id),
    }


@app.get("/audit")
def audit_trail(
    firm: Firm = Depends(get_firm),
    db: Session = Depends(get_db),
):
    events = (
        db.query(AuditEvent)
        .filter(AuditEvent.firm_id == firm.id)
        .order_by(AuditEvent.created_at.desc())
        .all()
    )
    return [
        {
            "id": str(event.id),
            "actor": event.actor,
            "action": event.action,
            "entity_id": str(event.entity_id),
            "details": event.details,
            "created_at": event.created_at.isoformat(),
        }
        for event in events
    ]
