import pathlib

f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')

# 1. Add state vars after the last useState block near tallyError
old = '  const [tallyError, setTallyError] = useState("")'
new = '''  const [tallyError, setTallyError] = useState("")
  const [mastersPushing, setMastersPushing] = useState(false)
  const [mastersResult, setMastersResult] = useState<{ ok: boolean; message: string } | null>(null)'''
c = c.replace(old, new, 1)

# 2. Add handler after handleTestTally function
old = 'async function handleTestTally('
# Find it and insert our handler before it
c = c.replace(
    'async function handleTestTally(',
    '''async function handlePushMasters() {
    setMastersResult(null)
    setMastersPushing(true)
    try {
      const res = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL}/api/v1/tally-masters/push-standard?client_id=${id}`,
        { method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } }
      )
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || "Push failed")
      setMastersResult({ ok: true, message: `created: ${data.created}, exists: ${data.already_exists}` })
    } catch (e) {
      setMastersResult({ ok: false, message: e instanceof Error ? e.message : "Failed." })
    } finally {
      setMastersPushing(false)
    }
  }

  async function handleTestTally(''',
    1
)

print("mastersPushing count:", c.count("mastersPushing"))
print("handlePushMasters count:", c.count("handlePushMasters"))
print("clearbook_token count:", c.count("clearbook_token"))

if c.count("mastersPushing") >= 2 and c.count("handlePushMasters") >= 2:
    f.write_text(c, encoding='utf-8')
    print("WRITTEN OK")
else:
    print("MATCH FAILED - check the anchor strings exist in the file")
