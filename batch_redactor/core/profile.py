"""Redaction profiles: a named, reusable set of rules (one profile per kind of batch).

Profiles are plain JSON files, so they can be copied, shared and backed up:
    %APPDATA%\\BatchRedactor\\profiles\\<name>.json
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

RULE_TYPES = {
    "label_value": "Text after a label",
    "words": "Specific words / names",
    "pattern": "Number & text patterns",
    "signature": "Patient signature / initials",
    "barcode": "Barcodes & QR codes",
    "image": "Logo / stamp (image sample)",
    "fixed_area": "Fixed area",
}

PATTERN_PRESETS = {
    "phone": ("Phone numbers (Indian mobile/landline)",
              r"(?<!\d)(?:\+?91[\s-]?)?(?:[6-9]\d{4}[\s-]?\d{5}|0\d{2,4}[\s-]?\d{6,8})(?!\d)"),
    "aadhaar": ("Aadhaar-style 12-digit numbers", r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)"),
    "pan": ("PAN numbers", r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    "email": ("E-mail addresses", r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "date": ("Dates (12/03/1985, 12-Mar-1985 …)",
             r"(?<!\d)(?:\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{1,2}[\s\-/]?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
             r"[a-z]*[\s\-/,]*\d{2,4})(?!\d)"),
    "long_number": ("ID numbers with 6+ digits (UHID, MRN …)", r"(?<![\w/.:-])\d{6,}(?![\w/.:-])"),
    "pincode": ("PIN codes (6 digits)", r"(?<!\d)\d{3}\s?\d{3}(?!\d)"),
}


@dataclass
class Rule:
    type: str
    name: str = ""
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    # label_value / signature: printed labels to look for (one per entry)
    labels: list[str] = field(default_factory=list)
    direction: str = "auto"  # label_value: right | below | auto ; signature: auto
    include_label: bool = False
    max_distance_mm: float = 90.0
    # signature
    exclude: list[str] = field(default_factory=list)
    search_mm: float = 20.0
    # words
    terms: list[str] = field(default_factory=list)
    fuzzy: bool = True
    # pattern
    presets: list[str] = field(default_factory=list)
    regexes: list[str] = field(default_factory=list)
    # barcode
    include_2d: bool = True
    # image template (PNG, base64) + the resolution it was captured at
    image_png_b64: str = ""
    image_dpi: float = 300.0
    threshold: float = 0.72
    # fixed area (normalised x, y, w, h) and pages: all | first | last
    rect: list[float] = field(default_factory=list)
    pages: str = "all"
    padding_mm: float = 1.0

    @property
    def title(self) -> str:
        return self.name or RULE_TYPES.get(self.type, self.type)

    def summary(self) -> str:
        t = self.type
        if t in ("label_value", "signature"):
            s = ", ".join(self.labels[:3]) + (" …" if len(self.labels) > 3 else "")
            if t == "signature" and self.exclude:
                s += f"  (never near: {', '.join(self.exclude[:3])}{' …' if len(self.exclude) > 3 else ''})"
            return s
        if t == "words":
            return ", ".join(self.terms[:4]) + (" …" if len(self.terms) > 4 else "")
        if t == "pattern":
            return ", ".join([p for p in self.presets] + [f"/{r}/" for r in self.regexes])
        if t == "barcode":
            return "1D barcodes" + (" + QR/2D codes" if self.include_2d else "")
        if t == "image":
            return f"match ≥ {self.threshold:.2f}"
        if t == "fixed_area":
            return f"{self.pages} pages"
        return ""


@dataclass
class Profile:
    name: str
    description: str = ""
    rules: list[Rule] = field(default_factory=list)
    redaction_color: str = "black"
    padding_mm: float = 1.0
    ocr_languages: list[str] = field(default_factory=lambda: ["eng"])
    flag_documents_without_redactions: bool = True
    version: int = 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        rules = []
        for r in d.get("rules", []):
            known = {k: v for k, v in r.items() if k in Rule.__dataclass_fields__}
            rules.append(Rule(**known))
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__ and k != "rules"}
        return cls(rules=rules, **known)

    @classmethod
    def load(cls, path: str | Path) -> "Profile":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        os.replace(tmp, path)
        return path


def profiles_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    override = os.environ.get("BATCHREDACTOR_PROFILES")
    return Path(override) if override else base / "BatchRedactor" / "profiles"


def safe_filename(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (s or "profile")[:80]


def list_profiles() -> list[Path]:
    d = profiles_dir()
    if not d.is_dir():
        return []
    return sorted(d.glob("*.json"), key=lambda p: p.stem.lower())


def profile_path(name: str) -> Path:
    return profiles_dir() / f"{safe_filename(name)}.json"


# --------------------------------------------------------------------------- starter profiles
PARTICIPANT_SIGNATURE_LABELS = [
    "Signature of participant", "Participant's signature", "Signature of patient", "Patient's signature",
    "Signature of subject", "Subject's signature", "Signature of the volunteer", "Volunteer's signature",
    "Signature / thumb impression of participant", "Thumb impression", "Signature of LAR",
    "Legally acceptable representative signature", "Participant's initials", "Patient's initials",
    "Subject's initials", "Subject initials",
]
STAFF_EXCLUSIONS = [
    "Investigator", "Principal Investigator", "PI", "Co-investigator", "Doctor", "Physician",
    "Person obtaining consent", "Study staff", "Coordinator", "Witness",
]


def starter_profiles() -> list[Profile]:
    clinical = Profile(
        name="Example - Clinical trial participant identifiers",
        description="Participant names, contact details, IDs and signatures/initials. "
                    "Investigator (PI), staff and witness signatures are left visible.",
        rules=[
            Rule("label_value", "Participant / patient name",
                 labels=["Patient name", "Participant name", "Subject name", "Name of participant",
                         "Name of the patient", "Patient's name", "Participant's name", "Name"],
                 exclude=list(STAFF_EXCLUSIONS)),
            Rule("label_value", "Contact & address",
                 labels=["Address", "Mobile", "Mobile no", "Phone", "Contact no", "Telephone", "Email"]),
            Rule("label_value", "Identifiers",
                 labels=["UHID", "MRN", "IP no", "OP no", "Aadhaar", "Hospital ID", "Registration no"]),
            Rule("signature", "Participant signature / initials", labels=list(PARTICIPANT_SIGNATURE_LABELS),
                 exclude=list(STAFF_EXCLUSIONS)),
            Rule("pattern", "Phone, Aadhaar, e-mail, ID numbers", presets=["phone", "aadhaar", "email", "long_number"]),
            Rule("barcode", "Barcodes & QR codes"),
        ],
    )
    lab = Profile(
        name="Example - Lab report patient details",
        description="Patient details block of a laboratory report plus barcodes.",
        rules=[
            Rule("label_value", "Patient details",
                 labels=["Patient name", "Name", "Age / Sex", "Referred by", "Sample ID", "UHID", "Mobile"]),
            Rule("barcode", "Barcodes & QR codes"),
            Rule("pattern", "Phone numbers", presets=["phone"]),
        ],
        redaction_color="white",
    )
    return [clinical, lab]


def ensure_starter_profiles() -> None:
    d = profiles_dir()
    marker = d / ".initialised"
    if marker.exists():
        return
    d.mkdir(parents=True, exist_ok=True)
    for p in starter_profiles():
        if not profile_path(p.name).exists():
            p.save(profile_path(p.name))
    marker.write_text("1", encoding="utf-8")


__all__ = ["Rule", "Profile", "RULE_TYPES", "PATTERN_PRESETS", "profiles_dir", "list_profiles", "profile_path",
           "starter_profiles", "ensure_starter_profiles", "safe_filename"]
