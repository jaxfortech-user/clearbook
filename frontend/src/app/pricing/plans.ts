import { contact } from "@/lib/policies";

export const plans = [
  { name:"Free trial", price:0, clients:1, docs:25, rate:0, intro:"Test your workflow with one client.", action:"Start free trial" },
  { name:"Starter", price:2000, clients:5, docs:5000, rate:15, intro:"For independent accountants and small teams.", action:"Request Starter" },
  { name:"Pro", price:4500, clients:12, docs:15000, rate:9, intro:"For firms managing more clients and higher volumes.", action:"Request Pro" },
  { name:"Enterprise", price:0, clients:0, docs:0, rate:0, intro:"For large portfolios with custom service agreements.", action:"Contact sales" },
] as const;

export const number = (n:number) => n.toLocaleString("en-US");
export const usd = (n:number) => n.toLocaleString("en-US",{
  style:"currency", currency:"USD", minimumFractionDigits:Number.isInteger(n)?0:2
});
export const sales = (name:string) => "mailto:"+contact+"?subject="+encodeURIComponent("Jaxfor Finance | "+name+" enquiry");
export const trialLink = process.env.NEXT_PUBLIC_TRIAL_ENABLED === "true" ? "/signup" : "/login?mode=signup";
