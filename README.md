# Tenant Ledger
1. Start PostgreSQL: `docker compose up -d db`
2. Install: `pip install -e ".[test]"`
3. Run API: `uvicorn app.main:app --reload`
4. Test: `pytest -q`
5. Use `X-Firm-ID` and a firm UUID on tenant endpoints.
