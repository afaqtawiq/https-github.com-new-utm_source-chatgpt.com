import sys, unicodedata
from fontTools.ttLib import TTFont
src, dst = sys.argv[1], sys.argv[2]
f = TTFont(src)
cmap = f.getBestCmap()
gsub = f['GSUB'].table
feat_map = {'<initial>': 'init', '<medial>': 'medi', '<final>': 'fina', '<isolated>': 'isol'}
def lookups(tag):
    out = []
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == tag:
            out += fr.Feature.LookupListIndex
    return sorted(set(out))
def single(glyph, tag):
    for li in lookups(tag):
        lk = gsub.LookupList.Lookup[li]
        for st in lk.SubTable:
            if lk.LookupType == 7: st = st.ExtSubTable
            if hasattr(st, 'mapping') and glyph in st.mapping:
                return st.mapping[glyph]
    return None
def liga(glyphs, tags):
    for tag in tags:
        for li in lookups(tag):
            lk = gsub.LookupList.Lookup[li]
            for st in lk.SubTable:
                if lk.LookupType == 7: st = st.ExtSubTable
                if hasattr(st, 'ligatures') and glyphs[0] in st.ligatures:
                    for lg in st.ligatures[glyphs[0]]:
                        if lg.Component == glyphs[1:]:
                            return lg.LigGlyph
    return None
added = 0
new = {}
for cp in list(range(0xFB50, 0xFDFF)) + list(range(0xFE70, 0xFEFF)):
    if cp in cmap: continue
    try: d = unicodedata.decomposition(chr(cp))
    except: continue
    if not d: continue
    parts = d.split()
    form = parts[0] if parts[0].startswith('<') else None
    bases = [int(x, 16) for x in (parts[1:] if form else parts)]
    if not all(b in cmap for b in bases): continue
    gl = [cmap[b] for b in bases]
    tag = feat_map.get(form)
    if len(gl) == 1:
        if tag == 'isol': g = single(gl[0], 'isol') or gl[0]
        elif tag: g = single(gl[0], tag)
        else: g = None
    else:
        # ligature (e.g. lam-alef): apply form to first component then ligate
        first = gl[0]
        if tag in ('fina', 'medi'):
            first = single(gl[0], 'medi' if tag=='fina' else 'medi') or gl[0]
        last = single(gl[-1], 'fina') or gl[-1]
        g = liga([first] + gl[1:-1] + [last], ['rlig', 'liga', 'calt']) or liga(gl, ['rlig','liga'])
    if g:
        new[cp] = g; added += 1
for t in f['cmap'].tables:
    if t.isUnicode():
        if t.format == 4 or t.format == 12:
            t.cmap.update(new)
f.save(dst)
print(src, 'added', added)
