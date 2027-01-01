from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import engine
from app.models import Base


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    yield

app = FastAPI(title="The Tenant Ledger Challenge", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}
