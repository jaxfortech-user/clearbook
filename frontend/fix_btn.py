import pathlib
f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')
old = '<button onClick={handlePushMasters} disabled={mastersPushing}'
new = '<button type="button" onClick={handlePushMasters} disabled={mastersPushing}'
c = c.replace(old, new)
f.write_text(c, encoding='utf-8')
print('Done:', c.count('handlePushMasters'))
