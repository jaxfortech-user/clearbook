import pathlib

f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')

handler = """  async function handlePushMasters() {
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

"""

old = "  async function handleTestTally() {"
if old in c:
    c = c.replace(old, handler + old, 1)
    f.write_text(c, encoding="utf-8")
    print("WRITTEN OK")
    print("handlePushMasters count:", c.count("handlePushMasters"))
else:
    print("ANCHOR NOT FOUND")
