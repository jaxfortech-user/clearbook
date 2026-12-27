export const root="/api/v1/validation"
export const modes={
 current:["Current accuracy","Compare stored fields, suggested links, flags and proposed journals. Includes corrections."],
 first_pass:["First-pass extraction","Only unchanged results with original audit evidence from this release qualify."],
 accounting:["Accounting accuracy","Compare journal entries, exception codes and proposed document links."],
 provider:["Fresh AI extraction","Send originals for a new, paid extraction. Company learning stays unchanged."],
 tally:["Live Tally verification","Read back linked postings and compare verified journals. No writes to Tally."],
 full:["Full benchmark","Run current, first-pass, live Tally and paid fresh extraction checks separately."],
}
export type Mode=keyof typeof modes
export type Doc={id:string,name:string,hash:string,layout:string}
export type Group={id:string,name:string,catalog:string,documents:Doc[]}
export type Summary={id:string,name:string,author:string,reviewer:string|null,mode:Mode,state:string,version:number,progress:number,total:number,created:string,pin:string|null,release:string|null}
export type Home={me:string,admin:boolean,companies:{id:string,name:string,count:number}[],people:{id:string,name:string,admin:boolean}[],history:Summary[],more:boolean}
export const fields=["document_type","document_number","document_date","vendor_name","vendor_trn","buyer_name","buyer_trn","currency","total_amount","vat_amount"]
export const columns={line_items:["description","quantity","unit","amount"],transactions:["date","reference","debit","credit","balance"],settlement_allocations:["reference","amount"]}
export type Table=keyof typeof columns
export type Row=Record<string,string|number|null>
export type Answer={fields:Row,rows:Record<Table,Row[]>,issues:string[],links:{target:string,kind:string,locator:string}[],vouchers:{date:string,currency:string,kind:string,entries:{ledger:string,amount:string,side:string}[]}[]}
export type Metric={correct:number,missing:number,extra:number,precision:number|null,recall:number|null,f1:number|null,correct_absence:number,abstained:number}
export type Result={company:string,assessment:Mode,passed:boolean,documents:number,exact_documents:number,metrics:Record<string,Metric>,exclusions:Record<string,number>,confidence:{lower:number,accuracy:number,average:number,observations:number}[],observations:Record<string,Answer&{confidence:Record<string,number>,exclusions:string[],status:string}>,discrepancies:{source_index:number,errors:{metric:string,missing:number,extra:number}[]}[]}
export type Run=Summary&{groups:Group[],answers:Record<string,Answer>,tasks:Record<string,{assignee:string,resolved:boolean,note:string}>,events:{actor:string,action:string,at:string,note:string,version:number}[],report:null|{passed:boolean,results:Result[]}}
export const blank=():Answer=>({fields:Object.fromEntries(fields.map(k=>[k,null])),rows:{line_items:[],transactions:[],settlement_allocations:[]},issues:[],links:[],vouchers:[]})
export const human=(key:string)=>key.replaceAll("_"," ").replaceAll("."," · ").replace(/\b(trn|vat)\b/gi,s=>s.toUpperCase()).replace(/^./,s=>s.toUpperCase())
export const percent=(n:number|null)=>n===null?"—":(n*100).toFixed(1)+"%"
export const person=(home:Home,id:string)=>home.people.find(p=>p.id===id)?.name??(id==="system"?"System":"Former user")
export const message=(e:unknown)=>e instanceof Error?e.message:"Please retry."
export type Action=(action:string,data?:Record<string,unknown>)=>Promise<void>
export function download(name:string,data:unknown){
 const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}))
 const a=document.createElement("a")
 a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
