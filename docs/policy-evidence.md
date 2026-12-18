# Versioned policy evidence

Policy retrieval now uses immutable JSON snapshots built from reviewed source
passages. Existing Chroma chunks and uncited summaries cannot establish a policy
pass. Retrieval ranks applicable passages using deterministic lexical overlap;
embeddings are not required. Bound rule citations are always retained independently
of ranking. A later semantic index may rank the same validated evidence IDs.

## Source and passage contract

Each citation records an evidence ID, document ID/version, title, issuer, URI,
SHA-256 of the complete source file, exact quote, paragraph/section locator,
publication date, effective interval, product list, jurisdiction, lender types,
review status, reviewer and review date. All records are frozen after loading.

`RBI_REGULATION` requires issuer `RBI` and an official HTTPS rbi.org.in URL.
`LENDER_POLICY` requires a distinct issuer and a specific lender ID. Lender
thresholds are never automatically promoted into RBI mandates. The source URL
and file identity are reviewer assertions; ingestion verifies the local document
and quote, and does not fetch the URL or authenticate a reviewer. Reviewer
metadata is an audit trail, not a digital signature or an access-control system.

An approved passage must have publication/review dates. Applicability requires
both to be on/before the evaluation date, an active effective interval
`effective_from <= as_of < effective_to` (open end allowed), and exact product,
jurisdiction and lender-type matches. Lender policies also require the configured
lender ID. Unreviewed, retired, future, expired and wrong-scope passages cannot
support an executable rule. Overlapping applicable document versions require
explicit resolution, such as closing the old effective interval.

## Executable rules and review

Each configured rule actually evaluated by the rule engine requires exactly one
approved applicable binding. A binding records its rule name, product, source
type, evidence IDs and the SHA-256 of its exact JSON value, along with reviewer
and review date. Generate a value digest using `rules.policy_evidence.digest`.
A threshold edit invalidates its old binding. Bindings cannot mix source types.

Ambiguous/conflicting bindings require manual review; the system does not guess
whether an RBI requirement or lender policy should take precedence. Distinct
obligations need distinct implemented controls. Approval of a citation is not
approval of arbitrary extracted executable logic: reviewers must verify both
interpretation and implementation. Coverage applies to implemented checks only,
not all regulatory obligations.

Legacy YAML limits have no verified source attribution. They remain prototype
values requiring evidence before automated lending decisions can proceed. The
example manifest is deliberately DRAFT and cannot authorize any rule. It is not
a bank-approved policy or a verified statement of RBI requirements.

## Build and configure

Copy `configs/policy_manifest.example.json` and supply actual source documents,
metadata and reviewed bindings. For text sources, the quote must be an exact
substring. For PDFs, supply a 1-based `page`; the locator must start with
`page N;` and identify the paragraph/section. Quotes must match text extracted
from that page. Image-only PDFs require a reviewed text extraction first.
Ingestion uses pypdf, makes no network calls and never installs dependencies.

```powershell
python -m pipeline.ingest_rag --manifest configs/policy_manifest.example.json --output data/policy-snapshot-draft.json
```

Output is created exclusively: existing snapshots are never overwritten. The
snapshot contains citation text/metadata and bindings plus its canonical content
hash. It is self-contained for replay; archive the original source files as well.
Use new document/evidence/binding IDs and versions for amendments and preserve
old snapshots. Checksums detect accidental changes; they are not authorization.

Configure the API with an approved snapshot and server-selected lender identity:

```powershell
$env:POLICY_SNAPSHOT_PATH = 'data/policy-snapshot-approved.json'
$env:POLICY_LENDER_ID = 'your-lender-id'
$env:POLICY_LENDER_TYPE = 'NBFC'
$env:POLICY_JURISDICTION = 'IN'
```

Live evaluation uses the current UTC date, not a borrower-supplied historical
date. Direct offline retrieval can take an explicit `PolicyContext` for replay.
The original context is persisted in each decision. No snapshot, missing required
metadata/bindings, rule-value mismatch, invalid scope or conflict yields
`REVIEW_REQUIRED`. Incomplete retrieval never becomes a compliance pass.

## Decision, explanation and audit contract

`decision_record.policy_evidence` contains the snapshot hash, evaluation context,
full selected citations, exact bindings and unresolved issues. The complete record
is included in API responses and committed audit JSON. Policy version identifiers
also include the evidence snapshot hash after verification. Policy-failure records
retain citations when available, including source type and evidence IDs on hard
violations. Borrower notices show references; technical explanations include exact
quotes, source URIs, locators, versions and effective intervals.

The LLM can identify concerns only against supplied evidence IDs. Unknown or
inapplicable IDs fail the check. Source classification is assigned by the server
from the cited passage, not trusted from LLM output. Concerns trigger human review;
they do not alter thresholds or independently decide eligibility.

## Validation

`python -m pytest tests/ -q` exercises exact quote/hash ingestion, exclusive writes,
expiry boundaries, publication/review timing, product/lender applicability,
conflicting versions, changed rule values, source misclassification, invented
citations and committed response/audit equality. Fixtures are explicitly synthetic
lender evidence. No actual RBI circular or real lender policy is automatically
approved by these tests or by the example configuration.
