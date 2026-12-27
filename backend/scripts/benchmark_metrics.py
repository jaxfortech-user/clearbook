"""Deterministic, label-blind prediction scoring. Reports contain no source values."""
from collections import Counter, defaultdict
from scripts.benchmark_schema import canonical, digest, require


def metrics(count):
    hit,miss,extra,absent = (count[k] for k in ("correct","missing","extra","correct_absence"))
    def ratio(a,b):
        return a/b if b else None
    return dict(correct=hit,missing=miss,extra=extra,correct_absence=absent,
                comparisons=count["comparisons"],exact=count["exact"],
                exact_rate=ratio(count["exact"],count["comparisons"]),
                precision=ratio(hit,hit+extra),recall=ratio(hit,hit+miss),
                f1=ratio(2*hit,2*hit+miss+extra),abstained=count["abstained"])


def voucher_key(voucher):
    entries=tuple(sorted((canonical(x.ledger,"text"),x.side,canonical(x.amount,"decimal"))
                         for x in voucher.entries))
    return voucher.kind,voucher.currency,canonical(voucher.date,"date"),entries


def evaluate(scope,labels,snapshot,*,focus="all"):
    require(focus in ("all","accounting","tally"),"Unknown assessment")
    labels.validate_scope(scope)
    require(snapshot.scope==digest(scope) and labels.stage==snapshot.stage,"Prediction scope or stage mismatch")
    predictions={o.sha256:o for o in snapshot.documents}
    require(len(predictions)==len(snapshot.documents),"Duplicate predictions for a source")
    require(set(predictions)<=set(labels.documents),"Snapshot contains an out-of-scope source")
    totals,layouts,bins = defaultdict(Counter),defaultdict(lambda:defaultdict(Counter)),defaultdict(Counter)
    failed, exclusions, status = [],Counter(),Counter()
    for seq,source in enumerate(scope.sources,1):
        key=source.sha256
        expected,actual=labels.documents[key],predictions.get(key)
        problems=[]
        def compare(name,left,right,field=None):
            if focus!="all" and name in ("fields","rows"):
                return False
            if focus=="tally" and name in ("links","issues"):
                return False
            a,b=Counter(left),Counter(right)
            hit,miss,extra=sum((a&b).values()),sum((a-b).values()),sum((b-a).values())
            counts=dict(correct=hit,missing=miss,extra=extra,correct_absence=int(not a and not b and eligible),
                        comparisons=1,exact=int(a==b and eligible),
                        abstained=miss if not b else 0)
            for metric in (name, name+"."+field) if field else (name,):
                totals[metric].update(counts)
                layouts[source.layout][metric].update(counts)
            if miss or extra:
                problems.append(dict(metric=name+"."+field if field else name,missing=miss,extra=extra))
            return a==b

        eligible=actual is not None and not actual.exclusions
        if actual and labels.stage!="current" and actual.status=="corrected":
            exclusions["edited_source"]+=1
            eligible=False
        if actual and labels.stage=="current" and labels.journal_stage=="original" and actual.unproven_proposals:
            exclusions["unproven_proposal"]+=actual.unproven_proposals
            problems.append(dict(metric="unproven_proposal",missing=actual.unproven_proposals,extra=0))
        if actual:
            exclusions.update(actual.exclusions)
            status[actual.status]+=1
        else:
            status["missing"]+=1
        compare("coverage",[1],[1] if eligible else [])
        if not eligible:
            actual=None
        for field,value in expected.fields.items():
            kind=labels.fields[field]
            truth=canonical(value,kind)
            try:
                value=canonical(actual.fields.get(field),kind) if actual else None
            except (ValueError,OverflowError):
                value=("invalid",)
            matched=compare("fields",[] if truth is None else [truth],[] if value is None else [value],field)
            if focus=="all" and actual and field in actual.confidence and value is not None:
                score=actual.confidence[field]
                require(0<=score<=1,"Invalid confidence")
                bucket=bins[min(int(score*10),9)]
                bucket.update(n=1,correct=int(matched),score=score)
        for name,columns in labels.rows.items():
            def lines(rows):
                for index,row in enumerate(rows):
                    try:
                        prefix=(index,) if name=="transactions" else ()
                        yield prefix+tuple(canonical(row.get(col),kind) for col,kind in columns.items())
                    except (ValueError,OverflowError):
                        yield ("invalid",None,None,object())
            compare("rows",lines(expected.rows[name]),lines(actual.rows.get(name,[])) if actual else [],name)
        if labels.stage=="current":
            def edges(rows):
                return [(x.kind,x.target,x.locator) for x in rows]
            observed=getattr(actual,labels.link_stage) if actual else []
            if not expected.links and not observed:
                compare("links",[],[])
            for kind in sorted({e.kind for e in expected.links+observed}):
                compare("links",[x for x in edges(expected.links) if x[0]==kind],
                        [x for x in edges(observed) if x[0]==kind],kind)
            compare("issues",expected.issues,actual.issues if actual else [])
            vouchers=getattr(actual,{"verified":"verified","proposal":"vouchers","original":"original"}[labels.journal_stage]) if actual else []
            left,right=list(map(voucher_key,expected.vouchers)),list(map(voucher_key,vouchers))
            compare("vouchers",left,right)
            compare("journal_lines",[(*v[:3],*e) for v in left for e in v[3]],
                    [(*v[:3],*e) for v in right for e in v[3]])
        if problems:
            failed.append(dict(source_index=seq,errors=problems))
    summary={name:metrics(count) for name,count in sorted(totals.items())}
    gates=[]
    def breaches(result,threshold):
        return (result["missing"] or result["extra"]) and (
            result["precision"] is None or result["recall"] is None or
            min(result["precision"],result["recall"]) < threshold)
    for name,result in summary.items():
        if "." not in name and breaches(result,labels.minimum.get(name,1)):
            gates.append(name)
    # Never let a high-volume layout dilute failures on a low-volume layout.
    for layout,counts in layouts.items():
        for name,count in counts.items():
            if "." not in name and name not in gates and breaches(metrics(count),labels.minimum.get(name,1)):
                gates.append(f"{layout}/{name}")
    require(set(labels.minimum)<={k for k in summary if "." not in k},"Unknown or unmeasured threshold")
    if labels.status!="reviewed":
        gates.append("independent_review_required")
    if exclusions or len(predictions)!=len(scope.sources):
        gates.append("incomplete_snapshot")
    calibration=[dict(lower=k/10,observations=v["n"],average=v["score"]/v["n"],accuracy=v["correct"]/v["n"])
                 for k,v in sorted(bins.items())]
    return dict(version=1,scope=digest(scope),labels=digest(labels),predictions=digest(snapshot),
                scorer="stage-a-v1",revision=labels.revision,focus=focus,
                release=snapshot.release,model=snapshot.model,at=snapshot.at,stage=snapshot.stage,
                catalog=scope.catalog,documents=len(scope.sources),statuses=dict(status),
                journal_stage=labels.journal_stage if labels.stage=="current" else None,
                link_stage=labels.link_stage if labels.stage=="current" else None,
                exact_documents=len(scope.sources)-len(failed),minimum=labels.minimum,
                exclusions=dict(exclusions),metrics=summary,confidence=calibration,
                layouts={layout:{k:metrics(v) for k,v in values.items()} for layout,values in layouts.items()},
                discrepancies=failed,failed_gates=gates,passed=not gates)


def regressions(baseline,current):
    require(all(current[k]==baseline[k] for k in ("version","scope","labels","stage","catalog")),
            "Baseline requires the identical frozen cohort and scoring rules")
    losses=[]
    for layout,values in [("",current["metrics"]),*current["layouts"].items()]:
        prior=baseline["layouts"][layout] if layout else baseline["metrics"]
        for name,now in values.items():
            old=prior.get(name,dict(missing=0,extra=0))
            if any(now[k]>old[k] for k in ("missing","extra")):
                losses.append(f"{layout}/{name}" if layout else name)
    def errors(report):
        return {(doc["source_index"],e["metric"]):(e["missing"],e["extra"])
                for doc in report["discrepancies"] for e in doc["errors"]}
    prior=errors(baseline)
    for key,counts in errors(current).items():
        if any(new>old for new,old in zip(counts,prior.get(key,(0,0)))):
            losses.append(f"source_{key[0]}/{key[1]}")
    return sorted(losses)
