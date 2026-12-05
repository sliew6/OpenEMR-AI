# Operational notes. No credentials and no TLS-bypass snippets belong in this file (SRS-MVP-SEC-006).
# 1. Copy .env.example to .env and fill it in (never commit .env).
# 2. Trust your OpenEMR CA by setting OPENEMR_CA_BUNDLE in .env, not by disabling certificate checks.
# 3. Start (dev):   python -m uvicorn main:create_app --factory --port 8080
# 4. Tests:         python -m pytest
# 5. Release gate:  python scripts/release_gate.py
