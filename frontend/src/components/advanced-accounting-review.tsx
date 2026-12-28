"use client";
import {useEffect,useState} from "react";
import {api} from "@/lib/api";
import {getAuthUser} from "@/lib/auth";

type Source={currency?:string;document_date?:string;invoice_date?:string;[key:string]:unknown};
type Allocation={reference:string;amount:string};
export function AdvancedAccountingReview({id,updatedAt,source,savedReview,onSaved}:{id:string;updatedAt:string;source:Source;savedReview?:{terms?:Record<string,unknown>;reviewed_by?:string;reviewed_at?:string};onSaved:()=>Promise<void>}){
  const [admin,setAdmin]=useState(false),[values,setValues]=useState<Record<string,string>>({source_currency:source.currency||"AED",aed_per_unit:"1",rate_date:source.document_date||source.invoice_date||"",tax_treatment:"standard",recoverable_fraction:"1",freight_allocation:"none",transaction_kind:"invoice"});
  const [allocations,setAllocations]=useState<Allocation[]>([]),[attested,setAttested]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState("");
  const [discountParts,setDiscountParts]=useState(""),[taxRows,setTaxRows]=useState<{side:string;rate:string;account:string}[]>([]);
  const charges=(Array.isArray(source.additional_charges)?source.additional_charges:[]) as {description?:string;kind?:string;amount?:number}[];
  const [chargeTypes,setChargeTypes]=useState<string[]>(charges.map(c=>["freight","insurance","customs_duty"].includes(c.kind||"")?c.kind!:""));
  useEffect(()=>{if(savedReview?.terms){
    const fields:Record<string,string>={};for(const [k,v] of Object.entries(savedReview.terms))if(v!==null&&typeof v!=="object")fields[k]=String(v);
    setValues(current=>({...current,...fields}));
    if(Array.isArray(savedReview.terms.invoice_discounts))setDiscountParts(savedReview.terms.invoice_discounts.join(", "));
    const rows:{side:string;rate:string;account:string}[]=[];
    for(const side of ["input","output"]){const accounts=savedReview.terms[`${side}_tax_accounts`];if(accounts&&typeof accounts==="object")for(const [rate,account] of Object.entries(accounts))rows.push({side,rate,account:String(account)});}
    setTaxRows(rows);
    if(Array.isArray(savedReview.terms.allocations))setAllocations(savedReview.terms.allocations as Allocation[]);
    if(Array.isArray(savedReview.terms.charge_classifications))setChargeTypes(savedReview.terms.charge_classifications as string[]);
  }},[savedReview]);
  useEffect(()=>setAdmin(getAuthUser()?.role==="ca_admin"),[]);
  if(!admin)return null;
  function change(key:string,value:string){setValues(v=>({...v,[key]:value}));setAttested(false);}
  const input=(key:string,label:string,type="text")=><label style={{display:"grid",gap:4}}>{label}<input aria-label={label} type={type} value={values[key]||""} onChange={e=>change(key,e.target.value)} style={{border:"1px solid #bbc8df",borderRadius:6,padding:8,minWidth:0}} /></label>;
  const select=(key:string,label:string,options:[string,string][])=><label style={{display:"grid",gap:4}}>{label}<select aria-label={label} value={values[key]??""} onChange={e=>change(key,e.target.value)} style={{border:"1px solid #bbc8df",padding:8,borderRadius:6}}>{options.map(([value,text])=><option key={value} value={value}>{text}</option>)}</select></label>;
  async function save(){
    setBusy(true);setMessage("");
    try{
      const terms:Record<string,unknown>={...savedReview?.terms};
      for(const [key,value] of Object.entries(values))if(value)terms[key]=value;
      if(!values.asset_treatment){delete terms.asset_treatment;delete terms.asset_basis;}
      if(values.source_currency==="AED"){terms.aed_per_unit="1";delete terms.rate_date;delete terms.rate_evidence;}
      terms.invoice_discounts=discountParts.trim()?discountParts.split(",").map(v=>v.trim()):[];
      for(const side of ["input","output"]){
        const rows=taxRows.filter(r=>r.side===side);
        if(rows.some(r=>!r.rate||!r.account)||new Set(rows.map(r=>Number(r.rate))).size!==rows.length)throw new Error("Review each distinct tax rate and its account.");
        terms[`${side}_tax_accounts`]=Object.fromEntries(rows.map(r=>[r.rate,r.account]));
      }
      terms.allocations=allocations.filter(a=>a.reference||a.amount);
      if(charges.length){if(chargeTypes.some(t=>!t))throw new Error("Review the classification of every printed additional charge.");terms.charge_classifications=chargeTypes;}
      const result=await api.put<{message:string}>(`/api/v1/documents/${id}/accounting-terms`,{expected_updated_at:updatedAt,reviewed:attested,terms});
      setMessage(result.message);setAttested(false);await onSaved();
    }catch(e){setMessage(e instanceof Error?e.message:"Could not save the accounting review");}finally{setBusy(false);}
  }
  return <details style={{background:"white",padding:20,border:"1px solid #dfe6f1",borderRadius:14,marginBottom:16}}>
    <summary style={{fontWeight:700,cursor:"pointer"}}>Review asset treatment, currency, tax, allocations and advances</summary>
    <p style={{margin:"12px 0"}}>Check these choices against the original source, tax evidence and this company’s accounts. Saving prepares a fresh draft. Posting requires a separate approval.</p>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(min(100%,250px),1fr))",gap:12,fontSize:14}}>
      {select("source_currency","Source currency",[["AED","AED"],["USD","USD"]])}
      {values.source_currency==="USD"&&<>{input("aed_per_unit","AED for one US dollar","number")}{input("rate_date","Exchange-rate date","date")}{input("rate_evidence","Dated exchange-rate evidence")}{input("forex_gain_ledger","Realised exchange gain account")}{input("forex_loss_ledger","Realised exchange loss account")}</>}
      {select("tax_treatment","Reviewed tax treatment",[["standard","Standard treatment"],["zero_rated","Zero-rated"],["exempt","Exempt"],["reverse_charge_services","Imported services: reverse charge"],["import_goods","Imported goods: customs basis"]])}
      {input("input_tax_ledger","Input VAT account")}{input("output_tax_ledger","Output VAT account")}
      {values.tax_treatment!=="standard"&&input("tax_basis_evidence","Evidence for tax treatment")}
      {["reverse_charge_services","import_goods"].includes(values.tax_treatment)&&<>{input("reverse_charge_rate","Self-accounted VAT percentage","number")}{input("recoverable_fraction","Recoverable fraction (0 to 1)","number")}{input("nonrecoverable_tax_ledger","Nonrecoverable VAT expense account")}</>}
      {values.tax_treatment==="import_goods"&&input("import_taxable_value","Customs taxable value in source currency","number")}
      {select("freight_allocation","Allocate printed purchase costs",[["none","No landed-cost allocation"],["value","By item value"],["quantity","By item quantity"]])}
      {select("asset_treatment","Internal-use purchase",[["","No asset decision"],["capitalize","Capitalize as a fixed asset"],["expense","Expense under company policy"]])}
      {values.asset_treatment&&input("asset_basis","Company policy and reason for this treatment")}
      {input("reviewed_expense_ledger",values.asset_treatment?"Exact Tally ledger for all internal-use lines":"Reviewed expense account, when needed")}
      {values.asset_treatment&&<p>Check that all lines share this treatment. Use the exact ledger under {values.asset_treatment==="capitalize"?"Fixed Assets":"Direct Expenses or Indirect Expenses"}. Review mixed purchases separately.</p>}
      {input("retention_amount","Contract retention in source currency","number")}{input("retention_ledger","Retention account")}{input("retention_due","Retention due date","date")}{input("retention_evidence","Contract or retention evidence")}
      {select("transaction_kind","Advance or retention workflow",[["invoice","Ordinary invoice or settlement"],["advance_receipt","Receive a non-tax deposit"],["advance_payment","Pay a non-tax deposit"],["advance_tax_invoice","Record an advance tax invoice"],["advance_application","Apply a verified advance to a final invoice"],["retention_release","Release a verified retention"]])}
      {values.transaction_kind!=="invoice"&&<>{input("advance_ledger","Advance or retained amount account")}{input("advance_reference","Original advance or retention reference")}</>}
    </div>
    <label style={{display:"block",marginTop:12}}>Reviewed components of the printed document discount (comma-separated amounts) <input aria-label="Document discount components" value={discountParts} onChange={e=>{setDiscountParts(e.target.value);setAttested(false);}} /></label>
    <fieldset style={{padding:12,marginTop:12,border:"1px solid #dfe6f1"}}><legend>Accounts for distinct VAT rates</legend><p>Use separate verified tax accounts when the source has different positive VAT rates.</p>
      {taxRows.map((r,index)=><div key={index} style={{display:"flex",flexWrap:"wrap",gap:8}}><select aria-label={`Tax side ${index+1}`} value={r.side} onChange={e=>{setTaxRows(rows=>rows.map((v,i)=>i===index?{...v,side:e.target.value}:v));setAttested(false);}}><option value="input">Input VAT</option><option value="output">Output VAT</option></select><input aria-label={`VAT rate ${index+1}`} placeholder="VAT percentage" value={r.rate} onChange={e=>{setTaxRows(rows=>rows.map((v,i)=>i===index?{...v,rate:e.target.value}:v));setAttested(false);}}/><input aria-label={`VAT account ${index+1}`} placeholder="Verified VAT account" value={r.account} onChange={e=>{setTaxRows(rows=>rows.map((v,i)=>i===index?{...v,account:e.target.value}:v));setAttested(false);}}/><button type="button" onClick={()=>{setTaxRows(rows=>rows.filter((_,i)=>i!==index));setAttested(false);}}>Remove VAT account</button></div>)}
      <button type="button" onClick={()=>{setTaxRows(rows=>[...rows,{side:"input",rate:"",account:""}]);setAttested(false);}}>Add VAT rate account</button>
    </fieldset>
    {charges.map((charge,index)=><label key={index} style={{display:"block",marginTop:8}}>Classify {charge.description||"printed additional charge"} ({charge.amount}) <select aria-label={`Additional charge ${index+1} classification`} value={chargeTypes[index]} onChange={e=>{setChargeTypes(rows=>rows.map((v,i)=>i===index?e.target.value:v));setAttested(false);}}><option value="">Choose classification</option><option value="freight">Freight</option><option value="insurance">Insurance</option><option value="customs_duty">Customs duty</option></select></label>)}
    <fieldset style={{marginTop:16,border:"1px solid #dfe6f1",padding:12}}><legend>Invoice allocations in source currency</legend>
      {allocations.map((row,index)=><div key={index} style={{display:"flex",flexWrap:"wrap",gap:8,marginBottom:8}}>
        <input aria-label={`Invoice reference ${index+1}`} placeholder="Invoice reference" value={row.reference} onChange={e=>{setAllocations(rows=>rows.map((r,i)=>i===index?{...r,reference:e.target.value}:r));setAttested(false);}} />
        <input aria-label={`Allocated amount ${index+1}`} placeholder="Amount" type="number" min="0.01" step="0.01" value={row.amount} onChange={e=>{setAllocations(rows=>rows.map((r,i)=>i===index?{...r,amount:e.target.value}:r));setAttested(false);}} />
        <button type="button" onClick={()=>{setAllocations(rows=>rows.filter((_,i)=>i!==index));setAttested(false);}}>Remove allocation</button>
      </div>)}
      <button type="button" onClick={()=>{setAllocations(rows=>[...rows,{reference:"",amount:""}]);setAttested(false);}}>Add invoice allocation</button>
    </fieldset>
    <label style={{display:"block",marginTop:16}}><input type="checkbox" checked={attested} onChange={e=>setAttested(e.target.checked)} /> I checked the source, accounting choices and evidence for this company.</label>
    <button type="button" disabled={!attested||busy} onClick={save} style={{marginTop:12,padding:"10px 16px",background:attested?"#304bce":"#9ba8dc",color:"white",borderRadius:8}}>Save reviewed terms and prepare draft</button>
    {message&&<p role="status" style={{marginTop:12}}>{message}</p>}
  </details>;
}

