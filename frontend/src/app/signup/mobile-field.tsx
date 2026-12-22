import { useState } from "react";

const plans = [
  { code: "+91", label: "India", flag: "🇮🇳", example: "98765 43210", pattern: /^[6-9][0-9]{9}$/,
    hint: "Enter 10 digits starting with 6, 7, 8 or 9." },
  { code: "+971", label: "UAE", flag: "🇦🇪", example: "050 123 4567", pattern: /^5[024568][0-9]{7}$/,
    hint: "Use 050, 052, 054, 055, 056 or 058 followed by 7 digits. The initial zero is optional." },
];

function Flag({ india }: { india: boolean }) {
  return <svg aria-hidden="true" width="24" height="16" viewBox="0 0 36 24" className="rounded-sm">
    <path fill="white" d="M0 0h36v24H0z"/>
    <path fill={india ? "#ff9933" : "#00843d"} d="M0 0h36v8H0z"/>
    <path fill={india ? "#138808" : "black"} d="M0 16h36v8H0z"/>
    {india ? <g stroke="navy" strokeWidth=".4">
      <circle cx="18" cy="12" r="3.5" fill="white"/>
      {Array.from({length:12}, (_, i) =>
        <path key={i} transform={`rotate(${i*15} 18 12)`} d="M18 8.5v7"/>)}
    </g> : <path fill="#ef3340" d="M0 0h9v24H0z"/>}
  </svg>;
}

export function MobileField() {
  const [plan, setPlan] = useState(plans[0]);
  const [raw, setRaw] = useState("");
  const [touched, setTouched] = useState(false);
  const compact = raw.replace(/[\s-]/g, "");
  const local = compact.startsWith(plan.code)
    ? compact.slice(plan.code.length)
    : compact.replace(/^0/, "");
  const valid = plan.pattern.test(local);
  const error = touched && !valid;
  const field = "min-w-0 rounded-lg border bg-white p-3 text-base font-normal focus:outline-blue-600";

  return <fieldset className="min-w-0 sm:col-span-2">
    <legend>Mobile number (required)</legend>
    <div className="mt-1 grid gap-2 sm:grid-cols-[auto_1fr]">
      <div className="relative sm:w-44">
      <select aria-label="Mobile country code" className={field + " w-full appearance-none border-slate-300 text-transparent [&>option]:text-slate-900"}
        value={plan.code} onChange={event => {
          setPlan(plans[event.target.selectedIndex]);
          setRaw("");
          setTouched(false);
        }}>
        {plans.map(item => <option key={item.code} value={item.code}>{item.flag} {item.label} ({item.code})</option>)}
      </select>
      <span aria-hidden="true" className="pointer-events-none absolute inset-0 flex items-center gap-2 px-3 text-base font-normal">
        <Flag india={plan.code === "+91"}/>{plan.label} ({plan.code})
        <span className="ml-auto">▾</span>
      </span>
      </div>
      <input type="tel" autoComplete="tel" aria-label="Mobile number" required maxLength={32}
        value={raw} onChange={event => setRaw(event.target.value)}
        onBlur={() => setTouched(true)} onInvalid={() => setTouched(true)}
        ref={node => { node?.setCustomValidity(raw && !valid ? plan.hint : ""); }}
        aria-describedby="mobile-help" aria-invalid={error}
        placeholder={plan.example} className={field + (error ? " border-red-600" : " border-slate-300")}/>
      <input type="hidden" name="mobile" value={valid ? plan.code + local : ""}/>
    </div>
    <p id="mobile-help" aria-live="polite" className={"mt-1 text-sm font-normal " + (error ? "text-red-700" : "text-slate-600")}>
      {error && (raw ? "Invalid mobile number. " : "Mobile number is required. ")}{plan.hint}
    </p>
  </fieldset>;
}
