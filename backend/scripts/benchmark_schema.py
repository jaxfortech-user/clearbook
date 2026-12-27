"""Versioned, closed benchmark contracts. No application settings or DB connections."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Annotated, Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, model_validator

Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, Field(min_length=1, max_length=150)]
Key = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,79}$")]
Value = str | int | float | bool | None
Kind = Literal["text","folded","decimal","date","boolean"]
Stage = Literal["first_pass","current","provider"]
Catalog = Literal["cold","established"]
ROWS = ("line_items","transactions","settlement_allocations","stock_items")
RESERVED = {"source_text","raw_text","notes","intelligence","corrections","accounting_context"}


class ContractError(ValueError):
    """Only static, non-sensitive validation messages may be shown to operators."""


def require(ok, message):
    if not ok:
        raise ContractError(message)


def canonical(value, kind):
    if value is None or isinstance(value,str) and not value.strip():
        return None
    if kind=="boolean":
        require(type(value) is bool,"Boolean required")
        return value
    if kind=="decimal":
        require(type(value) in (str,int,float,Decimal),"Invalid amount")
        try:
            n = Decimal(str(value))
        except InvalidOperation:
            raise ValueError("Invalid decimal") from None
        require(n.is_finite() and abs(n.adjusted())<=24 and len(n.as_tuple().digits)<=32,
                "Non-finite or out-of-range amount")
        return n
    require(isinstance(value,str),"String required. Keep identifiers as strings.")
    if kind=="date":
        return date.fromisoformat(value).isoformat()
    value = " ".join(unicodedata.normalize("NFC",value).split())
    return value.casefold() if kind=="folded" else value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True,allow_inf_nan=False,str_strip_whitespace=True)


class Source(Strict):
    sha256: Hash
    layout: Name


class Scope(Strict):
    version: Literal[1]
    tenant: Name
    company: Name
    dataset: Name
    catalog: Catalog
    sources: list[Source] = Field(min_length=1,max_length=10000)

    @model_validator(mode="after")
    def distinct(self):
        require(len({s.sha256 for s in self.sources})==len(self.sources),"Duplicate source hash")
        return self


class Cohort(Strict):
    name: Key
    pin: Hash
    baseline: Hash | None = None


class Plan(Strict):
    version: Literal[1]
    release: Name
    cohorts: list[Cohort] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct(self):
        require(len({c.name.casefold() for c in self.cohorts})==len(self.cohorts),"Duplicate cohort name")
        require(len({c.pin for c in self.cohorts})==len(self.cohorts),"Duplicate cohort")
        return self


class Edge(Strict):
    kind: Key
    target: Hash
    locator: str = ""


class Entry(Strict):
    ledger: Name
    side: Literal["debit","credit"]
    amount: str


class Voucher(Strict):
    kind: Name
    currency: Annotated[str, Field(pattern="^[A-Z]{3}$")]
    date: str
    entries: list[Entry] = Field(min_length=2)

    @model_validator(mode="after")
    def balanced(self):
        require(canonical(self.date,"date"),"Missing voucher date")
        sums = {"debit":Decimal(0),"credit":Decimal(0)}
        for line in self.entries:
            value = canonical(line.amount,"decimal")
            require(value is not None and value>0,"Expected entries must be positive")
            with localcontext() as ctx:
                ctx.prec=100
                sums[line.side]+=value
        require(sums["debit"]==sums["credit"],"Unbalanced reference voucher")
        return self


class Expected(Strict):
    # A null value explicitly requires absence. Set the assessment columns cohort-wide.
    fields: dict[Key,Value]
    rows: dict[Key,list[dict[Key,Value]]]
    vouchers: list[Voucher]
    issues: list[Key]
    links: list[Edge]


class Labels(Strict):
    version: Literal[1]
    scope: Hash
    revision: Name
    author: Name
    reviewer: str = Field(max_length=150)
    fields: dict[Key,Kind]
    rows: dict[Key,dict[Key,Kind]]
    documents: dict[Hash,Expected]
    status: Literal["draft","reviewed"]
    link_stage: Literal["suggested","confirmed"]
    journal_stage: Literal["original","proposal","verified"]
    stage: Stage
    minimum: dict[Key,float] = Field(default_factory=dict)

    def validate_scope(self,scope):
        require(self.scope==digest(scope),"Labels belong to a different manifest")
        require(set(self.documents)=={s.sha256 for s in scope.sources},"Missing or extra document labels")
        require(not (set(self.fields)&RESERVED) and set(self.rows)<=set(ROWS),"Unsupported label fields")
        require(self.fields.get("document_type")=="text","Exact document_type labels required")
        require(all(self.rows.values()),"Choose at least one column per table")
        if self.status=="reviewed":
            require(self.reviewer and canonical(self.author,"folded")!=canonical(self.reviewer,"folded"),"Independent review required")
        for key,doc in self.documents.items():
            from app.services.resolution import invalid_party
            for field in ("vendor_name","buyer_name","party_name"):
                name = doc.fields.get(field)
                require(name is None or isinstance(name,str) and not invalid_party(name),
                        f"Check {field} on original {key[:12]}. A heading or address cannot identify a party.")
            require(doc.fields.get("document_type") and set(doc.fields)==set(self.fields),"Missing type or incomplete fields")
            if self.stage!="current":
                require(not (doc.vouchers or doc.links or doc.issues),"Extraction-only stage cannot score accounting")
            require(len(doc.issues)==len(set(doc.issues)),"Duplicate expected issue code")
            require(set(doc.rows)==set(self.rows),"Label each table explicitly, including empty tables")
            for field,value in doc.fields.items():
                canonical(value,self.fields[field])
            for name,rows in doc.rows.items():
                for row in rows:
                    require(set(row)==set(self.rows[name]),"Incomplete table labels")
                    values=[canonical(v,self.rows[name][k]) for k,v in row.items()]
                    require(any(v is not None for v in values),"Blank row")
            for edge in doc.links:
                require(edge.target in self.documents and edge.target!=key,"Dangling or self link")
            require(len(set(digest(x) for x in doc.links))==len(doc.links),"Duplicate reference link")
        measured={"fields","rows"} if self.rows else {"fields"}
        if self.stage=="current":
            measured.update({"issues","links","vouchers","journal_lines"})
        require(set(self.minimum)<=measured and all(0<x<=1 for x in self.minimum.values()),"Invalid release thresholds")


class Observation(Strict):
    sha256: Hash
    status: Literal["captured","corrected","failed","unproven","pending"]
    fields: dict[str,Value]
    rows: dict[str,list[dict[str,Value]]]
    confidence: dict[str,float]
    vouchers: list[Voucher]
    original: list[Voucher]
    unproven_proposals: int = Field(default=0,ge=0)
    verified: list[Voucher]
    issues: list[str]
    confirmed: list[Edge]
    suggested: list[Edge]
    exclusions: list[Key]

    @model_validator(mode="after")
    def complete(self):
        require(self.status in ("captured","corrected") or self.exclusions,"Unmarked capture failure")
        require(all(0<=x<=1 for x in self.confidence.values()),"Invalid confidence")
        return self


class Snapshot(Strict):
    version: Literal[1]
    scope: Hash
    release: Name
    model: Name
    at: Name
    stage: Stage
    documents: list[Observation]

    @model_validator(mode="after")
    def timestamp(self):
        require(datetime.fromisoformat(self.at).tzinfo is not None,"Timestamp needs a time zone")
        return self


def encode(obj):
    if isinstance(obj,BaseModel):
        obj=obj.model_dump(mode="json")
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":")).encode()


def digest(obj):
    return sha256(encode(obj)).hexdigest()


def unique(pairs):
    result={}
    for key,value in pairs:
        require(key not in result,"Duplicate JSON key")
        result[key]=value
    return result


def read(path,model):
    return model.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig"),object_pairs_hook=unique))


def write(path,data,*,pretty=False):
    """Exclusive creation prevents replacing a frozen run or following a pre-existing symlink."""
    raw=encode(data)
    if pretty:
        raw=json.dumps(json.loads(raw),indent=2,ensure_ascii=False).encode()
    raw+=b"\n"
    with os.fdopen(os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_BINARY",0),0o600),"wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
