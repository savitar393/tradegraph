<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="src/tradegraph/api/brand/tradegraph-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="src/tradegraph/api/brand/tradegraph-light.png">
    <img alt="TradeGraph" src="src/tradegraph/api/brand/tradegraph-light.png" width="480">
  </picture>
</div>

<br/>

[![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Java](https://img.shields.io/badge/java-21_LTS-ED8B00?logo=openjdk&logoColor=white)](semantic/pom.xml)
[![Reasoning](https://img.shields.io/badge/engine-OWL_2_DL_%7C_HermiT_%7C_SWRL_%7C_SHACL-0F766E)](docs/engine-profile.md)
[![Knowledge Base](https://img.shields.io/badge/KB-v0.17.0_(34%2C758_triples)-1E3A5F)](knowledge/tradegraph.ttl)
[![TradeGraph CI/CD](https://github.com/savitar393/tradegraph/actions/workflows/tradegraph.yml/badge.svg)](https://github.com/savitar393/tradegraph/actions/workflows/tradegraph.yml)
[![Live Workbench](https://img.shields.io/badge/live-rafah--dev.org-0F4C5C)](https://rafah-dev.org)

| **`Live Workbench`** | **`API Reference`** | **`Documentation`** | **`Container Image`** |
| :--- | :--- | :--- | :--- |
| [![Open App](https://img.shields.io/badge/app-rafah--dev.org-0F766E)](https://rafah-dev.org) | [![OpenAPI](https://img.shields.io/badge/openapi-%2Fdocs-009688)](https://rafah-dev.org/docs) | [![Engine Profile](https://img.shields.io/badge/docs-engine_profile-1E3A5F)](docs/engine-profile.md) | [![GHCR](https://img.shields.io/badge/ghcr.io-tradegraph-24292F?logo=github)](https://github.com/savitar393/tradegraph/pkgs/container/tradegraph) |

**TradeGraph** is an Indonesian cross-border trade compliance and tariff optimization engine built on a deterministic semantic stack (**OWL 2 DL**, **HermiT**, **SWRL/Drools**, and **SHACL**). It evaluates import and export shipments against official Indonesian customs and trade regulations (BTKI 2022, PMK, Permendag, and PerBPOM) and traces every compliance decision back to its authoritative legal citation and effective date.

Rather than relying on hardcoded business conditionals or probabilistic language models, TradeGraph stores tariff schedules, Lartas restrictions, Rules of Origin (RoO), export duties, and customs regime rules declaratively in a canonical Turtle knowledge base (`knowledge/tradegraph.ttl`).

---

## Key Capabilities

| Area | What TradeGraph Solves |
| :--- | :--- |
| **HS8 Classification (BTKI 2022)** | Narrow down candidate 8-digit HS codes from commodity facets and product descriptions. |
| **Lartas & Prohibition Screening** | Detect import/export bans and required permits from Kemendag and BPOM, separating **Border** vs **Post-Border** enforcement points. |
| **Incoterms & PDRI Valuation** | Convert **FOB**, **CFR (CNF)**, and **CIF** values (including optional 0.5% PMK 144/2022 standard insurance) and calculate Import Duty (BM), PPN, and PPh Pasal 22 (API vs Non-API). |
| **Multi-FTA & Rules of Origin (RoO)** | Compare MFN rates against 6 active FTA schemes (**ATIGA**, **RCEP**, **IJEPA**, **IKCEPA**, **ACFTA**, **IA-CEPA**) with WO, RVC, CTC (CC/CTH/CTSH), De Minimis, Cumulation, and RCEP Differential Tariff (DV20) checks. |
| **Export Compliance & Bea Keluar** | Evaluate PEB requirements, progressive **Bea Keluar** rates by effective date, direct consignment / transit rules (**Back-to-Back CO**, Third-Party Invoicing), and outbound e-SKA selection. |
| **Customs Regimes & COO Roles** | Clarify COO/SKA ownership (foreign exporter for imports vs Indonesian e-SKA for exports) and compare customs regimes (**PIB**, **KITE**, **Kawasan Berikat**, **Impor Sementara**). |
| **Evidence Audit & Document Prep** | Audit missing, expired, or conflicting trade documents, generate operational checklists, and assemble pre-submission document drafts (single file or bundle). |
| **Batch Screening & What-If Diff** | Screen multi-SKU CSV/Excel manifests for import or export compliance, and run temporal regulatory diffs between two dates. |

---

## Architecture

TradeGraph uses a hybrid reasoning architecture to balance logical rigor with fast execution:

```mermaid
flowchart LR
    UI["Web Workbench / CLI / REST API"] --> API["FastAPI & Python Services"]
    KB["Canonical KB<br/>knowledge/tradegraph.ttl"] --> Slicer["Graph Slicer &<br/>Temporal Filter"]
    API --> Slicer
    Slicer --> SHACL["pySHACL<br/>Schema Validation"]
    SHACL --> Java["Java 21 Semantic Engine<br/>OWLAPI + HermiT + SWRL/Drools"]
    Java --> Calc["Python Numerical Layer<br/>PDRI, RVC, Bea Keluar & Ranking"]
    Calc --> API
    API --> Store["SQLite Cases /<br/>Apache Jena Fuseki"]
```

* **Symbolic reasoning (Java 21):** OWLAPI 4.5.29, HermiT 1.4.3.456, and SWRLAPI 2.1.3 / Drools 7.74.1 verify OWL 2 DL consistency, classify shipment and document states, and fire decidable SWRL rules over named individuals.
* **Graph slicing and numerical computation (Python 3.12):** Extracts only the subgraph relevant to the target HS code, partner country, and shipment date (`as_of_date`) before invoking HermiT, then runs exact `Decimal` calculations for PDRI, RVC, Bea Keluar, and Multi-FTA ranking.
* **Persistence and auditability:** Supports immutable case snapshots and user workspaces in SQLite, plus optional RDF persistence in Apache Jena Fuseki (TDB2).

See [docs/engine-profile.md](docs/engine-profile.md) for the complete compatibility profile, SWRL built-in allowlist, and HermiT-to-Drools handoff contract.

---

## Knowledge Base

The single authoritative ontology and regulatory dataset lives in [knowledge/tradegraph.ttl](knowledge/tradegraph.ttl) (`v0.17.0`, profile `tradegraph-jdk21-owl2dl-swrl-comparisons-v1`).

| Metric | Verified Count |
| :--- | ---: |
| RDF Triples | `34,758` |
| OWL Classes | `118` |
| Object Properties | `174` |
| Datatype Properties | `147` |
| Decidable SWRL Rules | `15` |
| HSCode Individuals (BTKI 2022) | `223` |
| Active FTA Schemes | `6` (`ACFTA`, `ATIGA`, `IA-CEPA`, `IJEPA`, `IKCEPA`, `RCEP`) |
| Archived Regulatory Sources (`sources/manifest.json`) | `40` |
| Acceptance Evaluation Cases (`eval/cases.jsonl`) | `24` |

See [docs/knowledge-register.md](docs/knowledge-register.md) for source provenance and [docs/kb-workflow.md](docs/kb-workflow.md) for the canonical KB editing and round-trip verification workflow.

---

## Quick Start

### Option 1: Docker Compose (Recommended)

Runs TradeGraph together with an Apache Jena Fuseki TDB2 triplestore.

**Prerequisites:** Docker and Docker Compose.

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
docker compose up -d --build
```

```bash
# Linux / macOS
cp .env.example .env
docker compose up -d --build
```

Verify readiness once the container starts:

```powershell
# Windows (PowerShell)
Invoke-RestMethod http://127.0.0.1:8000/api/v1/ready
```

```bash
# Linux / macOS
curl -sf http://127.0.0.1:8000/api/v1/ready
```

Open the Interactive Compliance Workbench at `http://127.0.0.1:8000` and the Swagger API reference at `http://127.0.0.1:8000/docs`.

### Option 2: Local Development

**Prerequisites:**
* Python `3.12+`
* Eclipse Temurin JDK `21` LTS
* Apache Maven `3.9+`

1. **Build the Java 21 semantic adapter and runtime classpath:**

   ```bash
   mvn -f semantic/pom.xml compile dependency:copy-dependencies -DincludeScope=runtime -DoutputDirectory=target/lib
   ```

2. **Create a virtual environment and install TradeGraph with API, ingestion, and dev extras:**

   ```powershell
   # Windows (PowerShell)
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[api,ingest,dev]"
   ```

   ```bash
   # Linux / macOS
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[api,ingest,dev]"
   ```

3. **Start the FastAPI server and Web Workbench:**

   ```bash
   tradegraph serve --host 127.0.0.1 --port 8000
   ```

---

## CLI and HTTP API

### CLI Subcommands

Run `tradegraph --help` to inspect all flags.

| Command | Purpose |
| :--- | :--- |
| `tradegraph serve` | Start the FastAPI server and Interactive Compliance Workbench. |
| `tradegraph kb validate <path>` | Compile Turtle and verify OWL 2 DL and SWRL projections. |
| `tradegraph kb verify-roundtrip <path>` | Verify RDF graph isomorphism after ontology edits. |
| `tradegraph optimize` | Rank eligible Multi-FTA import schemes with RoO, Lartas, and PDRI. |
| `tradegraph assess` | Assess a single explicit FTA scheme for a JSON shipment specification. |
| `tradegraph export` | Evaluate outbound Indonesian export compliance (PEB, Lartas, Bea Keluar, SKA). |
| `tradegraph batch` | Screen multi-SKU import/export manifests and export CSV/Excel audit reports. |
| `tradegraph impact` | Compute temporal regulatory diffs and portfolio impact between two dates. |
| `tradegraph sources` | Scrape, parse, stage, and monitor official JDIH regulatory sources. |
| `tradegraph fuseki` | Ping Fuseki or sync the canonical KB snapshot into TDB2. |

### Core REST Endpoints

All endpoints are documented interactively at `/docs` when the server is running:

* **Health & Catalog:** `GET /api/v1/health`, `GET /api/v1/ready`, `GET /api/v1/catalog`, `GET /api/v1/regulations`
* **Import & Multi-FTA:** `POST /api/v1/optimize`, `POST /api/v1/assess/{agreement}`, `GET /api/v1/lartas`
* **Export & Bea Keluar:** `POST /api/v1/export/evaluate`, `GET /api/v1/export-lartas`, `GET /api/v1/export-duty`
* **RoO, Classification & Regimes:** `POST /api/v1/hs-classifier/classify`, `POST /api/v1/roo/worksheet`, `POST /api/v1/roo/diagnose`, `POST /api/v1/counterfactual/optimize`, `POST /api/v1/regimes/recommend`, `POST /api/v1/temporary-import/evaluate`
* **Evidence & Document Prep:** `POST /api/v1/evidence/audit`, `POST /api/v1/documents/prepare`, `POST /api/v1/documents/generate`, `POST /api/v1/documents/generate-bundle`
* **Batch & What-If Analysis:** `POST /api/v1/batch/screen`, `POST /api/v1/batch/upload`, `GET /api/v1/regulations/diff`, `POST /api/v1/impact/analyze`
* **Auth & Saved Workspaces:** `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `GET /api/v1/user/records`, `POST /api/v1/cases/persist`

---

## Testing and Verification

TradeGraph includes `260` Python tests (unit, reasoning, API, validation, and cross-domain acceptance tests) alongside JUnit 5 semantic engine contract tests.

```bash
# 1. Validate canonical OWL 2 DL + SWRL knowledge base
tradegraph kb validate knowledge/tradegraph.ttl

# 2. Run Java 21 HermiT / SWRLAPI engine contract tests
mvn -f semantic/pom.xml test

# 3. Run Python test suite
pytest -q

# 4. Run focused cross-domain acceptance suite (matches CI verify job)
pytest -q tests/acceptance/test_cross_domain.py tests/acceptance/test_revision_isolation.py
```

---

## Configuration

Key environment variables recognized by the runtime (see [Dockerfile](Dockerfile) and [docker-compose.yml](docker-compose.yml)):

| Variable | Description | Default |
| :--- | :--- | :--- |
| `TRADEGRAPH_KB_PATH` | Path to canonical Turtle knowledge base | `knowledge/tradegraph.ttl` |
| `TRADEGRAPH_MANIFEST_PATH` | Path to archived source provenance manifest | `sources/manifest.json` |
| `TRADEGRAPH_CASE_DB_PATH` | SQLite database path for cases and user records | `/data/cases.db` (Docker) |
| `TRADEGRAPH_CLASSPATH` | Prebuilt Java classpath for the OWL/HermiT adapter | Auto-resolved / Docker image path |
| `TRADEGRAPH_FUSEKI_URL` | Optional Apache Jena Fuseki dataset endpoint | Unset |
| `TRADEGRAPH_FUSEKI_USER` / `TRADEGRAPH_FUSEKI_PASSWORD` | Credentials for Fuseki sync | Unset |
| `TRADEGRAPH_SYNC_KB_ON_STARTUP` | Publish KB snapshot to Fuseki on startup (`true`/`false`) | `false` |
| `TRADEGRAPH_PUBLIC` | Hardens public deployments (disables demo auth shortcut and protects saved cases) | Unset |

---

## Deployment

Production builds and deployments run automatically via [.github/workflows/tradegraph.yml](.github/workflows/tradegraph.yml):

1. **Verify:** Builds the multi-stage Python 3.12 + Temurin Java 21 Docker image and executes cross-domain acceptance, revision isolation, branding, and public-access tests inside the built image.
2. **Deploy:** Pushes the verified image to GitHub Container Registry (`ghcr.io/savitar393/tradegraph`), authenticates to Azure via GitHub OIDC, updates the Azure Container App (`rg-tradegraph / tradegraph`) via [deploy/azure/deploy.ps1](deploy/azure/deploy.ps1) and [deploy/azure/main.bicep](deploy/azure/main.bicep), and verifies HTTPS health on `https://rafah-dev.org`.

---

## Project Structure

```text
tradegraph/
├── .github/workflows/    # CI/CD verification and Azure Container Apps deployment
├── deploy/
│   ├── azure/            # Bicep template and PowerShell deployment script
│   └── fuseki/           # Jena Fuseki TDB2 dataset configuration
├── docs/                 # Engine profile, KB workflow, knowledge register, case snapshots
├── eval/                 # Evaluation benchmark cases (cases.jsonl)
├── knowledge/            # Canonical OWL 2 DL + SWRL Turtle KB (tradegraph.ttl)
├── semantic/             # Java 21 Maven module (OWLAPI, HermiT, SWRLAPI, Drools)
├── sources/              # Archived regulatory PDFs, staging JSONL, and manifest.json
├── src/tradegraph/
│   ├── api/              # FastAPI app, schemas, workbench UI, and brand assets
│   ├── assessment/       # Case assessment orchestration
│   ├── auth/             # Account registration, sessions, and user history
│   ├── cases/            # Immutable SQLite case revision store
│   ├── documents/        # Compliance checklist and document draft generator
│   ├── graph/            # Apache Jena Fuseki sync client
│   ├── kb/               # Canonical KB loader, validator, and round-trip tools
│   ├── optimization/     # Multi-FTA, PDRI, export, HS classifier, RoO, and regime engines
│   ├── planning/         # Compliance action planning
│   ├── provenance/       # Legal citation and source traceability
│   ├── reasoning/        # Graph slicing, SHACL validation, and Java engine bridge
│   ├── scenarios/        # Temporal diff and counterfactual what-if analysis
│   ├── sources/          # Regulatory scraper, parser, and freshness monitor
│   └── validation/       # Calculation and evidence verification
└── tests/                # 260 automated pytest tests across all modules
```

---

## Documentation

* [docs/engine-profile.md](docs/engine-profile.md): Pinned Java 21 / OWLAPI / HermiT / SWRLAPI / Drools engine profile and reasoning contract.
* [docs/kb-workflow.md](docs/kb-workflow.md): Canonical Turtle loading, validation, and round-trip verification workflow.
* [docs/knowledge-register.md](docs/knowledge-register.md): Regulatory source register and domain coverage scope.
* [docs/case-snapshots.md](docs/case-snapshots.md): Immutable case snapshot schema and revision isolation design.
* [docs/engine-dependency-tree.txt](docs/engine-dependency-tree.txt): Resolved Maven dependency tree for the semantic adapter.

---

## Scope and Limitations

* **Decision support, not official filing:** TradeGraph provides pre-audit compliance analysis, tax estimation, and draft document preparation. Official customs declarations still require submission through INSW, CEISA 4.0, and e-SKA Kemendag.
* **Commodity coverage:** The knowledge base contains 223 HSCode individuals in BTKI 2022, with full cross-domain validation (Tariffs, Lartas, RoO, and Bea Keluar) concentrated on curated priority chapters (steel/metals, machinery/batteries, palm/agro, fisheries, processed foods, textiles/cotton, pharmaceuticals, and minerals).
* **Tax model scope:** PDRI calculations model standard PPN (11%) and PPh Pasal 22 (API 2.5% vs Non-API 7.5%) profiles stored in the KB. Specialized levies such as PPnBM, BMAD (anti-dumping), BMTP (safeguard duties), or commodity-specific PPh 22 exemptions are not exhaustively covered.
* **Freight and exchange rates:** Users supply freight costs and transaction currency values manually. Real-time weekly Ministry of Finance customs exchange rates (*Kurs Pajak*) are not fetched automatically.
