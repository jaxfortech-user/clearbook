import pathlib, re

f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')

# Find the second handlePushMasters block and remove it
matches = [m.start() for m in re.finditer(r'  async function handlePushMasters\(\)', c)]
print("Found at:", matches)

if len(matches) == 2:
    start = matches[1]
    # Find the closing brace of this function (next top-level async function or closing of block)
    end = c.find('\n  async function ', start + 1)
    if end == -1:
        end = c.find('\n  return ', start + 1)
    block = c[start:end]
    print("Removing block starting with:", block[:80])
    c = c[:start] + c[end:]
    f.write_text(c, encoding='utf-8')
    print("Done. handlePushMasters count:", c.count('handlePushMasters'))
else:
    print("Expected 2, found", len(matches))
