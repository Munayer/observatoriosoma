"""Chain of custody.

The claim this library makes about its own outputs is narrow and testable:

    Given the manifest, a third party with no access to this system can obtain
    the same inputs, run the same code at the same version with the same
    parameters, and get the same numbers.

Everything here exists to make that sentence true. Four mechanisms:

  * **The manifest.** Inputs (identified, sourced, timestamped, hashed),
    algorithms (named and versioned), parameters (all of them), outputs
    (hashed). Canonicalised and hashed itself.
  * **The ledger.** An append-only JSONL file in which each entry carries the
    hash of the previous entry. Findings and every saved change to a case are
    entries. Altering one, or removing one from the middle, breaks the chain.
  * **The anchor.** A chain cannot show that its *newest* entries were cut off,
    or that the whole file was rewritten: what remains is still a valid chain.
    ``Ledger.anchor`` gives the entry count and head hash at a moment. Kept by
    someone else — the notified operator, a court, an official gazette — it
    proves that everything up to that moment is still there, unaltered.
  * **Re-execution.** ``replay_recipe`` emits the exact commands that reproduce
    a finding.

This is a modest, standard construction — a hash chain, not a blockchain, with
no consensus, no tokens and no distributed anything. Public administration does
not need distributed trust; it needs a record it can be held to. The anchor can
be timestamped with RFC 3161 or published periodically in an official gazette,
which is how notarial practice has solved this for a century. Nothing here does
that automatically: an anchor that never leaves the building proves nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .scene import SourceRef
from .version import ALGORITHM_VERSIONS, __version__

GENESIS = "0" * 64


def canonical_json(obj: Any) -> str:
    """One serialisation, so one hash. Sorted keys, no incidental whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str)


def sha256_of(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


@dataclass
class AlgorithmRef:
    name: str
    version: str
    params: Dict[str, Any] = field(default_factory=dict)
    reference: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "version": self.version,
                "params": self.params, "reference": self.reference}


@dataclass
class OutputRef:
    name: str
    value: Any
    units: str = ""
    digest: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "value": self.value,
                "units": self.units, "digest": self.digest}


@dataclass
class EvidenceManifest:
    """Everything needed to re-derive one stated fact."""

    manifest_id: str
    site_id: str
    question: str                       # the regulatory question this answers
    created_utc: str
    software: Dict[str, str]
    inputs: List[Dict[str, Any]] = field(default_factory=list)
    algorithms: List[Dict[str, Any]] = field(default_factory=list)
    outputs: List[Dict[str, Any]] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)
    jurisdiction: str = ""
    evidential_status: str = "screening"   # screening | corroborated | field-verified
    prev_hash: str = GENESIS
    manifest_hash: str = ""

    # -- construction ------------------------------------------------------

    @classmethod
    def create(
        cls,
        site_id: str,
        question: str,
        jurisdiction: str = "",
        prev_hash: str = GENESIS,
    ) -> "EvidenceManifest":
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        seed = sha256_of({"site": site_id, "q": question, "t": now})[:16]
        return cls(
            manifest_id=f"MNV-{seed}",
            site_id=site_id,
            question=question,
            created_utc=now,
            software={"soma": __version__, "python": os.sys.version.split()[0]},
            jurisdiction=jurisdiction,
            prev_hash=prev_hash,
        )

    def add_sources(self, sources: Sequence[SourceRef]) -> "EvidenceManifest":
        for s in sources:
            self.inputs.append(s.to_dict())
        return self

    def add_dataset(self, identifier: str, source: str, licence: str,
                    retrieved_utc: Optional[str] = None, checksum: str = "",
                    note: str = "") -> "EvidenceManifest":
        self.inputs.append({
            "kind": "dataset",
            "identifier": identifier,
            "source": source,
            "licence": licence,
            "retrieved_utc": retrieved_utc or datetime.now(timezone.utc)
            .isoformat(timespec="seconds"),
            "checksum": checksum,
            "note": note,
        })
        return self

    def add_algorithm(self, name: str, params: Dict[str, Any] | None = None,
                      reference: str = "", version: str | None = None) -> "EvidenceManifest":
        self.algorithms.append(AlgorithmRef(
            name=name,
            version=version or ALGORITHM_VERSIONS.get(name, "unversioned"),
            params=params or {},
            reference=reference,
        ).to_dict())
        return self

    def add_output(self, name: str, value: Any, units: str = "") -> "EvidenceManifest":
        self.outputs.append(OutputRef(
            name=name, value=value, units=units, digest=sha256_of(value)
        ).to_dict())
        return self

    def note_assumption(self, text: str) -> "EvidenceManifest":
        self.assumptions.append(text)
        return self

    def note_limitation(self, text: str) -> "EvidenceManifest":
        self.limitations.append(text)
        return self

    # -- sealing -----------------------------------------------------------

    def body(self) -> dict:
        d = asdict(self)
        d.pop("manifest_hash", None)
        return d

    def seal(self) -> "EvidenceManifest":
        self.manifest_hash = sha256_of(self.body())
        return self

    def verify(self) -> bool:
        return bool(self.manifest_hash) and self.manifest_hash == sha256_of(self.body())

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


