import re

path = r"src\app\(app)\clients\[id]\client-page.tsx"
with open(path, encoding="utf-8") as f:
    content = f.read()

# Change 1: improve success message
old1 = '      setMastersResult({ ok: true, message: `created: ${data.created}, exists: ${data.already_exists}` })'
new1 = '''      const msg = data.errors > 0
        ? `${data.errors}/${data.total} failed: ${data.results?.[0]?.tally_response || "error"}`
        : `${data.created} created, ${data.already_exists} already exist`
      setMastersResult({ ok: data.errors === 0, message: msg })'''

# Change 2: add result span after button
old2 = '''                  {mastersPushing ? "Syncing..." : "Sync Masters"}
                </button>
                <button onClick={handleSaveTally}'''
new2 = '''                  {mastersPushing ? "Syncing..." : "Sync Masters"}
                </button>
                {mastersResult && (
                  <span style={{ fontSize: "12px", color: mastersResult.ok ? "#16a34a" : "#dc2626" }}>
                    {mastersResult.message}
                  </span>
                )}
                <button onClick={handleSaveTally}'''

assert old1 in content, "Change 1 not found"
assert old2 in content, "Change 2 not found"
content = content.replace(old1, new1).replace(old2, new2)
with open(path, "w", encoding="utf-8") as f:
    f.write(content)
print("Done")
