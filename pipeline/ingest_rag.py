"""Build an immutable policy evidence snapshot from a reviewed local manifest.

python -m pipeline.ingest_rag --manifest path.json --output snapshot.json
Each citation declares document_path and page (PDF) or locator (text), an exact
quote, metadata and review status. No installation, network calls or automatic approval.
"""
import argparse
import hashlib
import json
from pathlib import Path
from rules.policy_evidence import Citation, Snapshot, digest


def build_snapshot(manifest_path, output_path):
    manifest_path, output_path = Path(manifest_path), Path(output_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    citations = []
    for entry in manifest["citations"]:
        entry = dict(entry)
        source = (manifest_path.parent / entry.pop("document_path")).resolve()
        blob = source.read_bytes()
        page = entry.pop("page", None)
        if source.suffix.lower() == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(source)
            if not isinstance(page, int) or not 1 <= page <= len(reader.pages):
                raise ValueError("A valid 1-based PDF page is required")
            text = reader.pages[page - 1].extract_text()
            if not entry["locator"].startswith(f"page {page};"):
                raise ValueError("PDF locator must start with 'page N;' and identify its paragraph")
        else:
            text = blob.decode("utf-8")
        if entry["quote"] not in text:
            raise ValueError("Citation quote is not an exact substring of its source text/page")
        actual_hash = hashlib.sha256(blob).hexdigest()
        if entry.get("document_sha256", actual_hash) != actual_hash:
            raise ValueError("Declared document checksum differs from source")
        entry["document_sha256"] = actual_hash
        citations.append(Citation.model_validate(entry))
    snapshot = Snapshot(citations=tuple(citations), bindings=manifest.get("bindings", []))
    payload = snapshot.model_dump(mode="json")
    envelope = {"snapshot_sha256": digest(payload), "snapshot": payload}
    with output_path.open("x", encoding="utf-8") as output:
        json.dump(envelope, output, indent=2, ensure_ascii=False)
    return envelope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = build_snapshot(args.manifest, args.output)
        print(result["snapshot_sha256"])
    except (ValueError, OSError, KeyError) as error:
        parser.exit(2, f"Evidence ingestion stopped: {error}\n")


if __name__ == "__main__":
    main()
