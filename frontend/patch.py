import pathlib

f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')

# 1. State vars
c = c.replace(
    'const [tallyError, setTallyError] = useState("");',
    'const [tallyError, setTallyError] = useState("");\n  const [mastersPushing, setMastersPushing] = useState(false);\n  const [mastersResult, setMastersResult] = useState(null);'
)

# 2. Handler
handler = '\n  async function handlePushMasters() {\n    setMastersResult(null); setMastersPushing(true);\n    try {\n      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/api/v1/tally-masters/push-standard?client_id=${id}`, {\n        method: "POST",\n        headers: { Authorization: `Bearer ${localStorage.getItem("token")}` },\n      });\n      const data = await res.json();\n      if (!res.ok) throw new Error(data.detail || "Push failed");\n      setMastersResult({ ok: true, message: `created: ${data.created}, exists: ${data.already_exists}` });\n    } catch (e) {\n      setMastersResult({ ok: false, message: e instanceof Error ? e.message : "Failed." });\n    } finally {\n      setMastersPushing(false);\n    }\n  }\n'

c = c.replace('      setTallyTesting(false);\n    }\n  }\n\n\n  useEffect', '      setTallyTesting(false);\n    }\n  }\n' + handler + '\n\n  useEffect')

# 3. Sync Masters button
c = c.replace(
    '<button onClick={handleSaveTally} disabled={tallySaving}',
    '<button onClick={handlePushMasters} disabled={mastersPushing}\n                  style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #5266eb", borderRadius: "7px", fontSize: "12.5px", color: "#5266eb", cursor: mastersPushing ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}\n                >\n                  {mastersPushing ? "Syncing..." : "Sync Masters"}\n                </button>\n                <button onClick={handleSaveTally} disabled={tallySaving}',
    1
)

f.write_text(c, encoding='utf-8')
print("Done" if "handlePushMasters" in c else "FAILED")