HASH_FIELDS = ("manifest_hash", "entry_hash")   # sealed manifests, case events


def _stored_hash(entry: dict) -> str:
    return next((entry[k] for k in HASH_FIELDS if k in entry), "")


def _label(entry: dict) -> str:
    return str(entry.get("manifest_id") or entry.get("event_id"))


class Ledger:
    """Append-only, hash-chained record of sealed manifests and case events."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def head(self) -> str:
        last = GENESIS
        if not self.path.exists():
            return last
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    last = _stored_hash(json.loads(line))
        return last

    def append(self, manifest: EvidenceManifest) -> EvidenceManifest:
        manifest.prev_hash = self.head()
        manifest.seal()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(canonical_json(manifest.to_dict()) + "\n")
        return manifest

    def append_event(self, body: Dict[str, Any]) -> dict:
        """Chain a record that is not a manifest (see ``CaseRegister.save``)."""
        entry = {**body, "record": "case_event", "prev_hash": self.head()}
        entry["event_id"] = f"EVT-{sha256_of(entry)[:16]}"
        entry["entry_hash"] = sha256_of(entry)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(canonical_json(entry) + "\n")
        return entry

    def anchor(self) -> Dict[str, Any]:
        """The receipt to leave with a third party. Useless if kept only here."""
        report = self.verify_chain()
        if not report["intact"]:
            raise ValueError("refusing to anchor a broken chain: "
                             + "; ".join(report["problems"]))
        return {
            "entries": report["entries"],
            "head": report["head"],
            "issued_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def entries(self) -> List[dict]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def verify_chain(self, anchor: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Check every link. Returns a report, never raises on a damaged ledger.

        With an ``anchor`` issued earlier, also checks that the ledger still
        holds everything it held then. Without one, the removal of the newest
        entries cannot be excluded, and the report says so (``anchored``).

        A broken chain is a fact to be reported to whoever is responsible for
        the register, not an exception to be swallowed.
        """
        problems: List[str] = []
        try:
            entries = self.entries()
            if not all(isinstance(e, dict) for e in entries):
                raise ValueError("an entry is not a JSON object")
        except ValueError as e:
            entries = []
            problems.append(f"the ledger file is not readable: {e}")
        prev = GENESIS
        for i, e in enumerate(entries):
            if e.get("prev_hash") != prev:
                problems.append(
                    f"entry {i} ({_label(e)}) claims prev_hash "
                    f"{e.get('prev_hash')!r}, expected {prev!r}"
                )
            body = dict(e)
            stored = _stored_hash(e)
            body.pop("entry_hash" if "manifest_hash" not in e else "manifest_hash", None)
            recomputed = sha256_of(body)
            if recomputed != stored:
                problems.append(
                    f"entry {i} ({_label(e)}) hash mismatch: stored "
                    f"{stored}, recomputed {recomputed}"
                )
            prev = stored or prev
        if anchor is not None:
            problems += self._check_anchor(entries, anchor)
        return {
            "entries": len(entries),
            "intact": not problems,
            "anchored": anchor is not None,
            "head": prev,
            "problems": problems,
        }

    @staticmethod
    def _check_anchor(entries: List[dict], anchor: Dict[str, Any]) -> List[str]:
        n, head = anchor.get("entries"), anchor.get("head")
        if type(n) is not int or n < 0 or not isinstance(head, str):
            return ["the anchor is malformed: it needs 'entries' and 'head'"]
        if len(entries) < n:
            return [f"the anchor records {n} entries and the ledger holds "
                    f"{len(entries)}: entries have been removed"]
        found = _stored_hash(entries[n - 1]) if n else GENESIS
        if found != head:
            return [f"entry {n - 1} has hash {found}, the anchor records {head}: "
                    "the ledger has been rewritten since the anchor was issued"]
        return []


def replay_recipe(manifest: EvidenceManifest) -> str:
    """Human-readable instructions to reproduce a finding."""
    lines = [
        f"# Reproduction recipe for {manifest.manifest_id}",
        f"# Question: {manifest.question}",
        f"# Sealed:   {manifest.created_utc} (hash {manifest.manifest_hash[:16]}…)",
        "",
        "# 1. Software",
        f"pip install 'soma=={manifest.software.get('soma', __version__)}'",
        "",
        "# 2. Inputs",
    ]
    for i in manifest.inputs:
        lines.append(f"#   [{i.get('kind')}] {i.get('identifier')}")
        lines.append(f"#       from {i.get('source')}")
        if i.get("licence"):
            lines.append(f"#       licence: {i['licence']}")
        if i.get("checksum"):
            lines.append(f"#       sha256: {i['checksum']}")
    lines += ["", "# 3. Algorithms and parameters"]
    for a in manifest.algorithms:
        lines.append(f"#   {a['name']} v{a['version']}")
        for k, v in sorted(a.get("params", {}).items()):
            lines.append(f"#       {k} = {v!r}")
    lines += ["", "# 4. Expected outputs"]
    for o in manifest.outputs:
        lines.append(f"#   {o['name']} = {o['value']} {o['units']} "
                     f"(digest {o['digest'][:16]}…)")
    lines += ["", "soma replay --manifest " + manifest.manifest_id + ".json"]
    return "\n".join(lines)
