"""Explicit, complete, reviewed page boundaries; no guessed invoice grouping."""
from pydantic import BaseModel, ConfigDict, Field

class PageRange(BaseModel):
    model_config=ConfigDict(extra='forbid')
    first:int=Field(ge=1,le=80)
    last:int=Field(ge=1,le=80)

def split_pdf(path,ranges):
    import pymupdf
    with pymupdf.open(path) as original:
        if original.is_encrypted or not 1<=len(original)<=80:
            raise ValueError('Use an unencrypted PDF with at most 80 pages')
        seen=[]
        for r in ranges:
            if r.last<r.first or r.last>len(original):raise ValueError('A page boundary is outside this document')
            seen+=list(range(r.first,r.last+1))
        if sorted(seen)!=list(range(1,len(original)+1)):
            raise ValueError('Reviewed boundaries must cover every page exactly once, without gaps or overlaps')
        outputs=[]
        for r in ranges:
            with pymupdf.open() as child:
                child.insert_pdf(original,from_page=r.first-1,to_page=r.last-1)
                outputs.append((f'{r.first}-{r.last}',child.tobytes(garbage=4,deflate=True,no_new_id=True)))
        return outputs
