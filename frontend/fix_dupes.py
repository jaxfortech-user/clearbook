import pathlib

f = pathlib.Path('src/app/(app)/clients/[id]/client-page.tsx')
c = f.read_text(encoding='utf-8')

# Remove the untyped duplicate lines added by first patch run
c = c.replace(
    '  const [mastersPushing, setMastersPushing] = useState(false);\n  const [mastersResult, setMastersResult] = useState(null);\n  const [mastersPushing, setMastersPushing] = useState(false);\n  const [mastersResult, setMastersResult] = useState<{ ok: boolean; message: string } | null>(null);',
    '  const [mastersPushing, setMastersPushing] = useState(false);\n  const [mastersResult, setMastersResult] = useState<{ ok: boolean; message: string } | null>(null);'
)

f.write_text(c, encoding='utf-8')
print("Fixed" if c.count('mastersPushing') < 5 else "Still has dupes - check manually")
