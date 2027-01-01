from fastapi import FastAPI

app = FastAPI(title="The Tenant Ledger Challenge")


@app.get("/health")
def health():
    return {"status": "ok"}
