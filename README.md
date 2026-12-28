# Viora Bills — Billing, Invoicing & Payments Management System

A full-stack, GST-compliant billing, customer ordering, invoicing, and payment settlement management system built with **FastAPI**, **MongoDB (Replica Set ACID Transactions)**, and **React 19 (Vite)**.

---

## Key Features

- **GST-Compliant Invoicing & Precision Financials**
  - Automated **CGST / SGST** (intra-state) and **IGST** (inter-state) calculations using Python `Decimal` and `ROUND_HALF_UP` (`backend/money.py`).
  - Official **15-character GSTIN Mod-36 checksum validation** (`backend/core/gst.py`).
  - Support for **fractional invoice quantities** up to 3 decimal places.
  - Sequential invoice numbering and ReportLab PDF generation with embedded Unicode font support for the Indian Rupee symbol (`₹`).
- **Payment Settlement & Concurrency Safety**
  - Multi-channel payment tracking: **Cash, Cheque, UPI (dynamic QR + reference verification), and Card / Razorpay**.
  - **MongoDB Multi-Document ACID Transactions** (`backend/core/database.py`) paired with database-backed fenced invoice locks and payment idempotency (`Idempotency-Key` + `payment_idempotency` collection).
  - **Cheque Overpayment & Clearing Protection**: Pending cheque commitments are included in available-balance checks at creation and revalidated atomically at clearance.
  - **Razorpay Integration**: Automatic `rzp_test_` / `rzp_live_` mode detection, HMAC-SHA256 payment & webhook signature verification, and durable webhook lifecycle tracking (`PROCESSING` / `COMPLETED` / `FAILED`) in `webhook_events`.
- **Role-Based Access Control (RBAC) & Security**
  - **Admin**: Executive revenue analytics (`Total Revenue (Invoiced)` reconciled against invoice totals), audit trail logs, email delivery logs, user/staff management, and business profile configuration.
  - **Staff**: Daily billing, invoice dispatch, order review/approvals, and multi-channel payment reconciliation.
  - **Customer Portal**: Self-service product catalogue, shopping cart with live GST preview, order checkout, invoice history, payment receipts, and profile management.
  - **Security Hardening**: Argon2id password hashing, mandatory strong `JWT_SECRET_KEY` (minimum 32 characters, no hardcoded fallback), `ALLOW_DEV_OTP_PREVIEW=false` default, user-specific notification isolation with IDOR protection, and zero `password_hash` exposure.
- **Automated Email & OTP Workflows**
  - Gmail SMTP integration for OTP verification, customer invitations, password resets, and automated invoice/receipt email delivery with retryable delivery logs.

---

## Tech Stack

- **Backend**: Python 3.11+, FastAPI, Uvicorn, PyMongo (Replica Set Transactions), Pydantic v2, Argon2 (`argon2-cffi`), PyJWT, ReportLab, Pillow, `qrcode`.
- **Frontend**: React 19, Vite 8, React Router v7, Modern CSS with light/dark themes, `qrcode`.
- **Database**: MongoDB 9.0+ (Local single-node Replica Set `rs0` for development; MongoDB Atlas or multi-node Replica Set for production).

---

## Quick Start Guide

### Option 1: Desktop Launcher (Windows)

```powershell
python launcher.py
```

This checks the local `MongoDB` Windows service, starts FastAPI on `http://127.0.0.1:8000`, launches Vite on `http://localhost:5173`, and opens the browser.

> **Note:** Before first launch, configure `backend/.env` from `backend/.env.example` with a valid 32+ character `JWT_SECRET_KEY`.

---

### Option 2: Manual Development Setup

