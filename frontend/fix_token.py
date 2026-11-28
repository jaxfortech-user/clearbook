import pathlib
f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')
c = c.replace(
    'localStorage.getItem("token")',
    'localStorage.getItem("clearbook_token")'
)
f.write_text(c, encoding='utf-8')
print("Fixed:", c.count('clearbook_token'), "occurrences")