export function BundleReview({id,updatedAt,onSaved}:{id:string;updatedAt:string;onSaved:()=>Promise<void>}){
  const [admin,setAdmin]=useState(false),[pages,setPages]=useState(""),[reviewed,setReviewed]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState("");
  useEffect(()=>setAdmin(getAuthUser()?.role==="ca_admin"),[]);
  if(!admin)return null;
  async function split(){setBusy(true);try{
    const ranges=pages.split(",").map(value=>{const parts=value.trim().split("-").map(Number);return {first:parts[0],last:parts[1]||parts[0]};});
    if(ranges.some(r=>!Number.isInteger(r.first)||!Number.isInteger(r.last)))throw new Error("Enter complete page ranges, such as 1-2, 3-5.");
    const result=await api.post<{message:string}>(`/api/v1/documents/${id}/split-bundle`,{expected_updated_at:updatedAt,reviewed,ranges});
    setMessage(result.message);setReviewed(false);await onSaved();
  }catch(e){setMessage(e instanceof Error?e.message:"Could not split this source");}finally{setBusy(false);}}
  return <details style={{padding:16,background:"white",border:"1px solid #dfe6f1",borderRadius:12,marginBottom:16}}><summary>Split a PDF containing separate documents</summary>
    <p>Inspect every page and group each complete invoice or supporting document. Include every page once. The original bundle is retained.</p>
    <label>Complete document page ranges <input aria-label="Complete document page ranges" value={pages} placeholder="1-2, 3-5, 6" onChange={e=>{setPages(e.target.value);setReviewed(false);}} /></label>
    <label style={{display:"block",marginTop:8}}><input type="checkbox" checked={reviewed} onChange={e=>setReviewed(e.target.checked)} /> I checked these boundaries against the full PDF.</label>
    <button type="button" disabled={!reviewed||busy||!pages.trim()} onClick={split}>Split and extract separate documents</button>
    {message&&<p role="status">{message}</p>}
  </details>;
}