#### 1. Prerequisites
- [Python 3.11+](https://www.python.org/downloads/)
- [Node.js 18+](https://nodejs.org/)
- [MongoDB Community Server](https://www.mongodb.com/try/download/community) running locally as Replica Set `rs0` on port `27017` (see setup below)

#### 2. Backend Setup
```powershell
cd backend

# Create and activate a virtual environment (recommended)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install Python dependencies
pip install -r requirements.txt

# Copy environment template and configure secrets
Copy-Item .env.example .env
# Generate a strong JWT_SECRET_KEY:
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Update `backend/.env` with your generated `JWT_SECRET_KEY`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, and optional SMTP / Razorpay test credentials, then start the API server:

```powershell
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Interactive OpenAPI docs are served at `http://127.0.0.1:8000/docs`, and health status is available at `GET http://127.0.0.1:8000/health`.

#### 3. Frontend Setup
In a new terminal:

```powershell
cd frontend

# Optional: copy frontend environment template if targeting a non-default API URL
Copy-Item .env.example .env

# Install dependencies
npm install

# Start Vite development server
npm run dev
```

The web app runs at `http://localhost:5173`.

---

## MongoDB Replica Set Setup (Required for ACID Transactions)

Viora Bills executes critical payment creation, cheque clearing, invoice recalculation, and webhook writes inside MongoDB multi-document ACID transactions (`backend/core/database.py`).

### Local Single-Node Replica Set (Windows PowerShell as Administrator)
1. Back up `C:\Program Files\MongoDB\Server\9.0\bin\mongod.cfg`:
   ```powershell
   Copy-Item "C:\Program Files\MongoDB\Server\9.0\bin\mongod.cfg" "C:\Program Files\MongoDB\Server\9.0\bin\mongod.cfg.bak"
   ```
2. Add the `replication:` section in `mongod.cfg`:
   ```yaml
   replication:
     replSetName: "rs0"
   ```
3. Restart the MongoDB service and initialize the replica set (only if not already initialized):
   ```powershell
   Restart-Service MongoDB
   mongosh --eval "rs.initiate({_id: 'rs0', members: [{_id: 0, host: '127.0.0.1:27017'}]})"
   ```
4. Ensure `backend/.env` uses:
   ```env
   MONGODB_URL=mongodb://127.0.0.1:27017/?replicaSet=rs0
   ```
5. Verify via `GET http://127.0.0.1:8000/health` that `"replica_set": "rs0"` and `"transactions_supported": true`.

### Production & Staging Requirement
Staging and production deployments **must** use **MongoDB Atlas** or a **multi-node MongoDB Replica Set** (never standalone MongoDB). See `backend/.env.staging.example` for production-hardened defaults.

---

## Environment Configuration

| File | Purpose | Committed to Git? |
|---|---|---|
| `backend/.env.example` | Backend environment template (local & general) | Yes |
| `backend/.env.staging.example` | Staging / production hardened template | Yes |
| `backend/.env` | Actual local secrets (JWT, SMTP, Razorpay) | **No** (`.gitignore`) |
| `frontend/.env.example` | Frontend API URL template (`VITE_API_BASE_URL`) | Yes |
| `frontend/.env` | Local frontend overrides | **No** (`.gitignore`) |

---

## Running Automated Tests & Quality Checks

### Backend Automated Tests (Always Use an Isolated Test Database)
Never run the test suite against a populated production/development `viora_bills` database. Always point `MONGODB_DB_NAME` to an isolated test database:

```powershell
$env:MONGODB_DB_NAME="viora_bills_pytest_isolated"
.\backend\.venv\Scripts\python.exe -m pytest tests/
```

The test suite covers end-to-end flows, Phase 1 financial integrity (Decimal/ROUND_HALF_UP, fractional quantities, cheque overpayment & clearing, idempotency, concurrency), RBAC, notification isolation, GSTIN mod-36 checksums, Razorpay test/live mode & webhook durability, PDF Rupee rendering, and MongoDB replica-set transactions.

### Frontend Lint & Production Build
```powershell
cd frontend
npm run lint
npm run build
```

---

## Project Structure

```text
Viora-Bills/
├── backend/
│   ├── core/
│   │   ├── database.py           # MongoDB replica-set client & ACID transaction runner
│   │   └── gst.py                # Official 15-char GSTIN Mod-36 checksum validator
│   ├── routers/
│   │   └── health.py             # /health endpoint (DB, replica set & transaction telemetry)
│   ├── main.py                   # FastAPI application, auth, billing, payments, webhooks & PDFs
│   ├── money.py                  # Decimal monetary arithmetic & ROUND_HALF_UP helpers
│   ├── requirements.txt          # Backend Python dependencies
│   ├── .env.example              # Backend environment template
│   ├── .env.staging.example      # Staging/production environment template
│   └── uploads/                  # Runtime uploads (products/ excluded from Git)
├── frontend/
│   ├── public/
│   │   └── viora-bills-logo.png  # Official VIORA BILLS branding asset
│   ├── src/
│   │   ├── components/           # Shared UI, invoice/receipt modals, layout header & sidebar
│   │   ├── context/              # AuthContext session management
│   │   ├── hooks/                # useAuth, useDebounce
│   │   ├── layouts/              # Admin, Staff, and App layouts
│   │   ├── pages/                # Role dashboards, billing, payments, orders, catalogue, settings
│   │   ├── routes/               # Protected & role-based routes
│   │   ├── services/             # API client facade
│   │   └── utils/                # Constants and formatters
│   ├── .env.example              # Frontend environment template
│   ├── package.json              # Node dependencies & scripts
│   └── vite.config.js            # Vite build configuration
├── tests/                        # Automated pytest suite (24 test modules)
├── launcher.py                   # Local Windows desktop launcher script
├── .gitignore                    # Secret, build, venv & runtime upload exclusions
└── README.md                     # Project documentation
```

---

## Security & Deployment Notes

- Never commit `.env` files, real API keys, Gmail App Passwords, Razorpay secrets, or database credentials.
- Set `ENVIRONMENT=production`, `ALLOW_DEV_OTP_PREVIEW=false`, and `SEED_DEMO_USERS=false` in staging/production.
- Keep Razorpay in test mode (`rzp_test_*`) on staging until final sign-off for live credentials (`rzp_live_*`).
- Rotate any credentials immediately if accidentally exposed.

---

## License

Proprietary and confidential. Developed for **Viora Bills**.
