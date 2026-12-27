"""Run from backend with python -m scripts.accounting_benchmark."""
import argparse
import asyncio
import sys
from pathlib import Path

from scripts.benchmark_capture import capture, files, provider
from scripts.benchmark_metrics import evaluate, regressions
from pydantic import ValidationError
from scripts.benchmark_schema import ContractError, Labels, Plan, Scope, Snapshot, digest, read, require, write


def template(scope,stage,author):
    fields=dict(document_type="text",document_number="text",document_date="date",
                vendor_name="folded",buyer_name="folded",vendor_trn="text",buyer_trn="text",
                currency="text",total_amount="decimal",vat_amount="decimal")
    rows=dict(line_items=dict(description="folded",quantity="decimal",unit="folded",amount="decimal"),
              transactions=dict(date="date",reference="text",debit="decimal",credit="decimal",balance="decimal"),
              settlement_allocations=dict(reference="text",amount="decimal"))
    return dict(version=1,scope=digest(scope),stage=stage,author=author,reviewer="",status="draft",
                revision="1",link_stage="suggested",journal_stage="original",fields=fields,rows=rows,
                documents={s.sha256:dict(fields={k:{"unlabelled":True} for k in fields},
                                         rows=dict.fromkeys(rows),
                                         vouchers=None if stage=="current" else [],
                                         issues=None if stage=="current" else [],
                                         links=None if stage=="current" else []) for s in scope.sources})


def arguments(argv):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="cmd",required=True)
    for cmd,options in {
        "init":"folder tenant company dataset layout catalog",
        "template":"scope stage author",
        "seal":"scope labels reviewer",
        "capture":"scope stage model",
        "provider":"scope folder",
        "score":"scope snapshot labels pin",
        "suite":"folder plan",
    }.items():
        task=commands.add_parser(cmd)
        for option in options.split()+["out"]:
            task.add_argument("--"+option,required=True)
        if cmd=="score":
            task.add_argument("--baseline",help="Previous prediction snapshot, rescored under the same labels")
        if cmd=="provider":
            task.add_argument("--allow-provider",action="store_true",required=True)
    return parser.parse_args(argv)


def score(scope,snapshot,labels,pin,baseline=None):
    require(labels.status=="reviewed" and digest(labels)==pin,"Unapproved answer key")
    data=evaluate(scope,labels,snapshot)
    if baseline:
        data["baseline"]=digest(baseline)
        data["regressions"]=regressions(evaluate(scope,labels,baseline),data)
        if data["regressions"]:
            data["failed_gates"].append("regression")
            data["passed"]=False
    return data


def suite(plan,folder):
    """Rescore every required cohort. A strong company cannot mask another company's failure."""
    reports,seen,groups={},{},{}
    require(plan.release!="local","Release suite requires an identifiable build")
    for cohort in plan.cohorts:
        root=Path(folder)/cohort.name
        scope=read(root/"scope.json",Scope)
        snapshot=read(root/"snapshot.json",Snapshot)
        require(snapshot.release==plan.release,"Mixed candidate builds")
        baseline=None
        if cohort.baseline:
            baseline=read(root/"baseline.json",Snapshot)
            require(digest(baseline)==cohort.baseline,"Incorrect baseline")
        labels=read(root/"labels.json",Labels)
        report=score(scope,snapshot,labels,cohort.pin,baseline)
        group=(scope.catalog,snapshot.stage,report["journal_stage"],report["link_stage"])
        hashes=seen.setdefault(group,set())
        require(not hashes.intersection(labels.documents),"Overlapping documents in the same test stratum")
        hashes.update(labels.documents)
        name="/".join(x for x in group if x)
        stats=groups.setdefault(name,dict(documents=0,exact_documents=0,cohorts=0))
        stats["cohorts"]+=1
        for key in ("documents","exact_documents"):
            stats[key]+=report[key]
        reports[cohort.name]=report
    failed=[k for k,v in reports.items() if not v["passed"]]
    return dict(version=1,plan=digest(plan),release=plan.release,groups=groups,cohorts=reports,
                failed_gates=failed,passed=not failed)


def run(args):
    if args.cmd=="init":
        data=Scope(version=1,tenant=args.tenant,company=args.company,dataset=args.dataset,
                   catalog=args.catalog,sources=[dict(sha256=k,layout=args.layout)
                                                for k in sorted(files(args.folder))])
    elif args.cmd=="suite":
        data=suite(read(args.plan,Plan),args.folder)
    else:
        scope=read(args.scope,Scope)
        if args.cmd=="template":
            require(args.stage in ("provider","first_pass","current"),"Invalid stage")
            data=template(scope,args.stage,args.author)
        elif args.cmd=="seal":
            draft=read(args.labels,Labels)
            require(draft.status=="draft","Expected a draft")
            data=Labels.model_validate({**draft.model_dump(),"reviewer":args.reviewer,"status":"reviewed"})
            data.validate_scope(scope)
        elif args.cmd in ("provider","capture"):
            from app.core.config import settings
            if args.cmd=="capture":
                data=asyncio.run(capture(scope,args.stage,settings.RELEASE_SHA,args.model))
            else:
                from app.services.ai_extraction_service import extract_document
                data=provider(scope,args.folder,settings.RELEASE_SHA,extract_document)
        else:
            snapshot=read(args.snapshot,Snapshot)
            baseline=read(args.baseline,Snapshot) if args.baseline else None
            labels=read(args.labels,Labels)
            data=score(scope,snapshot,labels,args.pin,baseline)
    write(args.out,data,pretty=args.cmd in ("init","template","score","suite"))
    print(args.cmd,"SHA256",digest(data))
    if args.cmd in ("score","suite"):
        print("Failed gates",data["failed_gates"])
        return int(not data["passed"])
    return 0


def main(argv=None):
    args=arguments(argv)
    try:
        return run(args)
    except FileExistsError:
        print("Output already exists. Choose a new run path.",file=sys.stderr)
    except ContractError as exc:
        print("Benchmark stopped.",str(exc),file=sys.stderr)
    except ValidationError as exc:
        print("Invalid benchmark data.",exc.error_count(),"validation errors.",file=sys.stderr)
        # Only show known schema paths. Dynamic locations may be source values.
        safe=set(Labels.model_fields)|set(Scope.model_fields)|set(Snapshot.model_fields)|set(Plan.model_fields)
        safe.update({"vouchers","issues","links","entries","ledger","side","amount","kind","date","currency"})
        for item in exc.errors(include_input=False,include_context=False,include_url=False)[:5]:
            path=".".join(str(k) if isinstance(k,int) or k in safe else "*" for k in item["loc"])
            print(path or "contract",item["type"],file=sys.stderr)
    except Exception as exc:
        # Pydantic and database exceptions can contain private document values.
        print("Benchmark stopped during",args.cmd,type(exc).__name__,
              "Check the contract, scope, approval pin and file access.",file=sys.stderr)
    return 2


if __name__=="__main__":
    raise SystemExit(main())
