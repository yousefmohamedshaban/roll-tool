# -*- coding: utf-8 -*-
"""أداة رصّ البورتريهات على الرول — مقاسات حرّة + رصّ موفّر للورق + PSD بطبقات + ألوان ICC.
التشغيل:  pip install pillow   ثم   python roll_tool.py
"""
import os, io, re, sys, base64, struct, zlib
from PIL import Image, ImageOps, ImageCms, ImageDraw, ImageChops
Image.MAX_IMAGE_PIXELS = None
K = 72 / 2.54
INTENTS = {'Perceptual': 0, 'Relative Colorimetric': 1, 'Saturation': 2, 'Absolute Colorimetric': 3}
import itertools
UID = itertools.count(1)
TR = getattr(Image, 'Transpose', Image).ROTATE_90      # تدوير 90° لليسار (رأس الصورة ناحية اليسار)
LZ = getattr(Image, 'Resampling', Image).LANCZOS
BPC = ImageCms.Flags.BLACKPOINTCOMPENSATION if hasattr(ImageCms, 'Flags') else ImageCms.FLAGS['BLACKPOINTCOMPENSATION']
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB'))


# ---------------- الرصّ (MaxRects، أسفل-يسار) ----------------
class Bin:
    def __init__(s, w, h):
        s.free, s.used = [(0, 0, w, h)], []

    def find(s, w, h, rot):
        best = None
        for fx, fy, fw, fh in s.free:
            for r, (a, b) in enumerate(((w, h), (h, w)) if rot else ((w, h),)):
                if a <= fw + 1e-9 and b <= fh + 1e-9:
                    sc = (round(fy + b, 6), round(fx, 6))
                    if best is None or sc < best[0]:
                        best = (sc, fx, fy, a, b, r)
        return best

    def place(s, x, y, w, h):
        nf = []
        for fx, fy, fw, fh in s.free:
            if x >= fx + fw - 1e-9 or x + w <= fx + 1e-9 or y >= fy + fh - 1e-9 or y + h <= fy + 1e-9:
                nf.append((fx, fy, fw, fh)); continue
            if x > fx: nf.append((fx, fy, x - fx, fh))
            if x + w < fx + fw: nf.append((x + w, fy, fx + fw - x - w, fh))
            if y > fy: nf.append((fx, fy, fw, y - fy))
            if y + h < fy + fh: nf.append((fx, y + h, fw, fy + fh - y - h))
        nf = list(set(nf))
        s.free = [a for k, a in enumerate(nf) if not any(
            k != j and a[0] >= b[0] - 1e-9 and a[1] >= b[1] - 1e-9 and a[0] + a[2] <= b[0] + b[2] + 1e-9
            and a[1] + a[3] <= b[1] + b[3] + 1e-9 for j, b in enumerate(nf))]


def _run(base, order, bw, bh, mg, gap, rot):
    bins = []
    for i, w, h in order:
        for b in bins:
            f = b.find(w, h, rot)
            if f: break
        else:
            b = Bin(bw, bh); bins.append(b); f = b.find(w, h, rot)
        _, fx, fy, a, bb, r = f
        b.place(fx, fy, a, bb)
        b.used.append((i, fx + mg, fy + mg, a - gap, bb - gap, r == 1))
    pages = [{'items': b.used, 'h': max(y + hh for _, x, y, ww, hh, _r in b.used) + mg} for b in bins]
    return (len(pages), sum(p['h'] for p in pages)), pages


def _prep(sizes, roll, gap, mg, maxh, rot):
    bw, bh = roll - 2 * mg + gap, maxh - 2 * mg + gap
    base = [(i, w + gap, h + gap) for i, (w, h) in enumerate(sizes)]
    for i, w, h in base:
        if not ((w <= bw + 1e-9 and h <= bh + 1e-9) or (rot and h <= bw + 1e-9 and w <= bh + 1e-9)):
            raise ValueError(f'الصورة {i+1} ({w-gap:g}×{h-gap:g} سم) أكبر من عرض الرول أو الصفحة.')
    return base, bw, bh


def _orders(base, auto, hint):
    keys = [None] + ([lambda t: t[1] * t[2], lambda t: t[2], lambda t: t[1], lambda t: max(t[1], t[2])] if auto else [])
    outs = [sorted(base, key=k, reverse=True) if k else list(base) for k in keys]
    if hint and sorted(hint) == list(range(len(base))):
        outs.append([base[i] for i in hint])
    return outs


# ---------------- رصّ الأعمدة المتبادلة (أشرطة أعمدة بدون فراغ، مقاسات متطابقة أو مختلطة) ----------------
import random, time
_COL = {}


E = 1e-9
def _classes(sizes):
    cl=[]  # list of [w,h,[ids]]
    for i,(w,h) in enumerate(sizes):
        for c in cl:
            if abs(c[0]-w)<1e-6 and abs(c[1]-h)<1e-6: c[2].append(i); break
        else: cl.append([w,h,[i]])
    return cl
def _pack_columns(sizes, roll, gap, mg, maxh, rot, iters=12, seed=1):
    """Band/column packing for mixed sizes. Returns list of pages ({'items':[(i,x,y,w,h,rotated)],'h':len}) or None."""
    cl=_classes(sizes)
    if len(cl)>6 or len(sizes)<2: return None
    inner=roll-2*mg
    types=[]  # (class idx, rotated, col width, per-image length)
    for k,(w,h,ids) in enumerate(cl):
        types.append((k,False,w,h))
        if rot and abs(w-h)>1e-6: types.append((k,True,h,w))   # rotated: width h, length w
    types=[t for t in types if t[2]<=inner+E]
    if not types: return None
    # enumerate maximal-ish compositions (multisets of types)
    minw=min(t[2] for t in types); comps=[]
    def dfs(start,cur,wsum):
        if cur and inner-wsum-gap<minw-E: comps.append(tuple(cur))   # cannot add another column
        for j in range(start,len(types)):
            nw=wsum+(gap if cur else 0)+types[j][2]
            if nw<=inner+E and len(cur)<10: cur.append(j); dfs(j,cur,nw); cur.pop()
    dfs(0,[],0.0)
    if len(comps)>20000: comps=random.Random(0).sample(comps,20000)
    def stack_len(lt,k): return k*lt+(k-1)*gap
    def build(rem, rnd, topk):
        """one greedy band choice given remaining counts per class. returns best candidates list."""
        cands=[]
        for comp in comps:
            if any(rem[types[j][0]]==0 for j in comp) and all(rem[types[j][0]]==0 for j in comp): continue
            Ls=set()
            for j in set(comp):
                t=types[j]; mx=min(rem[t[0]],12)
                for k in range(1,mx+1): Ls.add(round(stack_len(t[3],k),6))
            for L in Ls:
                supply=list(rem); cols=[]; used=0.0; cnt=0
                for j in comp:
                    t=types[j]; k=0
                    while k<supply[t[0]] and stack_len(t[3],k+1)<=L+E: k+=1
                    supply[t[0]]-=k; cols.append(k); used+=k*cl[t[0]][0]*cl[t[0]][1]; cnt+=k
                if cnt==0: continue
                maxL=max((stack_len(types[j][3],k) for j,k in zip(comp,cols) if k),default=0)
                area=inner*(maxL+gap)
                cands.append((area-used,-used,comp,tuple(cols),maxL))
        cands.sort(key=lambda c:(c[0]/(-c[1]),c[0]))
        return cands[:topk]
    best=None; t0=time.time(); rnd=random.Random(seed); it=0
    while True:
        rem=[len(c[2]) for c in cl]; plan=[]
        topk=1 if it==0 else 4
        while any(rem):
            cs=build(rem,rnd,topk)
            if not cs: plan=None; break
            ch=cs[0] if it==0 else rnd.choice(cs)
            _,_,comp,cols,L=ch; plan.append((comp,cols,L))
            for j,k in zip(comp,cols): rem[types[j][0]]-=k
        it+=1
        if plan:
            tot=sum(p[2]+gap for p in plan)
            if best is None or tot<best[0]: best=(tot,plan)
        if it>=iters: break
    if not best: return None
    # place
    pools=[list(c[2]) for c in cl]; pages=[]; items=[]; y=0.0
    def close():
        nonlocal items,y
        if items: pages.append({'items':items,'h':max(yy+hh for _,xx,yy,ww,hh,_r in items)+mg})
        items=[]; y=0.0
    for comp,cols,L in best[1]:
        if items and y+L+mg>maxh-mg+E: close()
        x=mg
        # order columns: same type together (already sorted by type idx)
        for j,k in zip(comp,cols):
            t=types[j]; cw,lt=t[2],t[3]
            for s in range(k):
                i=pools[t[0]].pop(0)
                items.append((i,x,mg+y+s*(lt+gap),cw,lt,t[1]))
            x+=cw+gap
        y+=L+gap
    close(); return pages



# ---------------- رص الصفوف بمجموعات عرض مظبوطة: أعمدة من مقاسات/اتجاهات مختلفة مجموع عرضها = عرض الرول، والفراغ تحت الأعمدة القصيرة يتملي ----------------
def _rowcombo(sizes, roll, gap, mg, rot, iters=6, seed=3, tol=4.0):
    """يرجع قائمة عناصر (i,x,y,w,h,rotated) في رول واحد طويل (y من الهامش)، أو None."""
    n = len(sizes)
    if n < 2 or n > 300: return None
    cl = _classes(sizes)
    if len(cl) > 12: return None
    inner = roll - 2 * mg
    bw = inner + gap
    types = []
    for k, (w, h, ids) in enumerate(cl):
        types.append((k, False, w, h))
        if rot and abs(w - h) > 1e-6: types.append((k, True, h, w))
    types = [t for t in types if t[2] <= inner + E]
    if not types: return None
    comps = []
    def dfs(start, cur, wsum):
        if cur and inner - wsum <= tol: comps.append(tuple(cur))
        for j in range(start, len(types)):
            nw = wsum + (gap if cur else 0) + types[j][2]
            if nw <= inner + E and len(cur) < 8: cur.append(j); dfs(j, cur, nw); cur.pop()
    dfs(0, [], 0.0)
    if not comps: return None
    rs = random.Random(0)
    if len(comps) > 1200: comps = rs.sample(comps, 1200)
    def sl(lt, k): return k * lt + (k - 1) * gap
    best = None
    for it in range(iters):
        rnd = random.Random(seed + it)
        rem = [list(c[2]) for c in cl]
        out = []; y = 0.0
        while any(rem):
            cnt = [len(r) for r in rem]
            cands = []
            for comp in comps:
                need = {}
                for j in comp: need[types[j][0]] = need.get(types[j][0], 0) + 1
                if any(cnt[k] < v for k, v in need.items()): continue
                Hs = set()
                for j in set(comp):
                    t = types[j]
                    for k in range(1, min(cnt[t[0]], 8) + 1): Hs.add(round(sl(t[3], k), 6))
                for H in sorted(Hs)[:9]:
                    sup = list(cnt); cols = []; used = 0.0; ok = True
                    for j in comp:
                        t = types[j]; k = 0
                        while k < sup[t[0]] and sl(t[3], k + 1) <= H + E: k += 1
                        if k == 0: ok = False; break
                        sup[t[0]] -= k; cols.append(k); used += k * cl[t[0]][0] * cl[t[0]][1]
                    if not ok: continue
                    Hm = max(sl(types[j][3], k) for j, k in zip(comp, cols))
                    cands.append((used / (bw * (Hm + gap)), comp, tuple(cols), Hm))
            if not cands:
                # مفيش مجموعة مظبوطة: رتّب الباقي في آخر الرول بأي مكان
                b = Bin(bw, 1e7)
                for (i, x, yy, w, h, r) in out: pass
                break
            cands.sort(key=lambda c: -c[0])
            top = cands[:6]
            scored = []
            for (sc, comp, cols, Hm) in top:
                b = Bin(bw, Hm + gap); items = []; sup = [list(r) for r in rem]; x = 0.0
                for j, k in zip(comp, cols):
                    t = types[j]
                    for q in range(k):
                        i = sup[t[0]].pop(0)
                        b.place(x, q * (t[3] + gap), t[2] + gap, t[3] + gap)
                        items.append((i, x + mg, q * (t[3] + gap), t[2], t[3], t[1]))
                    x += t[2] + gap
                # املا الفراغ تحت الأعمدة القصيرة بأكبر مقاس يدخل
                while True:
                    pool = sorted({tuple(sizes[i]) for r in sup for i in r}, key=lambda t: -t[0] * t[1])
                    pick = None
                    for (w, h) in pool:
                        f = b.find(w + gap, h + gap, rot)
                        if f: pick = (w, h, f); break
                    if not pick: break
                    w, h, f = pick
                    i = next(i for r in sup for i in r if tuple(sizes[i]) == (w, h))
                    for r in sup:
                        if i in r: r.remove(i); break
                    _, fx, fy, a_, bb, rr = f
                    b.place(fx, fy, a_, bb); items.append((i, fx + mg, fy, a_ - gap, bb - gap, rr == 1))
                H2 = max(yy + hh for (_i, _x, yy, ww, hh, _r) in items)
                used = sum(ww * hh for (_i, _x, yy, ww, hh, _r) in items)
                scored.append((used / (bw * (H2 + gap)), items, sup, H2))
            scored.sort(key=lambda c: -c[0])
            pick = scored[0] if it == 0 else rnd.choice(scored[:3])
            _, items, sup, H2 = pick
            for (i, x, yy, w, h, r) in items: out.append((i, x, mg + y + yy, w, h, r))
            rem = sup; y += H2 + gap
        else:
            L = y
            if best is None or L < best[0] - 1e-9: best = (L, out)
    return best[1] if best else None


_RC = {}


def rowcombo_pages(sizes, roll, gap, mg, maxh, rot, iters=6):
    k = (tuple(sizes), roll, gap, mg, maxh, rot)
    if k not in _RC or _RC[k][0] < iters:
        out = _rowcombo(sizes, roll, gap, mg, rot, iters)
        _RC[k] = (iters, _split_pages(out, maxh, mg) if out else None)
    return _RC[k][1]


def pack_columns(sizes, roll, gap, mg, maxh, rot, iters=4):
    """نتيجة مخزّنة (deterministic) عشان المعاينة والتصدير يطلعوا نفس الرصّ بالظبط."""
    k = (tuple(sizes), roll, gap, mg, maxh, rot)
    if k not in _COL or _COL[k][0] < iters:
        _COL[k] = (iters, _pack_columns(sizes, roll, gap, mg, maxh, rot, iters))
    return _COL[k][1]


def _split_pages(items, maxh, mg):
    """يقسّم رصّة طويلة لصفحات بدون ما يقطع صورة. None لو مفيش قطع مناسب."""
    items = sorted(items, key=lambda t: (t[2], t[1])); pages = []
    while items:
        s = min(t[2] for t in items) - mg
        top = max(t[2] + t[4] for t in items)
        if top - s + mg <= maxh + 1e-9: cut = top
        else:
            cut = None
            for c in sorted({t[2] + t[4] for t in items}, reverse=True):
                if c - s + mg > maxh + 1e-9: continue
                if any(t[2] < c - 1e-9 and t[2] + t[4] > c + 1e-9 for t in items): continue
                if not any(t[2] + t[4] <= c + 1e-9 for t in items): continue
                cut = c; break
            if cut is None: return None
        here = [t for t in items if t[2] + t[4] <= cut + 1e-9]
        items = [t for t in items if t[2] + t[4] > cut + 1e-9]
        pages.append({'items': [(i, x, y - s, w, h, r) for (i, x, y, w, h, r) in here], 'h': cut - s + mg})
    return pages


def _fill_holes(placed, rest, sizes, roll, gap, mg, rot, order):
    """الصور المتبقية (الأصغر) تتحط في أي فراغ متاح (آخر الأشرطة، الحواف، آخر الرول) بأفضل-مطابقة، وتمدّ الرول بس لو مفيش مكان."""
    bw = roll - 2 * mg + gap
    b = Bin(bw, 1e7); out = list(placed)
    for (i, x, y, w, h, r) in placed: b.place(x - mg, y - mg, w + gap, h + gap)
    for i in order:
        w, h = sizes[i]; f = b.find(w + gap, h + gap, rot)
        if not f: return None
        _, fx, fy, a_, bb, r = f
        b.place(fx, fy, a_, bb); out.append((i, fx + mg, fy + mg, a_ - gap, bb - gap, r == 1))
    return out


def _hybrid_candidates(sizes, roll, gap, mg, maxh, rot, iters):
    """جرّب: الأشرطة للمقاسات الكبيرة فقط (كل مجموعة من أكبر k مقاس + كل مقاس لوحده)، وبعدين املا الفراغات بالمقاسات الأصغر."""
    cl = _classes(sizes)
    if len(cl) < 2 or len(cl) > 6: return []
    byarea = sorted(range(len(cl)), key=lambda k: -cl[k][0] * cl[k][1])
    subsets = [tuple(byarea[:k]) for k in range(1, len(cl))] + ([(k,) for k in byarea] if iters >= 5 else [])
    subsets = list(dict.fromkeys(subsets)); res = []
    for sub in subsets:
        ids = [i for k in sub for i in cl[k][2]]
        rest = [i for k in range(len(cl)) if k not in sub for i in cl[k][2]]
        sub_sizes = [sizes[i] for i in ids]
        pg = _pack_columns(sub_sizes, roll, gap, mg, 1e7, rot, iters)
        if not pg: continue
        placed = [(ids[i], x, y, w, h, r) for p in pg for (i, x, y, w, h, r) in p['items']]
        for order in (sorted(rest, key=lambda i: -sizes[i][0] * sizes[i][1]), sorted(rest, key=lambda i: -max(sizes[i]))):
            out = _fill_holes(placed, rest, sizes, roll, gap, mg, rot, order)
            if out:
                pages = _split_pages(out, maxh, mg)
                if pages: res.append(pages)
    return res


_HY = {}


def hybrid_pages(sizes, roll, gap, mg, maxh, rot, iters=1):
    k = (tuple(sizes), roll, gap, mg, maxh, rot)
    if k not in _HY or _HY[k][0] < iters:
        best = None
        for pg in _hybrid_candidates(sizes, roll, gap, mg, maxh, rot, iters):
            t = sum(p['h'] for p in pg)
            if best is None or t < best[0] - 1e-9: best = (t, pg)
        _HY[k] = (iters, best[1] if best else None)
    return _HY[k][1]


# ---------------- بحث التوجيه: كل صورة طولي أو مقلوبة + ترتيب الصفوف (Skyline + hill-climbing) ----------------
def _skyline(items, W, m, g, rot=True, order=None):
    """items: list of (id,w,h) -> placements (id,x,y,w,h,rotated). Skyline bottom-left with gap g, margin m, best-fit by lowest top then least waste."""
    inner=W-2*m
    # skyline as list of (x,width,y)
    segs=[(0.0,inner,0.0)]
    out=[]
    seq=items if order is None else order
    for (i,w0,h0) in seq:
        best=None
        for r in ([False,True] if rot and abs(w0-h0)>E else [False]):
            w,h=(h0,w0) if r else (w0,h0)
            if w>inner+E: continue
            for si in range(len(segs)):
                x=segs[si][0]
                if x+w>inner+E: break
                # max y over covered segs
                y=0;cov=0;k=si
                while k<len(segs) and cov<w-E:
                    y=max(y,segs[k][2]); cov+=segs[k][1]; k+=1
                # waste under item
                wa=0;cov=0;k=si
                while k<len(segs) and cov<w-E:
                    sw=min(segs[k][1],w-cov); wa+=sw*(y-segs[k][2]); cov+=sw; k+=1
                # snap to right-edge flush bonus
                key=(round(y+h,4),round(wa,4),x)
                if best is None or key<best[0]: best=(key,x,y,w,h,r)
        if best is None: raise ValueError('image wider than roll')
        _,x,y,w,h,r=best
        out.append((i,m+x,y,w,h,r))
        # update skyline: occupy [x,x+w+g) at y+h+g
        nx0,nx1,ny=x,min(inner,x+w+g),y+h+g
        new=[]
        for (sx,sw,sy) in segs:
            a,b=sx,sx+sw
            if b<=nx0+E or a>=nx1-E: new.append((sx,sw,sy)); continue
            if a<nx0-E: new.append((a,nx0-a,sy))
            if b>nx1+E: new.append((nx1,b-nx1,sy))
        new.append((nx0,nx1-nx0,ny)); new.sort()
        mg=[]
        for s in new:
            if mg and abs(mg[-1][2]-s[2])<E and abs(mg[-1][0]+mg[-1][1]-s[0])<E: mg[-1]=(mg[-1][0],mg[-1][1]+s[1],s[2])
            else: mg.append(s)
        segs=mg
    return out

def _sky_len(its, roll, gap, mg):
    pl = _skyline(its, roll, mg, gap, rot=False)
    return max(y + h for (_i, _x, y, w, h, _r) in pl) if pl else 0, pl


def _orient_search(sizes, roll, gap, mg, maxh, rot, trials, seed=7):
    """يجرب توجيه كل صورة (طولي/مقلوبة) وترتيب الرص عشان أقصر رول. مثال: 12 صورة 31×41 على 147 سم: 125 سم -> 115 سم."""
    n = len(sizes)
    if n < 2 or n > 400: return None
    inner = roll - 2 * mg
    rnd = random.Random(seed)
    can = [rot and abs(sizes[i][0] - sizes[i][1]) > 1e-9 and sizes[i][1] <= inner + 1e-9 and sizes[i][0] <= 1e9 for i in range(n)]
    for (w, h) in sizes:
        if min(w, h) > inner + 1e-9: return None

    def dims(i, f):
        w, h = sizes[i]
        d = (h, w) if f else (w, h)
        return d
    def ok(i, f): return dims(i, f)[0] <= inner + 1e-9
    def ev(order, flips):
        its = [(i, dims(i, flips[i])[0], dims(i, flips[i])[1]) for i in order]
        return _sky_len(its, roll, gap, mg)
    idx = list(range(n)); best = None
    starts = [sorted(idx, key=lambda i: -sizes[i][0] * sizes[i][1]), sorted(idx, key=lambda i: -max(sizes[i])), idx[:]]
    for st in starts:
        for pat in (0, 1):
            fl = [False] * n if pat == 0 else [bool(can[i] and sizes[i][0] < sizes[i][1] and ok(i, True) and (k % 2)) for k, i in enumerate(idx)]
            fl = [f and can[i] and ok(i, True) for i, f in enumerate(fl)]
            L, pl = ev(st, fl)
            if best is None or L < best[0] - 1e-9: best = (L, st[:], fl[:], pl)
    cur = (best[0], best[1][:], best[2][:])
    for t in range(trials):
        o = cur[1][:]; fl = cur[2][:]
        r = rnd.random()
        if t < trials // 4:                            # بداية عشوائية: توجيه عشوائي وترتيب عشوائي
            o = idx[:]; rnd.shuffle(o)
            fl = [bool(can[i] and ok(i, True) and rnd.random() < rnd.choice((.25, .5, .75))) for i in range(n)]
        elif r < .4:
            i = rnd.randrange(n)
            if can[i] and ok(i, not fl[i]): fl[i] = not fl[i]
        elif r < .7:
            a, b = rnd.randrange(n), rnd.randrange(n); o[a], o[b] = o[b], o[a]
        else:
            a, b = rnd.randrange(n), rnd.randrange(n); o.insert(b, o.pop(a))
        L, pl = ev(o, fl)
        if L <= cur[0] + 1e-9 or t < trials // 4:
            if t >= trials // 4 or L < cur[0] + 1e-9 or L <= best[0] + 1e-9: cur = (L, o, fl)
        if L < best[0] - 1e-9: best = (L, o[:], fl[:], pl)
    out = [(i, x, y + mg, w, h, bool(fl_)) for (i, x, y, w, h, _r), fl_ in
           ((it, best[2][it[0]]) for it in best[3])]
    # فحص أمان: أي تداخل أو مخالفة للهامش/الفجوة -> نتجاهل النتيجة
    for a in range(len(out)):
        i1, x1, y1, w1, h1, _ = out[a]
        if x1 < mg - 1e-6 or x1 + w1 > roll - mg + 1e-6: return None
        for b in range(a + 1, len(out)):
            i2, x2, y2, w2, h2, _ = out[b]
            if x1 < x2 + w2 + gap - 1e-6 and x2 < x1 + w1 + gap - 1e-6 and y1 < y2 + h2 + gap - 1e-6 and y2 < y1 + h1 + gap - 1e-6:
                return None
    return _split_pages(out, maxh, mg)


_OR = {}


def orient_pages(sizes, roll, gap, mg, maxh, rot, trials=None):
    n = len(sizes)
    if trials is None: trials = max(150, min(1500, int(40000 / max(n, 1))))
    k = (tuple(sizes), roll, gap, mg, maxh, rot)
    if k not in _OR or _OR[k][0] < trials:
        _OR[k] = (trials, _orient_search(sizes, roll, gap, mg, maxh, rot, trials))
    return _OR[k][1]


def _pack_plain(sizes, roll, gap, mg, maxh, rot, auto, hint=None, deep=False):
    """يرجع (صفحات, نسبة الاستفادة). كل عنصر: (رقم, x, y, عرض, طول, مدوّر?) بالسنتيمتر."""
    base, bw, bh = _prep(sizes, roll, gap, mg, maxh, rot)
    best = None
    for order in _orders(base, auto, hint):
        cost, pages = _run(base, order, bw, bh, mg, gap, rot)
        if best is None or cost < best[0]: best = (cost, pages)
    pages = best[1] or [{'items': [], 'h': 2 * mg + 10}]
    try:
        cands = [pack_columns(sizes, roll, gap, mg, maxh, rot, 4), hybrid_pages(sizes, roll, gap, mg, maxh, rot, 1), orient_pages(sizes, roll, gap, mg, maxh, rot), rowcombo_pages(sizes, roll, gap, mg, maxh, rot)]
        for alt in cands:
            if alt and sum(p['h'] for p in alt) < sum(p['h'] for p in pages) - 1e-9: pages = alt
    except Exception: pass
    tot = roll * sum(p['h'] for p in pages)
    return pages, (sum(w * h for w, h in sizes) / tot if sizes else 0)



# ---------------- الرص بالأقسام: 4 أقسام حسب المقاس (الأكبر أولًا) + ملء الفراغات بأنسب مقاس من الأقسام اللي بعده ----------------
def _section_split(sizes):
    """يرجع قائمة أقسام، كل قسم قائمة أرقام صور: القسم1 = أكبر مقاسين، القسم2 = اللي بعدهم (3 مقاسات في الحالة العادية)،
    القسم3 = 31×41 (أو 30×40)، القسم4 = الأصغر (آخر 3 مقاسات). التصنيف حسب المقاس بغض النظر عن التدوير."""
    cl = {}
    for i, (w, h) in enumerate(sizes):
        k = (round(min(w, h) * 2) / 2, round(max(w, h) * 2) / 2)
        cl.setdefault(k, []).append(i)
    ks = sorted(cl, key=lambda k: -k[0] * k[1])
    mid = [k for k in ks if 29.5 <= k[0] <= 31.5 and 39.5 <= k[1] <= 41.5]
    if mid:
        a = min(k[0] * k[1] for k in mid)
        big = [k for k in ks if k not in mid and k[0] * k[1] > a]
        small = [k for k in ks if k not in mid and k[0] * k[1] <= a]
    else:
        half = (len(ks) + 1) // 2
        big, small = ks[:half], ks[half:]
    groups = [big[:2], big[2:], mid, small]
    return [[i for k in g for i in cl[k]] for g in groups if g]


_SEC = {}
_SECINFO = {}


def _sectioned(sizes, roll, gap, mg, maxh, rot, auto, keymode=0, modes=(0, 0, 0, 0)):
    secs = _section_split(sizes)
    if not secs: return None
    bw = roll - 2 * mg + gap
    remaining = set(range(len(sizes)))
    placed_all = []; y0 = 0.0          # y0 = بداية القسم داخل الرول (بدون الهامش)
    for si, ids in enumerate(secs):
        ids = [i for i in ids if i in remaining]
        if ids:
            is_mid = (si < len(secs) and all(29.5 <= min(sizes[i]) <= 31.5 and 39.5 <= max(sizes[i]) <= 41.5 for i in ids))
            sr = (rot or is_mid) if modes[si] == 0 else (True if modes[si] == 1 else False)
            pg, _ = _pack_plain([sizes[i] for i in ids], roll, gap, mg, 1e6, sr, auto)
            P = pg[0]
            items = [(ids[i], x, y, w, h, r) for (i, x, y, w, h, r) in P['items']]
            band = P['h'] - 2 * mg + gap               # الارتفاع الداخلي للقسم
            for i in ids: remaining.discard(i)
        else:
            items = []; band = 0
        if items:
            b = Bin(bw, band)
            for (i, x, y, w, h, r) in items: b.place(x - mg, y - mg, w + gap, h + gap)
            # املا الفراغ بأنسب مقاس من الأقسام اللي بعده: الأكبر مساحة اللي يدخل، لحد ما مفيش حاجة تدخل
            while True:
                cand = sorted({tuple(sizes[i]) for i in remaining}, key=(lambda t: -t[0] * t[1]) if keymode == 0 else ((lambda t: -max(t)) if keymode == 1 else (lambda t: -min(t))))
                pick = None
                for (w, h) in cand:
                    ok_rot = rot or (29.5 <= min(w, h) <= 31.5 and 39.5 <= max(w, h) <= 41.5)
                    f = b.find(w + gap, h + gap, ok_rot)
                    if f: pick = (w, h, f); break
                if not pick: break
                w, h, f = pick
                i = next(j for j in sorted(remaining) if tuple(sizes[j]) == (w, h))
                _, fx, fy, a_, bb, r = f
                b.place(fx, fy, a_, bb)
                items.append((i, fx + mg, fy + mg, a_ - gap, bb - gap, r == 1)); remaining.discard(i)
        for (i, x, y, w, h, r) in items: placed_all.append((i, x, y + y0, w, h, r))
        y0 += band if items else 0
    if remaining:
        return None
    return _split_pages(placed_all, maxh, mg)


def sectioned_pages(sizes, roll, gap, mg, maxh, rot, auto):
    k = (tuple(sizes), roll, gap, mg, maxh, rot, auto)
    if k not in _SEC:
        best = None; bl = None
        def L_(r): return sum(p['h'] for p in r) if r else None
        modes = [0, 0, 0, 0]
        for km in (0, 1, 2):
            r = _sectioned(sizes, roll, gap, mg, maxh, rot, auto, km, tuple(modes))
            if r and (best is None or L_(r) < bl - 1e-9): best, bl = r, L_(r); bkm = km
        # لكل قسم: جرّب اتجاه مختلف للصور (مدوّر/طولي) واختار اللي يدّي أقصر رول بعد ملء الفراغات وباقي الأقسام
        for si in range(4):
            for m in ((1, 2) if rot else (2,)):
                t = list(modes); t[si] = m
                r = _sectioned(sizes, roll, gap, mg, maxh, rot, auto, bkm, tuple(t))
                if r and L_(r) < bl - 1e-9: best, bl, modes = r, L_(r), t
        _SEC[k] = best
    return _SEC[k]



def waste_stats(pages, sizes, roll, gap, mg):
    """هدر حقيقي: المساحة الفاضية بعد استبعاد الفجوات المطلوبة والهوامش (كل صورة محسوبة بمقاسها + الفجوة)."""
    used = pad = tot = 0.0
    for P in pages:
        for (i, x, y, w, h, r) in P['items']:
            used += w * h; pad += (w + gap) * (h + gap)
        tot += (roll - 2 * mg + gap) * (P['h'] - 2 * mg + gap)
    L = sum(P['h'] for P in pages)
    return {'length': L, 'fill': used / (roll * L) if L else 0, 'waste': 1 - pad / tot if tot else 0}


def pack(sizes, roll, gap, mg, maxh, rot, auto, hint=None, deep=False):
    """الطريقة الوحيدة: أفضل نتيجة من كل الطرق (الرص العام + الرص بالأقسام، وأقصرهم هو اللي بيتنفّذ)."""
    pages, util = _pack_plain(sizes, roll, gap, mg, maxh, rot, auto, hint, deep)
    if sizes:
        try:
            alt = sectioned_pages(sizes, roll, gap, mg, maxh, rot, auto)
        except Exception:
            alt = None
        lp, ls = sum(p['h'] for p in pages), (sum(p['h'] for p in alt) if alt else None)
        _SECINFO['plain'], _SECINFO['sec'] = lp, ls
        if alt and ls <= lp * 1.003:
            pages = alt; _SECINFO['used'] = True
            util = sum(w * h for w, h in sizes) / (roll * ls)
        else:
            _SECINFO['used'] = False
    return pages, util


def improve(sizes, roll, gap, mg, maxh, rot, hint=None, secs=10, seed=1):
    """بحث محلي (hill climbing): يبدّل ترتيب الصور عشوائيًا ويحتفظ بأي ترتيب يعطي رولًا أقصر."""
    import random, time
    base, bw, bh = _prep(sizes, roll, gap, mg, maxh, rot)
    if len(base) < 2: return None, None
    rnd, t0 = random.Random(seed), time.time()
    cur, cc = None, None
    for order in _orders(base, True, hint):
        cost, _ = _run(base, order, bw, bh, mg, gap, rot)
        if cc is None or cost < cc: cur, cc = order, cost
    first = cc
    while time.time() - t0 < secs:
        o = list(cur); a, b = rnd.randrange(len(o)), rnd.randrange(len(o))
        if rnd.random() < .5: o[a], o[b] = o[b], o[a]
        else: o.insert(b, o.pop(a))
        cost, _ = _run(base, o, bw, bh, mg, gap, rot)
        if cost <= cc: cur, cc = o, cost
    return [t[0] for t in cur], (first, cc)


def _check_sizes(pages, sizes, roll, mg):
    """حارس المقاسات: الرص مسموح له يدوّر الصورة بس، وممنوع يغيّر مقاسها ولا بكسل.
    لو أي صورة اتحدد لها مقاس غير اللي المستخدم حدده، بنرفض بدل ما نطبع مقاس غلط."""
    inner = roll - 2 * mg
    for Pg in pages:
        for (i, x, y, w, h, r) in Pg['items']:
            if i >= len(sizes): continue
            sw, sh = sizes[i]
            ok = ((abs(w - sw) < 1e-6 and abs(h - sh) < 1e-6)
                  or (abs(w - sh) < 1e-6 and abs(h - sw) < 1e-6))
            if not ok:
                raise ValueError(f'الرص حاول يغيّر مقاس صورة {i+1} من {sw:g}×{sh:g} سم إلى {w:.2f}×{h:.2f} سم — '
                                 f'والبرنامج مابيغيّرش مقاسات الصور. قلّل عرض الرول أو زوّد الهوامش بشكل مناسب.')
            if w > inner + 1e-6 or h > inner + 1e-6:
                pass
    return pages


def pages_of(c, maxh=None):
    if c.get('comp'):
        return comp_pages(c)
    if c.get('chain'):
        return chain_pages(c)
    pages, util = pack(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'] if maxh is None else maxh,
                       c['rot'], c['auto'], c.get('hint'))
    return _check_sizes(pages, c['sizes'], c['roll'], c['mg']), util


# ---------------- اعمل المجمع: كذا صورة على كانفس واحد بمقاس يحدده المصمم ----------------
def comp_pages(c):
    """صفحة واحدة بعرض الكانفس وطوله، وكل صورة في مكانها بمقاسها — نفس شكل صفحات الرول
    (i, x, y, w, h, rot) بالسنتيمتر، فكل التصدير بيشتغل زي ما هو."""
    cw, ch = float(c['roll']), float(c['ch'])
    its = [(i, float(x), float(y), float(w), float(h), False) for (i, x, y, w, h) in c.get('citems', [])]
    if not its or cw <= 0 or ch <= 0:
        return [], 0.0
    used = 0.0
    for (i, x, y, w, h, _r) in its:                 # المساحة المغطاة من الكانفس (اللي برّه بيتقص)
        xa, ya, xb, yb = max(0.0, x), max(0.0, y), min(cw, x + w), min(ch, y + h)
        if xb > xa and yb > ya: used += (xb - xa) * (yb - ya)
    return [{'items': its, 'h': ch}], min(1.0, used / (cw * ch))


def comp_render(files, c):
    """الصورة النهائية بالدقة المختارة: كانفس أبيض (بلا حبر في CMYK) وكل صورة بمقاسها في مكانها."""
    mode, pp = c['mode'], snap_pp(c)
    W_, H_ = round(float(c['roll']) * pp), round(float(c['ch']) * pp)
    if W_ <= 0 or H_ <= 0:
        raise ValueError('مقاس الصورة النهائية صغير جدًا عند هذه الدقة.')
    if W_ * H_ * (4 if mode == 'CMYK' else 3) > 1.8e9:
        raise ValueError(f'الصورة النهائية ({W_}×{H_} بكسل) أكبر من أن تُرسم في الذاكرة. قلّل الدقة أو المقاس.')
    cv = Image.new(mode, (W_, H_), (0, 0, 0, 0) if mode == 'CMYK' else (255, 255, 255))
    for (i, x, y, w, h) in c.get('citems', []):
        im = prepared(files, i, c, False)
        sz = (max(1, round(w * pp)), max(1, round(h * pp)))
        cv.paste(im.resize(sz, LZ) if im.size != sz else im, (round(x * pp), round(y * pp)))
    return cv


def comp_to_file(files, c):
    """نسخة مؤقتة بلا فقد من الصورة المجمعة (PNG أو TIFF) بدقتها ومقاسها الحقيقي. ترجع (المسار, px, cm, dpi)."""
    out = comp_render(files, c)
    pp = snap_pp(c)
    dpi = max(1, round(pp * 2.54))
    name = f"comp_{next(UID)}"
    if out.mode == 'CMYK':
        f = os.path.join(_tmpdir(), name + '.tif'); kw = dict(compression='tiff_lzw')
    else:
        f = os.path.join(_tmpdir(), name + '.png'); kw = dict(compress_level=1)
    kw['dpi'] = (dpi, dpi)
    if c['dstbytes']: kw['icc_profile'] = c['dstbytes']
    out.save(f, **kw)
    return f, out.size, (float(c['roll']), float(c['ch'])), dpi     # المقاس اللي المصمم كتبه بالظبط


# ---------------- اقتراح توزيعات جاهزة للصورة النهائية: ملي الكانفس بأقل فراغ ----------------
def _comp_area(items):
    return sum(w * h for (i, x, y, w, h) in items)


def _comp_ok(items, cw, ch):
    """كل صورة كاملة جوه الورقة، ومفيش تراكب، ومفيش قص."""
    for (i, x, y, w, h) in items:
        if w <= 0 or h <= 0: return False
        if x < -1e-6 or y < -1e-6 or x + w > cw + 1e-6 or y + h > ch + 1e-6: return False
    for a in range(len(items)):
        for b in range(a + 1, len(items)):
            _, x1, y1, w1, h1 = items[a]; _, x2, y2, w2, h2 = items[b]
            if min(x1 + w1, x2 + w2) - max(x1, x2) > 1e-6 and min(y1 + h1, y2 + h2) - max(y1, y2) > 1e-6:
                return False
    return True


def _comp_parts(n, m):
    """كل تقسيمات n صور على m صفوف (أو أعمدة) بترتيبها."""
    if m <= 0 or n < m: return []
    if m == 1: return [(n,)]
    out = []
    for first in range(1, n - m + 2):
        for rest in _comp_parts(n - first, m - 1):
            out.append((first,) + rest)
    return out


def _comp_bands(sizes, cw, ch, parts, vert=False):
    """صفوف (أو أعمدة) كل واحد بارتفاع/عرض موحّد بياخد عرض/طول الورقة بالكامل،
    والفراغ الباقي بيتوزّع بالتساوي: فوق وبين الصفوف وتحت — مش على ناحية واحدة."""
    n = len(sizes)
    if sum(parts) != n or min(parts) < 1: return None
    groups, k = [], 0
    for c in parts:
        groups.append(list(range(k, k + c))); k += c
    asp = [sizes[i][0] / sizes[i][1] for i in range(n)]
    m = len(groups)
    out = []
    if not vert:
        hh = [cw / sum(asp[i] for i in g) for g in groups]        # ارتفاع الصف لو ملي العرض
        tot = sum(hh)
        if tot <= ch:
            gap = (ch - tot) / (m + 1.0)                          # فراغ متساوي بين الصفوف
            y = gap
            for gi, g in enumerate(groups):
                x = (cw - sum(asp[i] * hh[gi] for i in g)) / 2.0
                for i in g:
                    wi = asp[i] * hh[gi]
                    out.append((i, x, y, wi, hh[gi])); x += wi
                y += hh[gi] + gap
        else:
            k2 = ch / tot                                         # لازم يتصغّروا شوية عشان يدخلوا
            y = 0.0
            for gi, g in enumerate(groups):
                hi = hh[gi] * k2
                x = (cw - sum(asp[i] * hi for i in g)) / 2.0
                for i in g:
                    wi = asp[i] * hi
                    out.append((i, x, y, wi, hi)); x += wi
                y += hi
        return out
    ww = [ch / sum(1.0 / asp[i] for i in g) for g in groups]      # عرض العمود لو ملي الطول
    tot = sum(ww)
    if tot <= cw:
        gap = (cw - tot) / (m + 1.0)
        x = gap
        for gi, g in enumerate(groups):
            y = (ch - sum(ww[gi] / asp[i] for i in g)) / 2.0
            for i in g:
                hi = ww[gi] / asp[i]
                out.append((i, x, y, ww[gi], hi)); y += hi
            x += ww[gi] + gap
    else:
        k2 = cw / tot
        x = 0.0
        for gi, g in enumerate(groups):
            wi = ww[gi] * k2
            y = (ch - sum(wi / asp[i] for i in g)) / 2.0
            for i in g:
                hi = wi / asp[i]
                out.append((i, x, y, wi, hi)); y += hi
            x += wi
    return out


def _comp_grid(sizes, cw, ch, cols, rows):
    """شبكة متساوية؛ الصف الأخير لو ناقص بيتوزّع على العرض كله عشان الفراغ مايتكدّسش في ناحية."""
    n = len(sizes)
    if cols < 1 or rows < 1 or cols * rows < n: return None
    out, i = [], 0
    for r in range(rows):
        k = min(cols, n - i)
        if k <= 0: break
        chgt = ch / rows
        cwid = cw / float(cols) if k == cols else cw / float(k)
        for j in range(k):
            a = sizes[i + j][0] / sizes[i + j][1]
            w = min(cwid, chgt * a); h = w / a
            out.append((i + j, j * cwid + (cwid - w) / 2.0, r * chgt + (chgt - h) / 2.0, w, h))
        i += k
    return out


def comp_layouts(sizes, cw, ch, count=14, seed=1):
    """توزيعات جاهزة بالمقاس المطلوب: التغطية هي الأساس — الصفوف والأعمدة بتاخد الورقة بالكامل،
    والصور كلها كاملة بنسبها من غير أي قص، والفراغ بيتوزّع بالتساوي. ترجع الأكثر تغطية الأول."""
    n = len(sizes)
    if n == 0 or cw <= 0 or ch <= 0: return []
    cands, seen = [], set()

    def add(items, kind):
        if not items or len(items) != n: return
        x0 = min(x for (i, x, y, w, h) in items); y0 = min(y for (i, x, y, w, h) in items)
        bw = max(x + w for (i, x, y, w, h) in items) - x0
        bh = max(y + h for (i, x, y, w, h) in items) - y0
        dx, dy = (cw - bw) / 2.0 - x0, (ch - bh) / 2.0 - y0      # توسيط الكتلة: الفراغ يتوزّع على الجانبين
        if abs(dx) > 1e-9 or abs(dy) > 1e-9:
            items = [(i, x + dx, y + dy, w, h) for (i, x, y, w, h) in items]
        if not _comp_ok(items, cw, ch): return
        sig = tuple(sorted((i, round(x, 1), round(y, 1), round(w, 1), round(h, 1)) for (i, x, y, w, h) in items))
        if sig in seen: return
        seen.add(sig)
        sw = sum(w for (i, x, y, w, h) in items)
        nw = sum(sizes[i][0] for (i, x, y, w, h) in items)
        cands.append(dict(items=items, fill=min(1.0, _comp_area(items) / (cw * ch)),
                          scale=(sw / nw if nw > 0 else 1.0), kind=kind))

    for m in range(1, min(4, n) + 1):                              # صفوف / أعمدة بأي تقسيمة
        for parts in _comp_parts(n, m):
            add(_comp_bands(sizes, cw, ch, parts, False), 'صفوف')
            add(_comp_bands(sizes, cw, ch, parts, True), 'أعمدة')
    for cols in range(1, min(5, n) + 1):                           # شبكات متساوية
        add(_comp_grid(sizes, cw, ch, cols, (n + cols - 1) // cols), 'شبكة')
    if not cands: return []

    cands.sort(key=lambda d: -d['fill'])
    best = cands[0]['fill']
    if best >= 0.85:                                               # اللي أقل من 85% مايتعرضش
        keep = [c for c in cands if c['fill'] >= 0.85 - 1e-9]
    else:                                                          # مفيش توزيع بيملا الورقة
        keep = [c for c in cands if c['fill'] >= best - 0.03]
    out, per = [], {}
    for c in keep:                                                 # تنويع الشكل مش نسخ متكررة
        if per.get(c['kind'], 0) >= 8: continue
        per[c['kind']] = per.get(c['kind'], 0) + 1
        out.append(c)
        if len(out) >= count: break
    return out


# ---------------- رص السلاسل: كل صورتين (وش وضهر) وحدة واحدة فوق بعض على ورق بمقاس ثابت ----------------
def _chain_fit(sw, sh, uw, uh, gap, mg):
    """كم وحدة تدخل في الورقة: أعمدة × صفوف."""
    cols = int((sw - 2 * mg + gap + 1e-9) // (uw + gap))
    rows = int((sh - 2 * mg + gap + 1e-9) // (uh + gap))
    return max(0, cols), max(0, rows)


def chain_pages(c):
    """الصور بتيجي بالترتيب: الأولى وش السلسلة والتانية ضهرها، والاتنين فوق بعض في وحدة واحدة،
    والوحدات بتترص على ورق بمقاس ثابت (c['roll'] عرض × c['sheet_h'] طول)، وبتكمل على أوراق تانية.
    نفس شكل صفحات الرول: (i, x, y, w, h, rot) بالسنتيمتر + طول الورقة، فكل التصدير بيشتغل زي ما هو."""
    sw, sh = float(c['roll']), float(c['sheet_h'])
    iw, ih = float(c['img'][0]), float(c['img'][1])
    gap, mg, pgap = float(c['gap']), float(c['mg']), float(c.get('pairgap', 0.0))
    n = int(c.get('nimg', 0))
    units = (n + 1) // 2
    if units <= 0:
        return [], 0.0
    uw, uh = iw, 2 * ih + pgap
    best = None
    for rot in ((False, True) if c['rot'] else (False,)):
        w, h = (uh, uw) if rot else (uw, uh)
        if w > sw - 2 * mg + 1e-9 or h > sh - 2 * mg + 1e-9:
            continue
        cols, rows = _chain_fit(sw, sh, w, h, gap, mg)
        if cols * rows <= 0:
            continue
        key = (cols * rows, -rows, 0 if not rot else 1)      # أكثر وحدات في الورقة، وبعدين صفوف أقل، وبعدين بدون تدوير
        if best is None or key > best[0]:
            best = (key, rot, w, h, cols, rows)
    if best is None:
        raise ValueError('مقاس الصورة أكبر من الورقة — كبّر مقاس الورق أو صغّر مقاس الصورة.')
    _k, rot, w, h, cols, rows = best
    pages, u = [], 0
    while u < units:
        items = []
        for rr in range(rows):
            for cc in range(cols):
                if u >= units:
                    break
                x = mg + cc * (w + gap)
                y = mg + rr * (h + gap)
                i1 = 2 * u
                if rot:
                    items.append((i1, x, y, ih, iw, True))
                    if i1 + 1 < n:
                        items.append((i1 + 1, x + ih + pgap, y, ih, iw, True))
                else:
                    items.append((i1, x, y, iw, ih, False))
                    if i1 + 1 < n:
                        items.append((i1 + 1, x, y + ih + pgap, iw, ih, False))
                u += 1
        pages.append({'items': items, 'h': sh, 'cols': cols, 'rows': rows})
    used = sum(wa * ha for P in pages for (_i, _x, _y, wa, ha, _r) in P['items'])
    return pages, (used / (sw * sh * len(pages)) if pages else 0.0)


def chain_info(c):
    """ملخّص للعرض: عدد الوحدات، الوحدات في الورقة، عدد الأوراق، وهل الوحدة مدوّرة."""
    n = int(c.get('nimg', 0))
    units = (n + 1) // 2
    pages, util = chain_pages(c)
    per = (pages[0].get('cols', 0) * pages[0].get('rows', 0)) if pages else 0
    rot = bool(pages and pages[0]['items'] and pages[0]['items'][0][5])
    return dict(units=units, per_sheet=per, sheets=len(pages), rot=rot, util=util, odd=(n % 2 == 1))


# ---------------- الصور والألوان ----------------
def to_rgb(im):
    if 'A' in im.getbands():
        im = im.convert('RGBA')
        bg = Image.new('RGB', im.size, (255, 255, 255)); bg.paste(im, mask=im.split()[3]); return bg
    return im.convert('RGB')


def open_img(p):
    im = Image.open(p)
    icc = im.info.get('icc_profile')
    im = ImageOps.exif_transpose(im)
    return (im if im.mode in ('RGB', 'CMYK') else to_rgb(im)), icc


def convert(im, icc, c):
    src = None
    if icc:
        try: src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        except Exception: src = None
    if im.mode == 'CMYK' and src is None:
        im = im.convert('RGB')
    if c['dst'] is None:
        return im.convert(c['mode'])
    return ImageCms.profileToProfile(im, src or SRGB, c['dst'], renderingIntent=c['intent'],
                                     outputMode=c['mode'], flags=BPC if c['bpc'] else 0)


def img_info(p, fb_ppcm):
    """(بكسل العرض, بكسل الطول, سم العرض, سم الطول, تخمين?, dpi) — المقاس = بكسل ÷ dpi المخزّن في الصورة × 2.54."""
    im = Image.open(p)
    w, h = im.size
    d = im.info.get('dpi')
    try: d = (float(d[0]), float(d[1])) if d else None
    except Exception: d = None
    if d and im.format == 'JPEG':
        # Pillow يرجّع 72 افتراضي لو الملف فيه EXIF من غير دقة. الدقة تتصدّق بس لو مكتوبة فعلًا (JFIF بوحدة أو EXIF XResolution)
        try: ex = im.getexif()
        except Exception: ex = {}
        if not (im.info.get('jfif_unit') in (1, 2) or ex.get(282) or ex.get(283)): d = None
    dx, dy = (d[0], d[1]) if d and min(d) >= 10 else (None, None)
    if im.getexif().get(274, 1) in (5, 6, 7, 8):
        w, h, dx, dy = h, w, dy, dx
    def sn(v):
        r = round(v * 2) / 2
        return r if abs(v - r) <= 0.05 else v      # 10.01 → 10، 60.99 → 61 (فرق التقريب من البكسل)
    if dx:
        return w, h, sn(w / dx * 2.54), sn(h / dy * 2.54), False, dx
    return w, h, sn(w / fb_ppcm), sn(h / fb_ppcm), True, None


def prepared(files, i, c, rot):
    im, icc = open_img(files[i])
    im = convert(im, icc, c)
    return im.transpose(TR) if rot else im


def snap_pp(c):
    """JPG/PNG/TIFF/PSD تخزّن الدقة كرقم صحيح تقريبًا؛ نثبّت الدقة على أقرب dpi صحيح عشان المقاس الفعلي يطلع مطابق بالظبط."""
    return max(1, round(c['ppcm'] * 2.54)) / 2.54


def jpeg(im, q):
    b = io.BytesIO(); im.save(b, 'JPEG', quality=q, subsampling=0); return b.getvalue()


# ---------------- التصدير ----------------
def export_pdf(out, files, c):
    pages, _ = pages_of(c, min(c['maxh'], 508.0))      # حد صفحة PDF = 14400 نقطة = 508 سم
    pdf, off = bytearray(b'%PDF-1.4\n'), {}

    def put(n, d, st=None):
        off[n] = len(pdf); pdf.extend(f'{n} 0 obj\n{d}'.encode())
        if st is not None:
            pdf.extend(b'\nstream\n'); pdf.extend(st); pdf.extend(b'\nendstream')
        pdf.extend(b'\nendobj\n')

    nc = 4 if c['mode'] == 'CMYK' else 3
    nid = 3
    if c['dstbytes']:
        put(3, f"<< /N {nc} /Length {len(c['dstbytes'])} >>", c['dstbytes']); cs, nid = '[/ICCBased 3 0 R]', 4
    else:
        cs = '/DeviceCMYK' if nc == 4 else '/DeviceRGB'
    dec = ' /Decode [1 0 1 0 1 0 1 0]' if nc == 4 else ''
    pc = []
    for P in pages:
        ph, cont, names = P['h'] * K, '', []
        for (i, x, y, w, h, rot) in P['items']:
            im = prepared(files, i, c, rot); st = jpeg(im, c['q'])
            put(nid, f'<< /Type /XObject /Subtype /Image /Width {im.width} /Height {im.height} /ColorSpace {cs} '
                     f'/BitsPerComponent 8 /Filter /DCTDecode{dec} /Length {len(st)} >>', st)
            cont += f'q {w*K:.4f} 0 0 {h*K:.4f} {x*K:.4f} {ph-(y+h)*K:.4f} cm /I{nid} Do Q\n'
            names.append(nid); nid += 1
        if c['cut']:
            cont += '0.5 G 0.3 w\n' + ''.join(f'{x*K:.4f} {ph-(y+h)*K:.4f} {w*K:.4f} {h*K:.4f} re S\n'
                                              for (_, x, y, w, h, _r) in P['items'])
        pc.append((cont, names, ph))
    base, kids = nid, []
    for k, (cont, names, ph) in enumerate(pc):
        pid = base + 2 * k
        xo = ' '.join(f'/I{n} {n} 0 R' for n in names)
        put(pid, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {c['roll']*K:.4f} {ph:.4f}] "
                 f"/Resources << /XObject << {xo} >> >> /Contents {pid+1} 0 R >>")
        put(pid + 1, f'<< /Length {len(cont)} >>', cont.encode()); kids.append(f'{pid} 0 R')
    put(2, f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>")
    put(1, '<< /Type /Catalog /Pages 2 0 R >>')
    N = base + 2 * len(pc) - 1
    xr = len(pdf)
    pdf.extend(f'xref\n0 {N+1}\n0000000000 65535 f \n'.encode())
    for n in range(1, N + 1):
        pdf.extend(f'{off[n]:010d} 00000 n \n'.encode())
    pdf.extend(f'trailer\n<< /Size {N+1} /Root 1 0 R >>\nstartxref\n{xr}\n%%EOF'.encode())
    open(out, 'wb').write(pdf)


def export_svg(out, files, c, page=None):
    if c['mode'] != 'RGB':
        raise ValueError('SVG يدعم RGB فقط. للـ CMYK استخدم PSD أو PDF.')
    P = page if page is not None else pages_of(c, 1e5)[0][0]
    m = lambda v: f'{v*10:.3f}'
    body, cut = '', ''
    for (i, x, y, w, h, rot) in P['items']:
        b64 = base64.b64encode(jpeg(prepared(files, i, c, rot), c['q'])).decode()
        body += (f'<image id="foto-{i+1}" x="{m(x)}" y="{m(y)}" width="{m(w)}" height="{m(h)}" '
                 f'preserveAspectRatio="none" xlink:href="data:image/jpeg;base64,{b64}"/>\n')
        cut += f'<rect x="{m(x)}" y="{m(y)}" width="{m(w)}" height="{m(h)}"/>'
    if c['cut']:
        body += f'<g id="cutlines" fill="none" stroke="#888" stroke-width="0.25">{cut}</g>'
    open(out, 'w', encoding='utf-8').write(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{m(c["roll"])}mm" height="{m(P["h"])}mm" viewBox="0 0 {m(c["roll"])} {m(P["h"])}">'
        f'<rect width="100%" height="100%" fill="#fff"/>\n{body}</svg>')


def export_raster(base, fmt, files, c):
    mode, pp = c['mode'], snap_pp(c)
    if fmt == 'PNG' and mode == 'CMYK':
        raise ValueError('PNG لا يدعم CMYK. اختر TIFF أو JPG.')
    ext = {'JPG': 'jpg', 'TIFF': 'tif', 'PNG': 'png'}[fmt]
    pages, _ = pages_of(c, min(c['maxh'], 30000.0 / c['ppcm']))      # الصورة المسطحة بتتبني في الذاكرة: حد 30000 بكسل
    for n, P in enumerate(pages, 1):
        W_, H_ = round(c['roll'] * pp), round(P['h'] * pp)
        if fmt == 'JPG' and max(W_, H_) > 65500:
            raise ValueError(f'الصفحة {n} ({W_}×{H_} بكسل) أكبر من حد JPG (65500 بكسل). استخدم TIFF أو PSD أو قلّل الدقة.')
        if W_ * H_ * (4 if mode == 'CMYK' else 3) > 1.8e9:
            raise ValueError(f'الصفحة {n} ({W_}×{H_} بكسل) أكبر من أن تُرسم في الذاكرة. استخدم PSD/PDF أو قلّل الدقة.')
        cv = Image.new(mode, (W_, H_), (0, 0, 0, 0) if mode == 'CMYK' else (255, 255, 255))
        for (i, x, y, w, h, rot) in P['items']:
            im = prepared(files, i, c, rot)
            sz = (round(w * pp), round(h * pp))
            if im.size != sz:
                k = min(sz[0] / float(im.size[0]), sz[1] / float(im.size[1]))     # من غير أي تمدد: الصورة تتحط بنسبها
                if abs(k - 1.0) > 1e-6:
                    im = im.resize((max(1, round(im.size[0] * k)), max(1, round(im.size[1] * k))), LZ)
                px_ = round(x * pp) + (sz[0] - im.size[0]) // 2
                py_ = round(y * pp) + (sz[1] - im.size[1]) // 2
                cv.paste(im, (px_, py_))
            else:
                cv.paste(im, (round(x * pp), round(y * pp)))
        if c['cut']:
            d = ImageDraw.Draw(cv); col = (0, 0, 0, 110) if mode == 'CMYK' else (136, 136, 136)
            for (_, x, y, w, h, _r) in P['items']:
                d.rectangle([round(x * pp), round(y * pp), round((x + w) * pp) - 1, round((y + h) * pp) - 1], outline=col)
        kw = {'dpi': (round(pp * 2.54), round(pp * 2.54))}
        if c['dstbytes']: kw['icc_profile'] = c['dstbytes']
        if fmt == 'JPG': kw.update(quality=c['q'], subsampling=0)
        if fmt == 'TIFF':
            kw['compression'] = c.get('tiffc', 'tiff_lzw')
            if kw['compression'] == 'jpeg': kw['quality'] = c['q']
            else: kw['tiffinfo'] = {317: 2}      # Predictor=2 (horizontal differencing): نفس اللي فوتوشوب بيستخدمه مع LZW/ZIP، بيصغّر الصور كتير
        cv.save(f'{base}-{n}.{ext}', {'JPG': 'JPEG', 'TIFF': 'TIFF', 'PNG': 'PNG'}[fmt], **kw)
        del cv


# ---------------- PSD بطبقات (كل صورة طبقة مستقلة) ----------------
def _chan(bd, comp):
    if comp == 0:
        return struct.pack('>H', 0) + bd.tobytes()
    w, h = bd.size   # ZIP مع prediction: فرق كل بكسل عن السابق في نفس السطر (كما يكتبه فوتوشوب)
    d = ImageChops.subtract_modulo(bd, ImageChops.offset(bd, 1, 0)); d.paste(bd.crop((0, 0, 1, h)), (0, 0))
    return struct.pack('>H', 3) + zlib.compress(d.tobytes(), 6)


def _rec(t, l, b, r, chs, name, Q, ids=None):
    ids = ids if ids is not None else list(range(len(chs)))
    out = struct.pack('>iiiiH', t, l, b, r, len(chs))
    for k, cd in zip(ids, chs):
        out += struct.pack('>h', k) + Q(len(cd))
    nm = re.sub(r'[^A-Za-z0-9_. -]', '_', name)[:30].encode()
    pn = bytes([len(nm)]) + nm; pn += b'\0' * ((-len(pn)) % 4)
    extra = struct.pack('>II', 0, 0) + pn
    return out + b'8BIMnorm' + bytes([255, 0, 0, 0]) + struct.pack('>I', len(extra)) + extra


_RUN = re.compile(rb'(.)\1{2,}', re.S)


def rle_row(b):
    """PackBits قياسي (نفس اللي فوتوشوب بيكتبه): تكرار >=3 بايت يتضغط، والباقي literal بحد أقصى 128."""
    out = bytearray(); pos = 0

    def lit(s_, e_):
        while s_ < e_:
            k = min(128, e_ - s_); out.append(k - 1); out.extend(b[s_:s_ + k]); s_ += k
    for m in _RUN.finditer(b):
        s_, e_ = m.span(); lit(pos, s_); n = e_ - s_; v = b[s_]
        while n > 0:
            k = min(128, n)
            if k == 1: out.append(0); out.append(v)
            else: out.append(257 - k); out.append(v)
            n -= k
        pos = e_
    lit(pos, len(b))
    return bytes(out)


def _plane_rle(raw, w, h, cb):
    """يرجع (بيانات القناة بعد رأس الضغط) لو الـRLE أصغر من الخام، وإلا None. cb = حجم عدّاد السطر (2 PSD / 4 PSB)."""
    fmt = '>I' if cb == 4 else '>H'
    rows = [rle_row(raw[y * w:(y + 1) * w]) for y in range(h)]
    tot = sum(len(r) for r in rows) + h * cb
    if tot >= len(raw) * 0.97: return None
    return b''.join(struct.pack(fmt, len(r)) for r in rows) + b''.join(rows)


def export_psd(base, files, c, comp=0):
    """PSD/PSB: 8-bit، RGB أو CMYK، كل صورة طبقة مستقلة بقناة شفافية، من غير طبقة خلفية.
    الضغط: PackBits (RLE) القياسي لكل قناة لو بيصغّرها فعلًا، وإلا Raw. الصورة المدمجة نفس الكلام (RLE كله أو Raw كله).
    ممنوع ZIP. الصورة المدمجة بتتكتب شريحة شريحة من ملف مؤقت (الذاكرة قليلة).
    PSB تلقائيًا لو أي بُعد > 30000 بكسل أو الحجم > ~1.8 جيجا. c['lite']=True: صورة مدمجة بيضاء (الملف أصغر بكتير، الطبقات سليمة)."""
    import tempfile
    mode, pp = c['mode'], snap_pp(c)
    nch = 4 if mode == 'CMYK' else 3
    lite = bool(c.get('lite'))
    pages, _ = pages_of(c)
    outs = []
    for n, P in enumerate(pages, 1):
        W_, H_ = round(c['roll'] * pp), round(P['h'] * pp)
        if W_ > 300000 or H_ > 300000:
            raise ValueError('أبعاد الصفحة أكبر من حد PSB (300000 بكسل). قلّل الدقة أو أقصى طول للصفحة.')
        est = W_ * H_ * nch + sum(round(w * pp) * round(h * pp) * (nch + 1) for (_i, _x, _y, w, h, _r) in P['items']) + 200000
        big = W_ > 30000 or H_ > 30000 or est > 1.8e9      # أسوأ حالة (Raw) عشان الحد مضمون
        cb = 4 if big else 2
        cfmt = '>I' if big else '>H'
        Q = lambda v: struct.pack('>Q' if big else '>I', v)
        raw_t = tempfile.TemporaryFile(); enc_t = tempfile.TemporaryFile()
        lay, recs = [], []
        try:
            for (i, x, y, w, h, rot) in P['items']:
                l, t = round(x * pp), round(y * pp)
                r, b = min(W_, l + round(w * pp)), min(H_, t + round(h * pp))
                im = prepared(files, i, c, rot)
                if im.size != (r - l, b - t): im = im.resize((r - l, b - t), LZ)
                w_, h_ = r - l, b - t
                planes = list(im.split())
                if mode == 'CMYK': planes = [bd.point(lambda v: 255 - v) for bd in planes]   # PSD يخزّن CMYK معكوسًا
                roffs, chans = [], []
                # قناة الشفافية: ثابتة 255 => RLE سطر واحد متكرر
                ar = rle_row(b'\xff' * w_)
                ad = struct.pack('>H', 1) + b''.join(struct.pack(cfmt, len(ar)) for _ in range(h_)) + ar * h_
                ao = enc_t.tell(); enc_t.write(ad); chans.append((ao, len(ad)))
                for bd in planes:
                    raw = bd.tobytes(); roffs.append(raw_t.tell()); raw_t.write(raw)
                    rl = _plane_rle(raw, w_, h_, cb)
                    o = enc_t.tell()
                    if rl is None: d = struct.pack('>H', 0) + raw
                    else: d = struct.pack('>H', 1) + rl
                    enc_t.write(d); chans.append((o, len(d)))
                lay.append((t, l, b, r, roffs, chans, f'{i+1}_{os.path.splitext(os.path.basename(files[i]))[0]}'))
                del im, planes
            ids = [-1] + list(range(nch)); infolen = 2
            for (t, l, b, r, roffs, chans, name) in lay:
                rec = struct.pack('>iiiiH', t, l, b, r, nch + 1)
                for k, (o, ln) in zip(ids, chans): rec += struct.pack('>h', k) + Q(ln)
                nm = re.sub(r'[^A-Za-z0-9_. -]', '_', name)[:30].encode()
                pn = bytes([len(nm)]) + nm; pn += b'\0' * ((-len(pn)) % 4)
                extra = struct.pack('>II', 0, 0) + pn
                rec += b'8BIMnorm' + bytes([255, 0, 0, 0]) + struct.pack('>I', len(extra)) + extra
                recs.append(rec); infolen += len(rec) + sum(ln for _o, ln in chans)
            pad = (-infolen) % 4; infolen += pad
            lsec_len = (8 if big else 4) + infolen + 4
            dpi = int(round(pp * 2.54) * 65536)
            res = b'8BIM' + struct.pack('>H', 0x3ED) + b'\0\0' + struct.pack('>I', 16) + struct.pack('>IHHIHH', dpi, 1, 1, dpi, 1, 1)
            if c['dstbytes']:
                ic = c['dstbytes'] + (b'\0' if len(c['dstbytes']) % 2 else b'')
                res += b'8BIM' + struct.pack('>H', 0x40F) + b'\0\0' + struct.pack('>I', len(c['dstbytes'])) + ic
            path = f'{base}-{n}.' + ('psb' if big else 'psd')
            CH = 1 << 22

            def copy(f, src, off, ln):
                src.seek(off)
                while ln > 0:
                    d = src.read(min(CH, ln)); f.write(d); ln -= len(d)

            def band_rows(k, y0, y1):
                band = Image.new('L', (W_, y1 - y0), 255)
                if not lite:
                    for (t, l, b, r, roffs, chans, name) in lay:
                        ya, yb = max(y0, t), min(y1, b)
                        if ya >= yb: continue
                        w_ = r - l
                        raw_t.seek(roffs[k] + (ya - t) * w_)
                        band.paste(Image.frombytes('L', (w_, yb - ya), raw_t.read(w_ * (yb - ya))), (l, ya - y0))
                return band
            BH = 128
            with open(path, 'wb') as f:
                f.write(b'8BPS' + struct.pack('>H', 2 if big else 1) + b'\0' * 6 + struct.pack('>HIIHH', nch, H_, W_, 8, 4 if nch == 4 else 3))
                f.write(struct.pack('>I', 0) + struct.pack('>I', len(res)) + res)
                f.write(Q(lsec_len) + Q(infolen) + struct.pack('>h', len(recs)))
                for rec in recs: f.write(rec)
                for (t, l, b, r, roffs, chans, name) in lay:
                    for o, ln in chans: copy(f, enc_t, o, ln)
                f.write(b'\0' * pad + struct.pack('>I', 0))
                # الصورة المدمجة: RLE (كل القنوات) لو أصغر من Raw، وإلا Raw
                start = f.tell()
                f.write(struct.pack('>H', 1)); cpos = f.tell()
                f.write(b'\0' * (nch * H_ * cb))
                counts = []; tot = 0
                for k in range(nch):
                    for y0 in range(0, H_, BH):
                        y1 = min(H_, y0 + BH); data = band_rows(k, y0, y1).tobytes()
                        for yy in range(y1 - y0):
                            rr = rle_row(data[yy * W_:(yy + 1) * W_]); counts.append(len(rr)); tot += len(rr); f.write(rr)
                if tot + nch * H_ * cb < nch * H_ * W_ * 0.97:
                    f.seek(cpos)
                    for i0 in range(0, len(counts), 65536):
                        f.write(b''.join(struct.pack(cfmt, v) for v in counts[i0:i0 + 65536]))
                    f.seek(0, 2)
                else:
                    f.seek(start); f.truncate(); f.write(struct.pack('>H', 0))
                    for k in range(nch):
                        for y0 in range(0, H_, BH):
                            f.write(band_rows(k, y0, min(H_, y0 + BH)).tobytes())
            outs.append(path)
        finally:
            raw_t.close(); enc_t.close()
    return outs


# ---------------- أداة الفريم ----------------
FRAMEDIR = {'p': None}
PENDING = []                      # صور متأطرة جاهزة مستنية تتضم لأداة الرص
COMP_PENDING = []                 # صور مجمعة جاهزة مستنية تتضم لأداة الفريم
STATE = {'sync': None, 'sync_frame': None, 'open_roll': None, 'open_frame': None, 'open_chain': None,
         'open_comp': None, 'go': None, 'home': None,
         'info': {'roll': None, 'frame': None, 'chain': None, 'comp': None}}


def _tmpdir():
    """فولدر مؤقت للصور المتأطرة، بيتمسح لوحده لما البرنامج يقفل."""
    if FRAMEDIR['p'] is None:
        import tempfile, atexit, shutil
        FRAMEDIR['p'] = tempfile.mkdtemp(prefix='rolltool_frames_')
        atexit.register(lambda: shutil.rmtree(FRAMEDIR['p'], ignore_errors=True))
    return FRAMEDIR['p']


def frame_fill(mode, rgb, icc=None):
    """لون الفريم بصيغة الصورة: RGB عادي، وCMYK محوّل ببروفايل الصورة لو موجود."""
    r, g, b = rgb
    if mode != 'CMYK': return (r, g, b)
    if icc:
        try:
            dst = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            return tuple(ImageCms.profileToProfile(Image.new('RGB', (1, 1), (r, g, b)), SRGB, dst,
                                                   renderingIntent=1, outputMode='CMYK').getpixel((0, 0)))
        except Exception:
            pass
    return (255 - r, 255 - g, 255 - b, 0)


def frame_add(im, t_px, rgb, icc=None, size=None):
    """الفريم بيبقى جوه المقاس: الصورة الناتجة بنفس مقاس الدخل (اللي المستخدم كتبه/جاية بيه)،
    والصورة نفسها بتصغر بنسبة واحدة عشان تدخل في (المقاس − 2×التخانة) من غير أي قص ولا تمدد،
    والفريم بيتحط في الهامش عند الحرف الخارجي — مش بيترسم فوق الصورة."""
    t_px = int(round(t_px))
    W, H = (int(size[0]), int(size[1])) if size else im.size
    if t_px <= 0:
        raise ValueError('تخانة الفريم لازم تكون أكبر من صفر.')
    if 2 * t_px >= min(W, H):
        raise ValueError(f'التخانة كبيرة على المقاس: 2×{t_px} بكسل لازم تكون أقل من أصغر ضلع ({min(W, H)} بكسل). قلّل التخانة.')
    iw, ih = W - 2 * t_px, H - 2 * t_px
    if iw < 1 or ih < 1:
        raise ValueError('الصورة هتطلع أقل من بكسل واحد بعد الفريم. قلّل التخانة أو زوّد الدقة.')
    out = Image.new(im.mode, (W, H), frame_fill(im.mode, rgb, icc))
    sw, sh = im.size
    if sw < 1 or sh < 1:
        raise ValueError('الصورة الأصلية فاضية.')
    k = min(iw / float(sw), ih / float(sh))
    nw, nh = max(1, int(round(sw * k))), max(1, int(round(sh * k)))
    if nw > iw: nw = iw
    if nh > ih: nh = ih
    if nw < 1 or nh < 1:
        raise ValueError('الصورة هتطلع أقل من بكسل واحد بعد الفريم. قلّل التخانة أو زوّد الدقة.')
    t = im.resize((nw, nh), LZ) if (nw, nh) != im.size else im
    out.paste(t, ((W - nw) // 2, (H - nh) // 2))
    return out

def frame_tpx(t_cm, dpi, fb_ppcm):
    """التخانة بالبكسل من دقة الصورة نفسها (نفس معالجة الرول)، والدقة الافتراضية لو الملف بلا dpi."""
    ppcm = (dpi / 2.54) if dpi else fb_ppcm
    return max(0, int(round(float(t_cm) * ppcm)))


def framed(path, t_cm, rgb, fb_ppcm):
    """يفتح الصورة ويحوّطها بالفريم. المقاس النهائي هو نفس مقاس الصورة اللي جاية (مش بيكبر).
    يرجع (الصورة, icc, px, cm, dpi)."""
    im, icc = open_img(path)
    pw, ph, cw, ch, guess, dpi_ = img_info(path, fb_ppcm)
    out = frame_add(im, frame_tpx(t_cm, dpi_, fb_ppcm), rgb, icc)
    return out, icc, out.size, (cw, ch), dpi_

def frame_to_file(path, t_cm, rgb, fb_ppcm):
    """نسخة مؤقتة بلا فقد من الصورة بعد الفريم (PNG أو TIFF) بدقتها. ترجع (المسار, px, cm, dpi)."""
    out, icc, px, cm, dpi_ = framed(path, t_cm, rgb, fb_ppcm)
    dpi = round(dpi_) if dpi_ else max(1, round(fb_ppcm * 2.54))
    name = f"{os.path.splitext(os.path.basename(path))[0]}_frame_{next(UID)}"
    if out.mode == 'CMYK':
        f = os.path.join(_tmpdir(), name + '.tif'); kw = dict(compression='tiff_lzw')
    else:
        f = os.path.join(_tmpdir(), name + '.png'); kw = dict(compress_level=1)
    kw['dpi'] = (dpi, dpi)
    if icc: kw['icc_profile'] = icc
    out.save(f, **kw)
    return f, px, cm, dpi


def frame_save(path, t_cm, rgb, fb_ppcm, folder, quality=95):
    """يحفظ الصورة المتأطرة في فولدر بنفس صيغة الأصل (JPEG بجودة 95، TIFF بضغط LZW، والباقي PNG)."""
    out, icc, px, cm, dpi_ = framed(path, t_cm, rgb, fb_ppcm)
    dpi = round(dpi_) if dpi_ else max(1, round(fb_ppcm * 2.54))
    stem = os.path.splitext(os.path.basename(path))[0]
    ext = os.path.splitext(path)[1].lower()
    kw = {'dpi': (dpi, dpi)}
    if icc: kw['icc_profile'] = icc
    if ext in ('.jpg', '.jpeg'):
        f = os.path.join(folder, stem + '_frame.jpg'); kw.update(quality=quality, subsampling=0)
    elif ext in ('.tif', '.tiff'):
        f = os.path.join(folder, stem + '_frame.tif'); kw['compression'] = 'tiff_lzw'
    else:
        f = os.path.join(folder, stem + '_frame.png'); kw['compress_level'] = 6
    out.save(f, **kw)
    return f, px, cm


# ---------------- تحديد زي فوتوشوب في قوايم الصور ----------------
def sel_click(sel, anchor, i, n, ctrl=False, shift=False):
    """منطق التحديد: كليك عادي = الصورة لوحدها، Ctrl+كليك = زوّد أو شيل،
    Shift+كليك = المدى من آخر صورة اتحددت (ومع Ctrl بيتضاف للموجود).
    ترجع (المجموعة الجديدة, الـanchor الجديد)."""
    sel = set(sel)
    if i is None or i < 0 or i >= n:
        return (sel if (ctrl or shift) else set()), anchor
    if anchor is not None and (anchor < 0 or anchor >= n): anchor = None
    if shift and anchor is not None:
        rng = set(range(min(anchor, i), max(anchor, i) + 1))
        return ((sel | rng) if ctrl else rng), anchor
    if ctrl:
        sel.symmetric_difference_update({i})
        return sel, i
    return {i}, i


def sel_bind(lb, on_delete=None):
    """يركّب التحديد على القايمة: كليك عادي / Ctrl+كليك / Shift+كليك / Ctrl+A / Delete."""
    anchor = [None]

    def click(e):
        n = lb.size()
        lb.focus_set()                     # عشان Delete وCtrl+A يشتغلوا بعد الكليك
        i = lb.nearest(e.y) if n else None
        if i is not None:
            b = lb.bbox(i)
            if b is None or not (b[1] <= e.y <= b[1] + b[3]): i = None
        if i is None:
            if not (e.state & 0x5): lb.selection_clear(0, 'end')
            return 'break'
        s_, a_ = sel_click(lb.curselection(), anchor[0], i, n, bool(e.state & 0x4), bool(e.state & 0x1))
        lb.selection_clear(0, 'end')
        for k in sorted(s_): lb.selection_set(k)
        anchor[0] = a_
        return 'break'

    def all_(_e=None):
        if lb.size():
            lb.selection_set(0, 'end'); lb.activate(0); lb.focus_set()
        return 'break'

    lb.bind('<Button-1>', click)
    lb.bind('<Control-a>', all_); lb.bind('<Control-A>', all_)
    if on_delete is not None:
        lb.bind('<Delete>', lambda e: (on_delete(e), 'break')[-1])
    return lb


# ---------------- الواجهة ----------------
def roll_app(root):
    import tkinter as tk
    from tkinter import ttk, filedialog as fd, simpledialog as sd
    from PIL import ImageTk
    root.title('رصّ البورتريهات على الرول')
    # شريط التنقل: رجوع للرئيسية من غير ما البرنامج يقفل — الشغل اللي هنا بيفضل زي ما هو
    _nav = ttk.Frame(root, padding=(8, 5))
    _nav.pack(side='top', fill='x')
    ttk.Button(_nav, text='⌂  الرئيسية', command=lambda: STATE['home']()).pack(side='right', padx=(0, 6))
    ttk.Label(_nav, text='⌂ الرئيسية ترجّعك تختار الأداة التانية — الشغل اللي هنا محفوظ زي ما هو',
              foreground='#6b7280').pack(side='right', padx=6)
    files, meta, refs, hits, hint = [], [], [], [], [None]
    stage = []                                   # صور متحمّلة لسه ما اترصّتش: dict(p=المسار, m=بيانات الصورة)
    STATE['info']['roll'] = lambda: (len(files), len(stage))
    root.geometry('1300x820')
    try: root.state('zoomed')
    except Exception: pass
    prof = {'p': None}
    cache = {'disp': {}, 'photo': {}, 'sig': None, 'busy': False}
    V = {k: tk.StringVar(value=v) for k, v in dict(roll='147', gap='0.5', mg='0.5', maxh='100000', res='150', unit='dpi (بكسل/بوصة)',
         mode='RGB', intent='Relative Colorimetric', q='95', tiffc='LZW (بدون فقد)').items()}
    B = {k: tk.BooleanVar(value=v) for k, v in dict(cut=False, bpc=True, proof=True, auto=True, lite=False).items()}
    st, sm, pl = tk.StringVar(), tk.StringVar(), tk.StringVar(value='(sRGB المدمج)')
    LC = tk.Canvas(root, width=370, highlightthickness=0)
    LS = ttk.Scrollbar(root, orient='vertical', command=LC.yview)
    LC.configure(yscrollcommand=LS.set); LS.pack(side='right', fill='y'); LC.pack(side='right', fill='y')
    Lf = ttk.Frame(LC, padding=8); LC.create_window((0, 0), window=Lf, anchor='nw')
    Lf.bind('<Configure>', lambda e: LC.configure(scrollregion=LC.bbox('all'), width=Lf.winfo_reqwidth()))
    Mf = ttk.Frame(root); Mf.pack(side='left', fill='both', expand=True)
    r = [0]

    def row(lbl, w):
        ttk.Label(Lf, text=lbl, anchor='e').grid(row=r[0], column=1, sticky='e', padx=4, pady=2); w.grid(row=r[0], column=0, sticky='we'); r[0] += 1

    def ent(lbl, k):
        e = ttk.Entry(Lf, textvariable=V[k], width=14, justify='right'); row(lbl, e)
        e.bind('<FocusOut>', lambda _e: refresh()); e.bind('<Return>', lambda _e: refresh())

    def cmb(lbl, k, vals):
        w = ttk.Combobox(Lf, textvariable=V[k], values=vals, state='readonly', width=22); row(lbl, w)
        def cb(_e):
            if k == 'mode':
                prof['p'] = None; pl.set('(sRGB المدمج)' if V['mode'].get() == 'RGB' else '(لا يوجد — غير مُدار)')
            refresh()
        w.bind('<<ComboboxSelected>>', cb)

    def chk(lbl, k):
        ttk.Checkbutton(Lf, text=lbl, variable=B[k], command=lambda: refresh()).grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1

    def btn(lbl, fn):
        ttk.Button(Lf, text=lbl, command=fn).grid(row=r[0], column=0, columnspan=2, sticky='we', pady=1); r[0] += 1

    def ppcm_now():
        res = float(V['res'].get())
        return res / 2.54 if V['unit'].get().startswith('dpi') else res

    def cfg():
        c = dict(roll=float(V['roll'].get()), gap=float(V['gap'].get()), mg=float(V['mg'].get()), maxh=min(float(V['maxh'].get()), 299000.0 / max(ppcm_now(), 1e-6)),
                 cut=B['cut'].get(), mode=V['mode'].get(), bpc=B['bpc'].get(), rot=True, auto=B['auto'].get(),
                 intent=INTENTS[V['intent'].get()], q=max(50, min(100, int(V['q'].get()))), dst=None, dstbytes=None,
                 sizes=[m['cm'] for m in meta], ppcm=ppcm_now(), hint=hint[0],
                 tiffc='jpeg' if V['tiffc'].get().startswith('JPEG') else ('tiff_adobe_deflate' if V['tiffc'].get().startswith('ZIP') else 'tiff_lzw'), lite=B['lite'].get())
        if c['ppcm'] <= 0 or c['roll'] <= 0:
            raise ValueError('أدخل قيمًا صحيحة.')
        if prof['p']:
            d = ImageCms.getOpenProfile(prof['p']); need = 'CMYK' if c['mode'] == 'CMYK' else 'RGB'
            if d.profile.xcolor_space.strip() != need:
                raise ValueError(f'ملف ICC المختار ليس {need}. اختر ملفًا مناسبًا لوضع الإخراج.')
            c['dst'], c['dstbytes'] = d, open(prof['p'], 'rb').read()
        elif c['mode'] == 'RGB':
            c['dst'], c['dstbytes'] = SRGB, SRGB.tobytes()
        return c

    def disp(t, icc, c, uid):
        k = (uid, c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
        d = cache['disp']
        if k not in d:
            if len(d) > 400: d.clear()
            d[k] = disp_raw(t, icc, c)
        return d[k]

    def disp_raw(t, icc, c):
        try:
            if B['proof'].get():
                o = convert(t, icc, c)
                if c['dst'] is not None:
                    return ImageCms.profileToProfile(o, c['dst'], SRGB, renderingIntent=1, outputMode='RGB')
                return o.convert('RGB')
            return convert(t, icc, dict(c, mode='RGB', dst=SRGB))
        except Exception:
            return t.convert('RGB')

    def show(t):
        tx.configure(state='normal'); tx.delete('1.0', 'end'); tx.insert('1.0', t, 'r'); tx.configure(state='disabled')

    def rowtxt(i, m):
        return (f"{i+1}. {m['name']} — {m['cm'][0]:.2f}×{m['cm'][1]:.2f} سم ({m['px'][0]}×{m['px'][1]} بكسل"
                + (f" @{float(m['dpi']):g}dpi" if m.get('dpi') else '') + ')'
                + (' ⚠ بلا dpi' if m['guess'] else (' ⚠ dpi افتراضي؟' if m.get('dpi') in (72, 96) else '')))

    def draw_list():
        """قايمة الصور: المرصوصة الأول، وبعدها اللي مستنية «ابدأ الرص» بعلامة ⏳."""
        lb.delete(0, 'end')
        for i, m in enumerate(meta):
            lb.insert('end', rowtxt(i, m))
        for j, it in enumerate(stage):
            lb.insert('end', '⏳ ' + rowtxt(len(meta) + j, it['m']))

    def get(i):
        """رقم الصف في القايمة -> بيانات الصورة (مرصوصة أو مستنية)."""
        return meta[i] if i < len(meta) else stage[i - len(meta)]['m']

    def refresh(*_, _force=False):
        try: return refresh_(*_, _force=_force)
        except Exception as ex_:
            cache['sig'] = None; st.set('⚠ خطأ في المعاينة: ' + repr(ex_))
            try: show('⚠ خطأ في المعاينة: ' + repr(ex_))
            except Exception: pass

    def refresh_(*_, _force=False):
        try:
            c = cfg()
            sig = repr((sorted((k, str(v)) for k, v in c.items() if k not in ('dst', 'dstbytes')), prof['p'], B['proof'].get(),
                        [(m['uid'], m['cm']) for m in meta]))
            if sig == cache['sig'] and not _force: return
            pages, util = pages_of(c)
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        cache['sig'] = sig
        PV, dpi, warn, nch = 780 / c['roll'], c['ppcm'] * 2.54, [], (4 if c['mode'] == 'CMYK' else 3)
        txt = (f"الدقة: {dpi:.2f} dpi = {c['ppcm']:.2f} بكسل/سم (1 بوصة = 2.54 سم)  |  الألوان: {c['mode']} — "
               + (os.path.basename(prof['p']) if prof['p'] else ('sRGB' if c['mode'] == 'RGB' else 'غير مُدار')))
        if c['mode'] == 'CMYK' and not prof['p']:
            txt += '\n⚠ لا يوجد ملف ICC: تحويل بسيط غير مضبوط. اختر ملف المعمل.'
        txt += f"\nالحجم الخام التقريبي: {c['roll']*100*c['ppcm']**2*nch/1e6:.0f} ميجا لكل متر طولي (قبل الضغط) — يتضاعف مع زيادة الدقة تربيعيًا"
        if meta:
            lo = min(range(len(meta)), key=lambda k: meta[k]['px'][0] / meta[k]['cm'][0])
            txt += f"\nأقل دقة فعلية بين الصور: {meta[lo]['px'][0]/meta[lo]['cm'][0]*2.54:.0f} dpi (صورة {lo+1}) — رفع الدقة فوقها يكبّر الملف بدون أي جودة إضافية"
            if dpi < meta[lo]['px'][0] / meta[lo]['cm'][0] * 2.54 * 0.98:
                txt += (f"\n⚠ الدقة المختارة للتصدير {dpi:.0f} dpi أقل من دقة الصور ({meta[lo]['px'][0]/meta[lo]['cm'][0]*2.54:.0f} dpi) — "
                        f"التصدير هيصغّرها ويفقد تفاصيل. اطلع «الدقة» أو دوس «اضبط الدقة على أقل دقة فعلية للصور».")
        if files:
            ws = waste_stats(pages, c['sizes'], c['roll'], c['gap'], c['mg'])
            txt += (f"\nالاستفادة من الورق: {util*100:.1f}%  |  طول الرول المستخدم (مجموع أطوال الصفحات): {sum(p['h'] for p in pages):.1f} سم"
                    f"  |  الهدر الفعلي (بعد الفجوات والهوامش): {ws['waste']*100:.1f}%")
            txt += f"\nالمرصوص: {len(files)} صورة" + (f"  |  مستني «ابدأ الرص»: {len(stage)} صورة (مش داخلة في الأرقام اللي فوق)" if stage else '')
            _bw = c['roll'] - 2 * c['mg']
            txt += (f"\nأقصى عرض للصورة على الرول: {_bw:.2f} سم (عرض الرول {c['roll']:g} − الهوامش {2*c['mg']:g})")
            for _i, _m in enumerate(meta):
                _w, _h = _m['cm']
                _long, _short = max(_w, _h), min(_w, _h)
                if _short <= _bw + 1e-9 < _long <= c['roll'] + 1e-9 and _long + 2 * c['mg'] > c['roll'] + 1e-9:
                    txt += (f"\n⚠ صورة {_i+1} طولها {_long:g} سم محتاجة عرض {_long + 2 * c['mg']:g} سم مع الهامش عشان تتدوّر وتاخد العرض كله، "
                            f"والرول عرضه {c['roll']:g} سم — فبتترص طولية وفيه فراغ على الجنب. "
                            f"قلّل الهامش لـ {max(0.0, (c['roll'] - _long) / 2):g} سم أو أقل، أو خلّي عرض الرول {_long + 2 * c['mg']:g} سم على الأقل.")
                    break
            _pl = sorted({(round(w, 2), round(h, 2)) for P_ in pages for (i, x, y, w, h, r) in P_['items']})
            _set = sorted({(round(m['cm'][0], 2), round(m['cm'][1], 2)) for m in meta})
            _bad = [t for t in _pl if t not in _set and (t[1], t[0]) not in _set]
            if _bad:
                txt += f"\n⚠ في صور اترصّت بمقاس غير اللي اتحدد: {_bad} — التصدير هيطلع بالمقاس ده. راجع المقاسات."
            elif _pl:
                _rot = all(t not in _set and (t[1], t[0]) in _set for t in _pl)
                txt += ("\n✔ كل صورة اترصّت بمقاسها اللي اتحدد: " + '، '.join(f'{a:g}×{b:g} سم' for (a, b) in _set)
                        + (' (مدوّرة 90° على الرول عشان تستغل العرض)' if _rot else ''))
            if _SECINFO.get('sec') is not None:
                txt += f"\nالرص بالأقسام: {_SECINFO['sec']:.1f} سم | الرص العادي: {_SECINFO['plain']:.1f} سم → المستخدم: " + ("بالأقسام" if _SECINFO.get('used') else "العادي (أقصر)")
            if c['maxh'] < float(V['maxh'].get()) - 1e-6:
                txt += f"\n⚠ أقصى طول للصفحة اتقلّل لـ {c['maxh']:.0f} سم (حد PSB = 300000 بكسل عند هذه الدقة)"
        raws = [c['roll'] * c['ppcm'] * P['h'] * c['ppcm'] * nch / 1e6 for P in pages]
        if len(pages) <= 4:
            for n, (P, rw) in enumerate(zip(pages, raws), 1):
                txt += (f"\nصفحة {n}: {c['roll']:g} × {P['h']:.1f} سم = {round(c['roll']*c['ppcm'])} × {round(P['h']*c['ppcm'])} بكسل"
                        f" (خام ≈ {rw:.0f} ميجا قبل الضغط)")
        else:
            txt += (f"\nعدد الصفحات: {len(pages)} — أطولها {max(P['h'] for P in pages):.0f} سم — "
                    f"الحجم الخام الكلي ≈ {sum(raws)/1000:.1f} جيجا قبل الضغط")
        cv.delete('all'); refs.clear(); hits.clear(); yo = 0
        draw_list()
        for P in pages:
            cv.create_rectangle(0, yo * PV, c['roll'] * PV, (yo + P['h']) * PV, fill='white', outline='')
            for (i, x, y, w, h, rot) in P['items']:
                m = meta[i]
                pk = (m['uid'], rot, round(w * PV), round(h * PV), c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
                ph_ = cache['photo'].get(pk)
                try:
                    if ph_ is None:
                        t, icc_ = prev_src(m, round(w * PV), round(h * PV), rot)
                        t = disp(t, icc_, c, m['uid'])
                        t = t.convert('RGB').resize((max(1, round(w * PV)), max(1, round(h * PV))))
                        ph_ = ImageTk.PhotoImage(t)
                        if len(cache['photo']) > 600: cache['photo'].clear()
                        cache['photo'][pk] = ph_
                    refs.append(ph_)
                    cv.create_image(x * PV, (y + yo) * PV, image=ph_, anchor='nw')
                except Exception as ex_:
                    warn.append(f"⚠ تعذّرت معاينة صورة {i+1}: {ex_}")
                cv.create_rectangle(x * PV, (y + yo) * PV, (x + w) * PV, (y + yo + h) * PV, outline='#999')
                cv.create_rectangle(x * PV, (y + yo) * PV, x * PV + 24, (y + yo) * PV + 20, fill='#222', outline='')
                cv.create_text(x * PV + 12, (y + yo) * PV + 10, text=str(i + 1), fill='white')
                hits.append((i, x * PV, (y + yo) * PV, (x + w) * PV, (y + yo + h) * PV))
                ar = (m['px'][0] / m['px'][1]) / (m['cm'][0] / m['cm'][1])
                if abs(ar - 1) > 0.02:
                    warn.append(f"⚠ صورة {i+1}: نسبة أبعادها لا تطابق المقاس المُدخل (ستتمدد وتتشوّه)")
                e = (m['px'][1] if rot else m['px'][0]) / w
                if e < c['ppcm'] * 0.999:
                    warn.append(f"⚠ صورة {i+1}: دقتها {e*2.54:.0f} dpi أقل من المطلوب {dpi:.0f} (ستُكبَّر)")
            yo += P['h'] + 4
        cv.configure(scrollregion=(0, 0, 780, max(yo * PV, 10)))
        cv.xview_moveto(0); cv.yview_moveto(0)
        show(txt + (f'\n⚠ {len(warn)} تحذير:\n' + '\n'.join(warn) if warn else ''))

    def prev_src(m, tw, th_, rot):
        """صورة المعاينة: من المصغّرة لو كفاية، وإلا من الملف الأصلي بالمقاس اللي هيتعرض بيه فعلاً —
        عشان اللي بيشوفه على الشاشة يبقى هو نفسه اللي بيتصدّر."""
        if max(tw, th_) > max(m['t'].size) and m.get('path'):
            try:
                im, icc = open_img(m['path'])
                if rot: im = im.transpose(TR)
                return im.resize((max(1, tw), max(1, th_)), LZ), icc
            except Exception:
                pass
        t = m['t']
        if rot: t = t.transpose(TR)
        return t, m['icc']

    def meta_for(p, cm=None, name=None):
        try: fb = ppcm_now()
        except Exception: fb = 150 / 2.54
        pw, ph, cw, ch, guess, dpi_ = img_info(p, fb)
        im = Image.open(p); icc = im.info.get('icc_profile')
        if im.mode == 'RGB': im.draft('RGB', (800, 800))
        t = ImageOps.exif_transpose(im); t.thumbnail((400, 400))
        t = t if t.mode in ('RGB', 'CMYK') else to_rgb(t)
        m = dict(uid=next(UID), t=t, icc=icc, px=(pw, ph), cm=(cw, ch), guess=guess, dpi=dpi_,
                 path=p, name=name or os.path.basename(p))
        if cm is not None:
            cm = (float(cm[0]), float(cm[1]))
            if not guess and dpi_ and cw > 0 and ch > 0:      # عندنا مقاس الملف نفسه: لو الجاي مقلوب عنه، الملف هو الصح
                _f = lambda a, b: abs(a - b) / max(b, 1e-9) <= 0.02
                if not (_f(cm[0], cw) and _f(cm[1], ch)) and _f(cm[0], ch) and _f(cm[1], cw):
                    cm = (cw, ch)
            m['cm'] = cm; m['guess'] = False
        return m

    def add():
        ps = fd.askopenfilenames(filetypes=[('صور', '*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp')])
        for k_, p in enumerate(ps, 1):
            st.set(f'جارٍ تحميل الصور… {k_}/{len(ps)}'); root.update()
            try:
                stage.append(dict(p=p, m=meta_for(p))); hint[0] = None
            except Exception as e:
                st.set(f'تعذّر فتح {p}: {e}')
        draw_list()
        if files: refresh(_force=True)          # يحدّث أرقام الرص (المرصوص/المستني) بعد كل إضافة
        if ps and not str(st.get()).startswith('⚠'):
            st.set(f'تم تحميل {len(ps)} صورة — دوس «ابدأ الرص» عشان تترص.')

    def sync_pending():
        """يستقبل الصور المتأطرة الجاية من أداة الفريم ويحطها في المستني."""
        n = 0
        while PENDING:
            it = PENDING.pop(0)
            try: m = meta_for(it['p'], it.get('cm'), it.get('name'))
            except Exception: continue
            stage.append(dict(p=it['p'], m=m)); n += 1
        if n:
            hint[0] = None; draw_list()
            if files: refresh(_force=True)
            st.set(f'⏳ وصلت {n} صورة متأطرة من أداة الفريم — دوس «ابدأ الرص».')
        return n

    def start_pack():
        """الرص مايحصلش غير لما المصمم يدوس هنا."""
        if not stage:
            st.set('مفيش صور جديدة مستنية — ضيف صور أو ابعت من أداة الفريم.' if meta else 'ضيف صور الأول.'); return
        for it in stage: files.append(it['p']); meta.append(it['m'])
        stage.clear(); hint[0] = None; cache['sig'] = None
        st.set('جارٍ الرص…'); root.update_idletasks()
        refresh(_force=True)
        if not str(st.get()).startswith('⚠'):
            st.set(f'تم رص {len(files)} صورة.' + (f' فيه {len(stage)} صورة لسه مستنية — دوس «ابدأ الرص» تاني.' if stage else ''))

    def edit_idx(i, sel=()):
        idxs = sorted(set([i, *sel])); cm = get(i)['cm']
        extra = f'\n(يُطبَّق على {len(idxs)} صور مع الحفاظ على اتجاه كل صورة)' if len(idxs) > 1 else ''
        v = sd.askstring('مقاس الصورة', 'العرض × الطول بالسنتيمتر (مثال 30.5x40.5):' + extra, initialvalue=f'{cm[0]:.2f}x{cm[1]:.2f}')
        if v is None: return
        try:
            a, b = [float(t) for t in re.split(r'[x×*]', v.lower().replace(' ', ''))]
            for j in idxs:
                lo, hi = sorted((a, b)); pw, ph = get(j)['px']
                get(j)['cm'] = ((hi, lo) if pw > ph else (lo, hi)) if len(idxs) > 1 else (a, b)
                get(j)['guess'] = False
        except Exception:
            st.set('⚠ الصيغة غير صحيحة')
        refresh()

    def edit(_e=None):
        s_ = lb.curselection()
        if s_: edit_idx(s_[0], s_)

    def delete_idx(idxs):
        for i in sorted([j for j in idxs if j >= len(meta)], reverse=True):
            stage.pop(i - len(meta))
        for i in sorted([j for j in idxs if j < len(meta)], reverse=True):
            files.pop(i); meta.pop(i)
        hint[0] = None; cache['sig'] = None
        st.set('تم حذف الصورة'); draw_list(); refresh()

    def remove(_e=None):
        delete_idx(list(lb.curselection()))

    menu = tk.Menu(root, tearoff=0)

    def popup(i, e, sel=()):
        menu.delete(0, 'end')
        many = len(sel) > 1
        menu.add_command(label=f'حذف المحدد ({len(sel)})' if many else f'حذف الصورة {i+1}', command=lambda: delete_idx(list(sel) if many else [i]))
        menu.add_command(label='تعديل المقاس…', command=lambda: edit_idx(i, sel))
        menu.tk_popup(e.x_root, e.y_root)

    def ctx_cv(e):
        x, y = cv.canvasx(e.x), cv.canvasy(e.y)
        for i, a, b, c2, d in hits:
            if a <= x <= c2 and b <= y <= d:
                popup(i, e); return

    def ctx_lb(e):
        if lb.size():
            i = lb.nearest(e.y)
            if i not in lb.curselection():
                lb.selection_clear(0, 'end'); lb.selection_set(i)
            popup(i, e, lb.curselection())

    def wheel(e):
        w = e.widget
        while w is not None:
            if w is lb: return
            if w is cv or w is LC:
                w.yview_scroll(-1 if e.delta > 0 else 1, 'units'); return
            w = w.master

    def optimize():
        import threading
        if len(files) < 2:
            st.set('أضف صورتين على الأقل.'); return
        if cache['busy']:
            st.set('استنى العملية الجارية تخلص.'); return
        try:
            c = cfg()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        cache['busy'] = True; st.set('جارٍ البحث عن رصّ أفضل (حوالي 10 ثوانٍ)… البرنامج شغال وتقدر تستنى')
        res = {}

        def work():
            try:
                res['before'] = sum(p['h'] for p in pages_of(c)[0])
                pack_columns(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'], c['rot'], 40)
                hybrid_pages(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'], c['rot'], 20)
                orient_pages(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'], c['rot'], max(3000, 60000 // max(1, len(c['sizes']))))
                rowcombo_pages(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'], c['rot'], 12)
                res['v'] = improve(c['sizes'], c['roll'], c['gap'], c['mg'], c['maxh'], c['rot'], c['hint'])
                res['after'] = sum(p['h'] for p in pages_of(dict(c, hint=res['v'][0]))[0])
            except Exception as e: res['e'] = e

        th = threading.Thread(target=work, daemon=True); th.start()

        def poll():
            if th.is_alive(): root.after(200, poll); return
            cache['busy'] = False
            if 'e' in res: st.set('⚠ ' + str(res['e'])); return
            o, cc = res['v']
            if o is not None: hint[0] = o
            refresh(_force=True)
            if 'after' in res: st.set(f"طول الرول قبل: {res['before']:.1f} سم  ←  بعد: {res['after']:.1f} سم")
            else: st.set('مفيش حاجة تتحسّن.')
        root.after(200, poll)

    def fit_dpi():
        if not meta:
            st.set('أضف صورًا أولًا.'); return
        lo = min(m['px'][0] / m['cm'][0] for m in meta) * 2.54
        V['unit'].set('dpi (بكسل/بوصة)'); V['res'].set(f'{lo:.0f}'); refresh()
        st.set(f'تم ضبط الدقة على {lo:.0f} dpi (أقل دقة فعلية). الصور الأعلى منها ستُصغَّر عند التصدير بالـ PSD/TIFF.')

    def pick():
        p = fd.askopenfilename(initialdir=r'C:\Windows\System32\spool\drivers\color', filetypes=[('ICC', '*.icc *.icm')])
        if p: prof['p'] = p; pl.set(os.path.basename(p)); refresh()

    def run(kind):
        if not files:
            st.set('دوس «ابدأ الرص» الأول.' if stage else 'اختر صورًا أولًا.'); return
        try:
            c = cfg(); pages_of(c)
            ext = {'PDF': '.pdf', 'PSD': '.psd', 'SVG': '.svg', 'TIFF': '.tif', 'JPG': '.jpg', 'PNG': '.png'}[kind]
            p = fd.asksaveasfilename(defaultextension=ext, filetypes=[(kind, '*' + ext)])
            if not p: return
            if cache['busy']:
                st.set('استنى العملية الجارية تخلص.'); return
            import threading
            cache['busy'] = True
            st.set('جارٍ التصدير… قد يأخذ وقتًا مع الرولات الكبيرة (البرنامج شغال)')
            base = os.path.splitext(p)[0]; fl = list(files); res = {}

            def work():
                try:
                    if kind == 'PDF': export_pdf(p, fl, c); res['m'] = p
                    elif kind == 'SVG': export_svg(p, fl, c); res['m'] = p
                    elif kind == 'PSD':
                        res['m'] = '، '.join(os.path.basename(o) + f' ({os.path.getsize(o)/1e6:.0f} ميجا)' for o in export_psd(base, fl, c))
                    else: export_raster(base, kind, fl, c); res['m'] = p
                except Exception as e: res['e'] = e

            th = threading.Thread(target=work, daemon=True); th.start()

            def poll():
                if th.is_alive(): root.after(300, poll); return
                cache['busy'] = False
                st.set('⚠ ' + str(res['e']) if 'e' in res else 'تم التصدير: ' + res['m'])
            root.after(300, poll)
        except Exception as e:
            st.set('⚠ ' + str(e))

    btn('إضافة صور…', add)
    lb = tk.Listbox(Lf, height=8, width=38, selectmode='extended'); lb.grid(row=r[0], column=0, columnspan=2, sticky='we'); r[0] += 1
    lb.bind('<Double-Button-1>', edit); lb.bind('<Delete>', remove); lb.bind('<Button-3>', ctx_lb)
    sel_bind(lb)
    ttk.Label(Lf, text='دبل كليك لتعديل المقاس • كليك يمين على الصورة (هنا أو في المعاينة) للحذف • Ctrl+كليك يزوّد/يشيل وShift+كليك للمدى وCtrl+A للكل', foreground='#666').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    btn('ابدأ الرص', start_pack)
    btn('مسح الكل', lambda: (files.clear(), meta.clear(), stage.clear(), hint.__setitem__(0, None), draw_list(), refresh()))
    ent('عرض الرول (سم)', 'roll'); ent('المسافة بين الصور (سم)', 'gap'); ent('الهامش (سم)', 'mg'); ent('أقصى طول للصفحة (سم)', 'maxh')
    chk('ترتيب تلقائي لأفضل رصّ', 'auto')
    btn('تحسين الرصّ أكثر (بحث ~10 ثوانٍ)', optimize)
    ent('الدقة', 'res'); cmb('وحدة الدقة', 'unit', ['dpi (بكسل/بوصة)', 'بكسل/سم'])
    cmb('وضع الألوان (الإخراج)', 'mode', ['RGB', 'CMYK'])
    btn('ملف ICC للوجهة (بروفايل المعمل)…', pick)
    ttk.Label(Lf, textvariable=pl, anchor='e').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    cmb('Rendering Intent', 'intent', list(INTENTS))
    chk('Black Point Compensation', 'bpc'); chk('معاينة الألوان بعد التحويل (Proof)', 'proof'); chk('خطوط قصّ', 'cut'); chk('PSD خفيف: بدون صورة مدمجة (أصغر بكتير)', 'lite')
    ent('جودة JPEG (50–100)', 'q'); cmb('ضغط TIFF', 'tiffc', ['LZW (بدون فقد)', 'ZIP (بدون فقد، أصغر)', 'JPEG (أصغر بكثير)'])
    btn('اضبط الدقة على أقل دقة فعلية للصور', fit_dpi)
    for k in ('PSD', 'PDF', 'SVG', 'TIFF', 'JPG', 'PNG'):
        btn('تصدير ' + k + (' (طبقات لفوتوشوب)' if k == 'PSD' else ''), lambda k=k: run(k))
    ttk.Label(Lf, textvariable=st, wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e')
    sf = ttk.Frame(Mf); sf.pack(fill='x', padx=6)
    tx = tk.Text(sf, height=7, wrap='word', state='disabled', relief='flat', font=('Segoe UI', 10))
    tsb = ttk.Scrollbar(sf, command=tx.yview); tx.configure(yscrollcommand=tsb.set); tx.tag_configure('r', justify='right')
    tsb.pack(side='left', fill='y'); tx.pack(side='left', fill='x', expand=True)
    cv = tk.Canvas(Mf, bg='#7a8490', width=800, height=700, confine=False, highlightthickness=0)
    sb = ttk.Scrollbar(Mf, command=cv.yview); cv.configure(yscrollcommand=sb.set)
    sb.pack(side='left', fill='y'); cv.pack(side='left', fill='both', expand=True)
    cv.bind('<Button-3>', ctx_cv)
    for _w in (cv, LC): _w.bind('<MouseWheel>', wheel)
    refresh()
    STATE['sync'] = sync_pending
    if PENDING: sync_pending()


def frame_app(root):
    """أداة الفريم: تخانة بالسنتيمتر + لون، والفريم بيتحط جوه المقاس — المقاس النهائي زي ما هو والصورة بتصغر بنسبها."""
    import tkinter as tk
    from tkinter import ttk, filedialog as fd, colorchooser as cc
    from PIL import ImageTk
    root.title('حط فريم على الصور')
    # شريط التنقل: رجوع للرئيسية من غير ما البرنامج يقفل — الشغل اللي هنا بيفضل زي ما هو
    _nav = ttk.Frame(root, padding=(8, 5))
    _nav.pack(side='top', fill='x')
    ttk.Button(_nav, text='⌂  الرئيسية', command=lambda: STATE['home']()).pack(side='right', padx=(0, 6))
    ttk.Label(_nav, text='⌂ الرئيسية ترجّعك تختار الأداة التانية — الشغل اللي هنا محفوظ زي ما هو',
              foreground='#6b7280').pack(side='right', padx=6)
    root.geometry('1200x800')
    try: root.state('zoomed')
    except Exception: pass
    items, refs = [], []
    STATE['info']['frame'] = lambda: len(items)
    sel = {'i': None}
    col = {'rgb': (0, 0, 0)}
    V = {k: tk.StringVar(value=v) for k, v in dict(th='0.5', res='150').items()}
    st = tk.StringVar(value='ضيف صور، حدّد تخانة الفريم ولونه، وبعدها احفظ أو ابعت لأداة الرص.')
    SF = ttk.Frame(root, padding=8); SF.pack(side='right', fill='y')
    Mf = ttk.Frame(root); Mf.pack(side='left', fill='both', expand=True)
    info = tk.StringVar()
    ttk.Label(Mf, textvariable=info, anchor='e', justify='right', wraplength=760).pack(side='bottom', fill='x', padx=6, pady=4)
    cv = tk.Canvas(Mf, bg='#7a8490', highlightthickness=0)
    cv.pack(side='left', fill='both', expand=True)
    r = [0]

    def row(lbl, w):
        ttk.Label(SF, text=lbl, anchor='e').grid(row=r[0], column=1, sticky='e', padx=4, pady=2); w.grid(row=r[0], column=0, sticky='we'); r[0] += 1

    def ent(lbl, k):
        e = ttk.Entry(SF, textvariable=V[k], width=14, justify='right'); row(lbl, e)
        e.bind('<FocusOut>', lambda _e: preview()); e.bind('<Return>', lambda _e: preview())

    def btn(lbl, fn):
        ttk.Button(SF, text=lbl, command=fn).grid(row=r[0], column=0, columnspan=2, sticky='we', pady=1); r[0] += 1

    def ppcm_now():
        try: v = float(V['res'].get())
        except Exception: v = 150.0
        return (v if v > 0 else 150.0) / 2.54

    def thick():
        try: v = float(V['th'].get())
        except Exception: raise ValueError('تخانة الفريم لازم تكون رقم بالسنتيمتر.')
        if v <= 0: raise ValueError('تخانة الفريم لازم تكون أكبر من صفر.')
        return v

    def draw():
        lb.delete(0, 'end')
        for i, it in enumerate(items):
            lb.insert('end', f"{i+1}. {it['name']} — {it['cm'][0]:.2f}×{it['cm'][1]:.2f} سم ({it['px'][0]}×{it['px'][1]} بكسل"
                      + (f" @{float(it['dpi']):g}dpi" if it.get('dpi') else '') + ')'
                      + (' ⚠ بلا dpi' if it['guess'] else (' ⚠ dpi افتراضي؟' if it.get('dpi') in (72, 96) else '')))

    def preview(*_):
        cv.delete('all'); refs.clear()
        i = sel['i']
        if i is None or i >= len(items): i = 0 if items else None
        if i is None:
            info.set('ضيف صور الأول.'); return
        it = items[i]
        try: t_cm = thick()
        except Exception as e:
            info.set('⚠ ' + str(e)); return
        tp = frame_tpx(t_cm, it['dpi'], ppcm_now())
        if tp <= 0:
            info.set('⚠ التخانة صغيرة جدًا عند دقة الصورة — اطلع التخانة شوية.'); return
        cw_, ch_ = max(240, cv.winfo_width()), max(240, cv.winfo_height())
        ppv = min((cw_ - 20) / max(1.0, it['cm'][0]), (ch_ - 20) / max(1.0, it['cm'][1]))   # بكسل/سم على الشاشة
        t_pv = max(1, round(t_cm * ppv))                        # التخانة بمقياس المعاينة نفسه
        try:                                                    # المعاينة من الملف الأصلي بمقاس الشاشة
            if pvc.get('path') != it['path'] or pvc.get('im') is None:
                _im2, _icc = open_img(it['path'])
                pvc['path'] = it['path']
                pvc['im'] = _im2 if _im2.mode == 'RGB' else to_rgb(_im2)
            th = pvc['im']
            th = th.resize((max(1, round(it['cm'][0] * ppv)), max(1, round(it['cm'][1] * ppv))), LZ)
        except Exception:
            th = it['t'] if it['t'].mode == 'RGB' else to_rgb(it['t'])
            ppv = th.size[0] / max(1e-6, it['cm'][0])
            t_pv = max(1, round(t_cm * ppv))
        try:
            pv = frame_add(th, t_pv, col['rgb'])
        except Exception as e:
            info.set('⚠ ' + str(e)); return
        pv.thumbnail((max(240, cw_ - 8), max(240, ch_ - 8)))
        ph = ImageTk.PhotoImage(pv); refs.append(ph)
        cv.create_image(max(0, (cw_ - pv.size[0]) // 2), max(0, (ch_ - pv.size[1]) // 2), image=ph, anchor='nw')
        dpi_shown = round(it['dpi']) if it.get('dpi') else round(ppcm_now() * 2.54)
        info.set(f"{it['name']}: المقاس النهائي {it['cm'][0]:.2f}×{it['cm'][1]:.2f} سم زي ما هو (الفريم جوه المقاس)"
                 f" | الصورة نفسها {max(0.0, it['cm'][0]-2*t_cm):.2f}×{max(0.0, it['cm'][1]-2*t_cm):.2f} سم"
                 f" | التخانة {t_cm:g} سم = {tp} بكسل على كل جانب @ {dpi_shown} dpi"
                 + (' (دقة افتراضية)' if not it.get('dpi') else ''))

    def add():
        ps = fd.askopenfilenames(filetypes=[('صور', '*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp')])
        fb = ppcm_now()
        for k_, p in enumerate(ps, 1):
            st.set(f'جارٍ تحميل الصور… {k_}/{len(ps)}'); root.update()
            try:
                pw, ph_, cw, ch, guess, dpi_ = img_info(p, fb)
                im = Image.open(p)
                if im.mode == 'RGB': im.draft('RGB', (700, 700))
                t = ImageOps.exif_transpose(im); t.thumbnail((360, 360))
                t = t if t.mode in ('RGB', 'CMYK') else to_rgb(t)
                items.append(dict(path=p, name=os.path.basename(p), px=(pw, ph_), cm=(cw, ch), dpi=dpi_, guess=guess, t=t, sent=None))
            except Exception as e:
                st.set(f'تعذّر فتح {p}: {e}')
        draw(); preview()
        if ps and not str(st.get()).startswith('⚠'): st.set(f'تم تحميل {len(ps)} صورة.')

    def delete_sel(_e=None):
        s_ = sorted(set(lb.curselection()), reverse=True)
        if not s_:
            st.set('اختار صورة الأول.'); return
        for i in s_: items.pop(i)
        sel['i'] = None; draw(); preview()
        st.set(f'تم حذف {len(s_)} صورة من القايمة')

    def on_sel(_e=None):
        s_ = lb.curselection()
        if s_: sel['i'] = s_[0]; preview()

    def pick_col():
        c = cc.askcolor(color='#%02x%02x%02x' % col['rgb'], title='لون الفريم')
        if c and c[0]:
            col['rgb'] = tuple(int(v) for v in c[0])
            sw.configure(bg='#%02x%02x%02x' % col['rgb'])
            preview()

    def save_all():
        if not items:
            st.set('ضيف صور الأول.'); return
        try: t_cm = thick()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        d = fd.askdirectory(title='فولدر حفظ الصور المتأطرة')
        if not d: return
        fb = ppcm_now(); out = []; errs = []
        for k_, it in enumerate(items, 1):
            st.set(f'جارٍ الحفظ… {k_}/{len(items)}'); root.update()
            try: out.append(frame_save(it['path'], t_cm, col['rgb'], fb, d))
            except Exception as e: errs.append(f"{it['name']}: {e}")
        st.set((f'اتحفظت {len(out)} صورة في {d}' if out else 'مفيش صور اتحفظت.')
               + (f'\n⚠ {len(errs)} صورة فشلت: ' + ' | '.join(errs[:3]) if errs else ''))

    def send_all():
        if not items:
            st.set('ضيف صور الأول.'); return
        try: t_cm = thick()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        fb = ppcm_now(); n = 0; errs = []
        key = (round(t_cm, 4), tuple(col['rgb']))
        for k_, it in enumerate(items, 1):
            if it.get('sent') == key: continue
            st.set(f'جارٍ تجهيز الصور… {k_}/{len(items)}'); root.update()
            try:
                f, px, cm, dpi = frame_to_file(it['path'], t_cm, col['rgb'], fb)
                PENDING.append({'p': f, 'cm': cm, 'name': it['name']}); it['sent'] = key; n += 1
            except Exception as e:
                errs.append(f"{it['name']}: {e}")
        if STATE.get('open_roll'): STATE['open_roll']()
        if STATE.get('sync'):
            try: STATE['sync']()
            except Exception: pass
        st.set((f'اتبعتت {n} صورة لأداة الرص — دوس «ابدأ الرص» هناك.' if n else 'الصور دي اتبعتت خلاص بنفس التخانة واللون.')
               + (f'\n⚠ {len(errs)} صورة فشلت: ' + ' | '.join(errs[:3]) if errs else ''))

    def sync_comp():
        """يستقبل الصورة المجمعة الجاية من أداة «اعمل المجمع» بمقاسها الحقيقي."""
        n = 0
        while COMP_PENDING:
            it = COMP_PENDING.pop(0)
            try:
                p = it['p']
                im = Image.open(p)
                if im.mode == 'RGB': im.draft('RGB', (700, 700))
                t = ImageOps.exif_transpose(im); t.thumbnail((360, 360))
                t = t if t.mode in ('RGB', 'CMYK') else to_rgb(t)
                items.append(dict(path=p, name=it.get('name') or os.path.basename(p), px=it['px'], cm=it['cm'],
                                  dpi=it.get('dpi'), guess=False, t=t, sent=None))
                n += 1
            except Exception:
                continue
        if n:
            draw(); preview()
            st.set(f'وصلت {n} صورة مجمعة من أداة «اعمل المجمع» ({items[-1]["cm"][0]:.2f}×{items[-1]["cm"][1]:.2f} سم) — '
                   'حدّد التخانة واللون، وبعدها احفظ أو ابعت للرص.')
        return n

    btn('إضافة صور…', add)
    lb = tk.Listbox(SF, height=9, width=40, selectmode='extended'); lb.grid(row=r[0], column=0, columnspan=2, sticky='we'); r[0] += 1
    lb.bind('<<ListboxSelect>>', on_sel); sel_bind(lb, delete_sel)
    ttk.Label(SF, text='اختار صورة من القايمة تشوف الفريم عليها في المعاينة • Ctrl+كليك يزوّد/يشيل وShift+كليك للمدى وCtrl+A للكل', foreground='#666').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    ent('تخانة الفريم (سم)', 'th')
    ttk.Label(SF, text='لون الفريم', anchor='e').grid(row=r[0], column=1, sticky='e', padx=4, pady=2)
    cf = ttk.Frame(SF); cf.grid(row=r[0], column=0, sticky='we'); r[0] += 1
    sw = tk.Label(cf, width=4, bg='#000000', relief='solid', borderwidth=1); sw.pack(side='left', padx=2)
    ttk.Button(cf, text='اختار اللون…', command=pick_col).pack(side='left', fill='x', expand=True)
    ent('الدقة الافتراضية للصور اللي بلا dpi', 'res')
    btn('حفظ الصور المتأطرة…', save_all)
    btn('ابعت لأداة الرص', send_all)
    ttk.Label(SF, textvariable=st, wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e')
    pvc = {'wh': (0, 0), 'path': None, 'im': None, 'job': None}

    def on_resize(e):
        if (e.width, e.height) == pvc['wh']: return
        pvc['wh'] = (e.width, e.height)
        if pvc.get('job') is not None:
            try: root.after_cancel(pvc['job'])
            except Exception: pass
        pvc['job'] = root.after(220, lambda: preview())

    cv.bind('<Configure>', on_resize)
    preview()
    STATE['sync_frame'] = sync_comp
    if COMP_PENDING: sync_comp()


def chain_app(root):
    """رص السلاسل: بتديله مقاس الورقة ومقاس الصورة، وكل صورتين (وش وضهر) بيبقوا وحدة فوق بعض على الورق."""
    import tkinter as tk
    from tkinter import ttk, filedialog as fd
    from PIL import ImageTk
    root.title('رصّ السلاسل على الورق')
    # شريط التنقل: رجوع للرئيسية من غير ما البرنامج يقفل — الشغل اللي هنا بيفضل زي ما هو
    _nav = ttk.Frame(root, padding=(8, 5))
    _nav.pack(side='top', fill='x')
    ttk.Button(_nav, text='⌂  الرئيسية', command=lambda: STATE['home']()).pack(side='right', padx=(0, 6))
    ttk.Label(_nav, text='⌂ الرئيسية ترجّعك تختار الأداة التانية — الشغل اللي هنا محفوظ زي ما هو',
              foreground='#6b7280').pack(side='right', padx=6)
    files, meta, refs = [], [], []
    STATE['info']['chain'] = lambda: len(files)
    root.geometry('1300x820')
    try: root.state('zoomed')
    except Exception: pass
    prof = {'p': None}
    cache = {'disp': {}, 'photo': {}, 'sig': None, 'busy': False}
    V = {k: tk.StringVar(value=v) for k, v in dict(
        sw='100', sh='120', iw='30.5', ih='40.5', pgap='0', gap='0.5', mg='0.5', res='150',
        unit='dpi (بكسل/بوصة)', mode='RGB', intent='Relative Colorimetric', q='95', tiffc='LZW (بدون فقد)').items()}
    B = {k: tk.BooleanVar(value=v) for k, v in dict(cut=False, bpc=True, proof=True, drot=False, lite=False).items()}
    st, pl = tk.StringVar(), tk.StringVar(value='(sRGB المدمج)')
    LC = tk.Canvas(root, width=370, highlightthickness=0)
    LS = ttk.Scrollbar(root, orient='vertical', command=LC.yview)
    LC.configure(yscrollcommand=LS.set); LS.pack(side='right', fill='y'); LC.pack(side='right', fill='y')
    Lf = ttk.Frame(LC, padding=8); LC.create_window((0, 0), window=Lf, anchor='nw')
    Lf.bind('<Configure>', lambda e: LC.configure(scrollregion=LC.bbox('all'), width=Lf.winfo_reqwidth()))
    Mf = ttk.Frame(root); Mf.pack(side='left', fill='both', expand=True)
    r = [0]

    def row(lbl, w):
        ttk.Label(Lf, text=lbl, anchor='e').grid(row=r[0], column=1, sticky='e', padx=4, pady=2); w.grid(row=r[0], column=0, sticky='we'); r[0] += 1

    def ent(lbl, k):
        e = ttk.Entry(Lf, textvariable=V[k], width=14, justify='right'); row(lbl, e)
        e.bind('<FocusOut>', lambda _e: refresh()); e.bind('<Return>', lambda _e: refresh())

    def cmb(lbl, k, vals):
        w = ttk.Combobox(Lf, textvariable=V[k], values=vals, state='readonly', width=22); row(lbl, w)

        def cb(_e):
            if k == 'mode':
                prof['p'] = None; pl.set('(sRGB المدمج)' if V['mode'].get() == 'RGB' else '(لا يوجد — غير مُدار)')
            refresh()
        w.bind('<<ComboboxSelected>>', cb)

    def chk(lbl, k):
        ttk.Checkbutton(Lf, text=lbl, variable=B[k], command=lambda: refresh()).grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1

    def btn(lbl, fn):
        ttk.Button(Lf, text=lbl, command=fn).grid(row=r[0], column=0, columnspan=2, sticky='we', pady=1); r[0] += 1

    def ppcm_now():
        res = float(V['res'].get())
        return res / 2.54 if V['unit'].get().startswith('dpi') else res

    def cfg():
        sw, sh = float(V['sw'].get()), float(V['sh'].get())
        iw, ih = float(V['iw'].get()), float(V['ih'].get())
        if min(sw, sh, iw, ih) <= 0:
            raise ValueError('المقاسات لازم تكون أكبر من صفر.')
        if max(sw, sh) > 500:
            raise ValueError('أقصى مقاس للورقة 500 سم (حد PDF وPSB).')
        if iw > sw - 2 * float(V['mg'].get()) + 1e-9 or 2 * ih > sh - 2 * float(V['mg'].get()) + 1e-9:
            raise ValueError('مقاس الصورة أكبر من الورقة — كبّر الورقة أو صغّر الصورة.')
        pg = max(0.0, float(V['pgap'].get()))
        c = dict(roll=sw, sheet_h=sh, img=(iw, ih), pairgap=pg, gap=float(V['gap'].get()), mg=float(V['mg'].get()),
                 maxh=sh, cut=B['cut'].get(), mode=V['mode'].get(), bpc=B['bpc'].get(), rot=B['drot'].get(),
                 auto=False, intent=INTENTS[V['intent'].get()], q=max(50, min(100, int(V['q'].get()))),
                 dst=None, dstbytes=None, sizes=[(iw, 2 * ih + pg)] * ((len(files) + 1) // 2), ppcm=ppcm_now(),
                 hint=None, tiffc='jpeg' if V['tiffc'].get().startswith('JPEG') else ('tiff_adobe_deflate' if V['tiffc'].get().startswith('ZIP') else 'tiff_lzw'),
                 lite=B['lite'].get(), chain=True, nimg=len(files))
        if prof['p']:
            d = ImageCms.getOpenProfile(prof['p']); need = 'CMYK' if c['mode'] == 'CMYK' else 'RGB'
            if d.profile.xcolor_space.strip() != need:
                raise ValueError(f'ملف ICC المختار ليس {need}. اختر ملفًا مناسبًا لوضع الإخراج.')
            c['dst'], c['dstbytes'] = d, open(prof['p'], 'rb').read()
        elif c['mode'] == 'RGB':
            c['dst'], c['dstbytes'] = SRGB, SRGB.tobytes()
        return c

    def disp(t, icc, c, uid):
        k = (uid, c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
        d = cache['disp']
        if k not in d:
            if len(d) > 400: d.clear()
            d[k] = disp_raw(t, icc, c)
        return d[k]

    def disp_raw(t, icc, c):
        try:
            if B['proof'].get():
                o = convert(t, icc, c)
                if c['dst'] is not None:
                    return ImageCms.profileToProfile(o, c['dst'], SRGB, renderingIntent=1, outputMode='RGB')
                return o.convert('RGB')
            return convert(t, icc, dict(c, mode='RGB', dst=SRGB))
        except Exception:
            return t.convert('RGB')

    def show(t):
        tx.configure(state='normal'); tx.delete('1.0', 'end'); tx.insert('1.0', t, 'r'); tx.configure(state='disabled')

    def draw_list():
        lb.delete(0, 'end')
        for i, m in enumerate(meta):
            pair, role = i // 2 + 1, ('وش' if i % 2 == 0 else 'ضهر')
            lb.insert('end', f"{i+1}. {m['name']} — {m['px'][0]}×{m['px'][1]} بكسل — {role} السلسلة {pair}")

    def refresh(*_, _force=False):
        try: return refresh_(*_, _force=_force)
        except Exception as ex_:
            cache['sig'] = None; st.set('⚠ ' + str(ex_))
            try: show('⚠ ' + str(ex_))
            except Exception: pass

    def refresh_(self=None, _force=False):
        try:
            c = cfg()
            sig = repr((sorted((k, str(v)) for k, v in c.items() if k not in ('dst', 'dstbytes')), prof['p'],
                        B['proof'].get(), [(m['uid'],) for m in meta]))
            if sig == cache['sig'] and not _force:
                return
            pages, util = pages_of(c)
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        cache['sig'] = sig
        draw_list()
        info = chain_info(c)
        PV, dpi, nch = 760 / c['roll'], c['ppcm'] * 2.54, (4 if c['mode'] == 'CMYK' else 3)
        txt = (f"الورق: {c['roll']:g} × {c['sheet_h']:g} سم  |  الصورة: {c['img'][0]:g} × {c['img'][1]:g} سم  |  "
               f"بين الوش والضهر: {c['pairgap']:g} سم")
        txt += f"\nالوحدات: {info['units']} وحدة = {len(files)} صورة" + ('  (آخر وحدة وش لوحده)' if info['odd'] else '')
        txt += (f"\nالوحدات في الورقة: {info['per_sheet']}  |  عدد الأوراق: {info['sheets']}"
                + ('  |  الوحدة مدوّرة 90°' if info['rot'] else ''))
        txt += f"\nالاستفادة من الورق: {util*100:.1f}%"
        txt += (f"\nالدقة: {dpi:.2f} dpi = {c['ppcm']:.2f} بكسل/سم  |  الألوان: {c['mode']} — "
                + (os.path.basename(prof['p']) if prof['p'] else ('sRGB' if c['mode'] == 'RGB' else 'غير مُدار')))
        if c['mode'] == 'CMYK' and not prof['p']:
            txt += '\n⚠ لا يوجد ملف ICC: تحويل بسيط غير مضبوط. اختر ملف المعمل.'
        if meta:
            lo = min(range(len(meta)), key=lambda k: meta[k]['px'][0] / c['img'][0])
            txt += f"\nأقل دقة فعلية بين الصور: {meta[lo]['px'][0]/c['img'][0]*2.54:.0f} dpi (صورة {lo+1})"
        if files and info['sheets']:
            W_, H_ = round(c['roll'] * c['ppcm']), round(c['sheet_h'] * c['ppcm'])
            txt += (f"\nكل ورقة: {W_} × {H_} بكسل (خام ≈ {W_*H_*nch/1e6:.0f} ميجا قبل الضغط)"
                    f"  |  كل الأوراق خام ≈ {W_*H_*nch*info['sheets']/1e6/1000:.2f} جيجا")
        cv.delete('all'); refs.clear(); yo = 0
        for n, P in enumerate(pages, 1):
            cv.create_rectangle(0, yo * PV, c['roll'] * PV, (yo + P['h']) * PV, fill='white', outline='#444')
            for (i, x, y, w, h, rot) in P['items']:
                m = meta[i]
                pk = (m['uid'], rot, round(w * PV), round(h * PV), c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
                ph_ = cache['photo'].get(pk)
                try:
                    if ph_ is None:
                        t = disp(m['t'], m['icc'], c, m['uid'])
                        if rot: t = t.transpose(TR)
                        t = t.convert('RGB').resize((max(1, round(w * PV)), max(1, round(h * PV))))
                        ph_ = ImageTk.PhotoImage(t)
                        if len(cache['photo']) > 600: cache['photo'].clear()
                        cache['photo'][pk] = ph_
                    refs.append(ph_)
                    cv.create_image(x * PV, (y + yo) * PV, image=ph_, anchor='nw')
                except Exception:
                    pass
                cv.create_rectangle(x * PV, (y + yo) * PV, (x + w) * PV, (y + yo + h) * PV, outline='#999')
                cv.create_rectangle(x * PV, (y + yo) * PV, x * PV + 22, (y + yo) * PV + 18, fill='#222', outline='')
                cv.create_text(x * PV + 11, (y + yo) * PV + 9, text=str(i + 1), fill='white')
            cv.create_text(6, (yo + P['h']) * PV - 10, text=f'ورقة {n}', anchor='sw', fill='#666')
            yo += P['h'] + 4
        cv.configure(scrollregion=(0, 0, 780, max(yo * PV, 10)))
        cv.xview_moveto(0); cv.yview_moveto(0)
        show(txt)

    def meta_for(p):
        im = Image.open(p)
        if im.mode == 'RGB': im.draft('RGB', (800, 800))
        t = ImageOps.exif_transpose(im); t.thumbnail((400, 400))
        t = t if t.mode in ('RGB', 'CMYK') else to_rgb(t)
        return dict(uid=next(UID), t=t, icc=im.info.get('icc_profile'), px=Image.open(p).size, name=os.path.basename(p))

    def add():
        ps = fd.askopenfilenames(filetypes=[('صور', '*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp')])
        for k_, p in enumerate(ps, 1):
            st.set(f'جارٍ تحميل الصور… {k_}/{len(ps)}'); root.update()
            try:
                files.append(p); meta.append(meta_for(p))
            except Exception as e:
                st.set(f'تعذّر فتح {p}: {e}')
        cache['sig'] = None; refresh(_force=True)
        if ps and not str(st.get()).startswith('⚠'):
            st.set(f'تم تحميل {len(ps)} صورة — الترتيب هو اللي بيحدد الوش والضهر.')

    def delete(_e=None):
        for i in sorted(lb.curselection(), reverse=True):
            files.pop(i); meta.pop(i)
        cache['sig'] = None; refresh(_force=True); st.set('تم حذف الصورة')

    def move(d):
        s_ = sorted(set(lb.curselection()))
        if not s_: return
        if d < 0:
            if s_[0] <= 0: return
            idxs = s_
        else:
            if s_[-1] >= len(files) - 1: return
            idxs = s_[::-1]
        for i in idxs:
            j = i + d
            files[i], files[j] = files[j], files[i]
            meta[i], meta[j] = meta[j], meta[i]
        cache['sig'] = None; refresh(_force=True)
        lb.selection_clear(0, 'end'); lb.selection_set(s_[0] + d, s_[-1] + d)

    def pick():
        p = fd.askopenfilename(initialdir=r'C:\Windows\System32\spool\drivers\color', filetypes=[('ICC', '*.icc *.icm')])
        if p: prof['p'] = p; pl.set(os.path.basename(p)); refresh()

    def run(kind):
        if not files:
            st.set('ضيف صور الأول.'); return
        if cache['busy']:
            st.set('استنى العملية الجارية تخلص.'); return
        try:
            c = cfg(); pages_of(c)
            ext = {'PDF': '.pdf', 'PSD': '.psd', 'SVG': '.svg', 'TIFF': '.tif', 'JPG': '.jpg', 'PNG': '.png'}[kind]
            p = fd.asksaveasfilename(defaultextension=ext, filetypes=[(kind, '*' + ext)])
            if not p: return
            import threading
            cache['busy'] = True
            st.set('جارٍ التصدير… (البرنامج شغال)')
            base = os.path.splitext(p)[0]; fl = list(files); res = {}

            def work():
                try:
                    if kind == 'PDF':
                        export_pdf(p, fl, c); res['m'] = p
                    elif kind == 'SVG':
                        pgs = pages_of(c)[0]
                        if len(pgs) > 1:
                            outs = []
                            for k2, pg in enumerate(pgs, 1):
                                f2 = f'{base}-{k2}.svg'; export_svg(f2, fl, c, pg); outs.append(os.path.basename(f2))
                            res['m'] = f'{len(outs)} ملفات SVG: ' + '، '.join(outs)
                        else:
                            export_svg(p, fl, c); res['m'] = p
                    elif kind == 'PSD':
                        res['m'] = '، '.join(os.path.basename(o) + f' ({os.path.getsize(o)/1e6:.0f} ميجا)' for o in export_psd(base, fl, c))
                    else:
                        export_raster(base, kind, fl, c); res['m'] = p
                except Exception as e:
                    res['e'] = e

            th = threading.Thread(target=work, daemon=True); th.start()

            def poll():
                if th.is_alive(): root.after(300, poll); return
                cache['busy'] = False
                st.set('⚠ ' + str(res['e']) if 'e' in res else 'تم التصدير: ' + res['m'])
            root.after(300, poll)
        except Exception as e:
            st.set('⚠ ' + str(e))

    btn('إضافة صور…', add)
    lb = tk.Listbox(Lf, height=9, width=38, selectmode='extended'); lb.grid(row=r[0], column=0, columnspan=2, sticky='we'); r[0] += 1
    lb.bind('<Delete>', delete); sel_bind(lb)
    ttk.Label(Lf, text='الترتيب: 1 وش، 2 ضهر، 3 وش، 4 ضهر… استخدم «طلع» و«نزّل» لتغيير الترتيب • Ctrl+كليك يزوّد/يشيل وShift+كليك للمدى وCtrl+A للكل',
              foreground='#666', wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    bf = ttk.Frame(Lf); bf.grid(row=r[0], column=0, columnspan=2, sticky='we'); r[0] += 1
    ttk.Button(bf, text='طلع', command=lambda: move(-1)).pack(side='right', fill='x', expand=True, padx=1)
    ttk.Button(bf, text='نزّل', command=lambda: move(1)).pack(side='right', fill='x', expand=True, padx=1)
    ttk.Button(bf, text='حذف', command=delete).pack(side='right', fill='x', expand=True, padx=1)
    ent('عرض الورق (سم)', 'sw'); ent('طول الورق (سم)', 'sh')
    ent('عرض الصورة (سم)', 'iw'); ent('طول الصورة (سم)', 'ih')
    ent('المسافة بين الوش والضهر (سم)', 'pgap'); ent('المسافة بين السلاسل (سم)', 'gap'); ent('الهامش (سم)', 'mg')
    chk('السماح بتدوير الوحدة 90°', 'drot')
    ent('الدقة', 'res'); cmb('وحدة الدقة', 'unit', ['dpi (بكسل/بوصة)', 'بكسل/سم'])
    cmb('وضع الألوان (الإخراج)', 'mode', ['RGB', 'CMYK'])
    btn('ملف ICC للوجهة (بروفايل المعمل)…', pick)
    ttk.Label(Lf, textvariable=pl, anchor='e').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    cmb('Rendering Intent', 'intent', list(INTENTS))
    chk('Black Point Compensation', 'bpc'); chk('معاينة الألوان بعد التحويل (Proof)', 'proof')
    chk('خطوط قصّ', 'cut'); chk('PSD خفيف: بدون صورة مدمجة', 'lite')
    ent('جودة JPEG (50–100)', 'q'); cmb('ضغط TIFF', 'tiffc', ['LZW (بدون فقد)', 'ZIP (بدون فقد، أصغر)', 'JPEG (أصغر بكثير)'])
    btn('مسح الكل', lambda: (files.clear(), meta.clear(), cache.update(sig=None), refresh(_force=True)))
    for k in ('PSD', 'PDF', 'SVG', 'TIFF', 'JPG', 'PNG'):
        btn('تصدير ' + k + (' (طبقات لفوتوشوب)' if k == 'PSD' else ''), lambda k=k: run(k))
    ttk.Label(Lf, textvariable=st, wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e')
    sf = ttk.Frame(Mf); sf.pack(fill='x', padx=6)
    tx = tk.Text(sf, height=8, wrap='word', state='disabled', relief='flat', font=('Segoe UI', 10))
    tsb = ttk.Scrollbar(sf, command=tx.yview); tx.configure(yscrollcommand=tsb.set); tx.tag_configure('r', justify='right')
    tsb.pack(side='left', fill='y'); tx.pack(side='left', fill='x', expand=True)
    cv = tk.Canvas(Mf, bg='#7a8490', width=800, height=700, confine=False, highlightthickness=0)
    sb = ttk.Scrollbar(Mf, command=cv.yview); cv.configure(yscrollcommand=sb.set)
    sb.pack(side='left', fill='y'); cv.pack(side='left', fill='both', expand=True)
    def wheel(e):
        w = e.widget
        while w is not None:
            if w is cv:
                cv.yview_scroll(-1 if e.delta > 0 else 1, 'units'); return
            w = w.master
    cv.bind('<MouseWheel>', wheel)
    refresh(_force=True)


def comp_app(root):
    """اعمل المجمع: كذا صورة (بأي مقاس) في صورة واحدة بمقاس انت بتحدده، وتحرّك أي صورة بالماوس.
    الصور بتتحط بمقاسها الطبيعي من غير تصغير ولا تكبير، والمقاس النهائي هو مقاس الصورة اللي بتطلع."""
    import tkinter as tk
    from tkinter import ttk, filedialog as fd
    from PIL import ImageTk
    root.title('اعمل المجمع — صورة واحدة من كذا صورة')
    # شريط التنقل: رجوع للرئيسية من غير ما البرنامج يقفل — الشغل اللي هنا بيفضل زي ما هو
    _nav = ttk.Frame(root, padding=(8, 5))
    _nav.pack(side='top', fill='x')
    ttk.Button(_nav, text='⌂  الرئيسية', command=lambda: STATE['home']()).pack(side='right', padx=(0, 6))
    ttk.Label(_nav, text='⌂ الرئيسية ترجّعك تختار الأداة التانية — الشغل اللي هنا محفوظ زي ما هو',
              foreground='#6b7280').pack(side='right', padx=6)
    files, items, refs = [], [], []
    STATE['info']['comp'] = lambda: len(files)
    root.geometry('1300x820')
    try: root.state('zoomed')
    except Exception: pass
    prof = {'p': None}
    ACC_SEL = '#2f5fd0'                                       # لون تحديد الصورة المختارة في المعاينة
    cache = {'disp': {}, 'photo': {}, 'sig': None, 'busy': False}
    cur = {'x': 0.0, 'y': 0.0, 'rowh': 0.0, 'wh': None}      # مكان الصورة الجديدة: صفوف من الشمال لليمين
    drag = {'i': None, 'dx': 0.0, 'dy': 0.0}
    sel = {'i': None}
    V = {k: tk.StringVar(value=v) for k, v in dict(
        cw='100', ch='120', res='150', unit='dpi (بكسل/بوصة)', mode='RGB',
        intent='Relative Colorimetric', q='95', tiffc='LZW (بدون فقد)').items()}
    B = {k: tk.BooleanVar(value=v) for k, v in dict(cut=False, bpc=True, proof=True, lite=False).items()}
    st = tk.StringVar(value='ضيف الصور اللي عايز تجمعها، اكتب مقاس الصورة النهائية، واسحب أي صورة بالماوس تحطها في مكانها.')
    zv = tk.StringVar(value='')
    pl = tk.StringVar(value='(sRGB المدمج)')
    LC = tk.Canvas(root, width=370, highlightthickness=0)
    LS = ttk.Scrollbar(root, orient='vertical', command=LC.yview)
    LC.configure(yscrollcommand=LS.set); LS.pack(side='right', fill='y'); LC.pack(side='right', fill='y')
    Lf = ttk.Frame(LC, padding=8); LC.create_window((0, 0), window=Lf, anchor='nw')
    Lf.bind('<Configure>', lambda e: LC.configure(scrollregion=LC.bbox('all'), width=Lf.winfo_reqwidth()))
    Mf = ttk.Frame(root); Mf.pack(side='left', fill='both', expand=True)
    r = [0]

    def row(lbl, w):
        ttk.Label(Lf, text=lbl, anchor='e').grid(row=r[0], column=1, sticky='e', padx=4, pady=2); w.grid(row=r[0], column=0, sticky='we'); r[0] += 1

    def ent(lbl, k):
        e = ttk.Entry(Lf, textvariable=V[k], width=14, justify='right'); row(lbl, e)
        e.bind('<FocusOut>', lambda _e: refresh()); e.bind('<Return>', lambda _e: refresh())

    def cmb(lbl, k, vals):
        w = ttk.Combobox(Lf, textvariable=V[k], values=vals, state='readonly', width=22); row(lbl, w)

        def cb(_e):
            if k == 'mode':
                prof['p'] = None; pl.set('(sRGB المدمج)' if V['mode'].get() == 'RGB' else '(لا يوجد — غير مُدار)')
            refresh()
        w.bind('<<ComboboxSelected>>', cb)

    def chk(lbl, k):
        ttk.Checkbutton(Lf, text=lbl, variable=B[k], command=lambda: refresh()).grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1

    def btn(lbl, fn):
        ttk.Button(Lf, text=lbl, command=fn).grid(row=r[0], column=0, columnspan=2, sticky='we', pady=1); r[0] += 1

    def ppcm_now():
        res = float(V['res'].get())
        return res / 2.54 if V['unit'].get().startswith('dpi') else res

    def cwh():
        cw_, ch_ = float(V['cw'].get()), float(V['ch'].get())
        if min(cw_, ch_) <= 0:
            raise ValueError('مقاس الصورة النهائية لازم يكون أكبر من صفر.')
        if max(cw_, ch_) > 500:
            raise ValueError('أقصى مقاس للصورة النهائية 500 سم (حد PDF وPSB).')
        return cw_, ch_

    def cfg():
        cw_, ch_ = cwh()
        c = dict(roll=cw_, ch=ch_, comp=True, gap=0.0, mg=0.0, maxh=ch_, rot=False, auto=False,
                 cut=B['cut'].get(), mode=V['mode'].get(), bpc=B['bpc'].get(), intent=INTENTS[V['intent'].get()],
                 q=max(50, min(100, int(V['q'].get()))), dst=None, dstbytes=None, ppcm=ppcm_now(), hint=None,
                 sizes=[it['cm'] for it in items], citems=[(i, it['x'], it['y'], it['cm'][0], it['cm'][1]) for i, it in enumerate(items)],
                 tiffc='jpeg' if V['tiffc'].get().startswith('JPEG') else ('tiff_adobe_deflate' if V['tiffc'].get().startswith('ZIP') else 'tiff_lzw'),
                 lite=B['lite'].get())
        if c['ppcm'] <= 0:
            raise ValueError('أدخل دقة صحيحة.')
        if prof['p']:
            d = ImageCms.getOpenProfile(prof['p']); need = 'CMYK' if c['mode'] == 'CMYK' else 'RGB'
            if d.profile.x_color_space.strip() != need:
                raise ValueError(f'ملف ICC المختار ليس {need}. اختر ملفًا مناسبًا لوضع الإخراج.')
            c['dst'], c['dstbytes'] = d, open(prof['p'], 'rb').read()
        elif c['mode'] == 'RGB':
            c['dst'], c['dstbytes'] = SRGB, SRGB.tobytes()
        return c

    def disp(t, icc, c, uid):
        k = (uid, c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
        d = cache['disp']
        if k not in d:
            if len(d) > 400: d.clear()
            d[k] = disp_raw(t, icc, c)
        return d[k]

    def disp_raw(t, icc, c):
        try:
            if B['proof'].get():
                o = convert(t, icc, c)
                if c['dst'] is not None:
                    return ImageCms.profileToProfile(o, c['dst'], SRGB, renderingIntent=1, outputMode='RGB')
                return o.convert('RGB')
            return convert(t, icc, dict(c, mode='RGB', dst=SRGB))
        except Exception:
            return t.convert('RGB')

    def show(t):
        tx.configure(state='normal'); tx.delete('1.0', 'end'); tx.insert('1.0', t, 'r'); tx.configure(state='disabled')

    def draw_list():
        lb.delete(0, 'end')
        for i, it in enumerate(items):
            w, h = it['cm']
            lb.insert('end', f"{i+1}. {it['name']} — {w:.2f}×{h:.2f} سم — مكانها ({it['x']:.1f}, {it['y']:.1f})")

    def fit_one(it, cw_, ch_):
        """مقاس الصورة على الورقة: مقاسها الطبيعي، ولو أكبر من الورقة بتتصغّر بنسبة واحدة عشان تدخل
        كاملة — من غير قص ولا تمدد. لو الورقة كبرت تاني بترجع لمقاسها الطبيعي."""
        nw, nh = it.get('nat') or it['cm']
        if nw <= 0 or nh <= 0: return it['cm'][0], it['cm'][1]
        k = min(1.0, cw_ / nw, ch_ / nh)
        it['cm'] = (nw * k, nh * k)
        it['shrunk'] = k < 1.0 - 1e-9
        return it['cm']

    def clamp(it, cw_=None, ch_=None):
        """يمنع خروج الصورة برّه الورقة، ومابيسيبهاش أكبر من الورقة."""
        try:
            if cw_ is None or ch_ is None: cw_, ch_ = cwh()
        except Exception: return it['x'], it['y']
        w, h = fit_one(it, cw_, ch_)
        return (max(0.0, min(it['x'], max(0.0, cw_ - w))), max(0.0, min(it['y'], max(0.0, ch_ - h))))

    def fit_sheet(cw_=None, ch_=None):
        """كل الصور: أي واحدة أكبر من مقاس الصورة النهائية بتتصغّر بنسبة واحدة عشان تدخل كاملة."""
        try:
            if cw_ is None or ch_ is None: cw_, ch_ = cwh()
        except Exception: return
        for it in items:
            if it['cm'][0] <= 0 or it['cm'][1] <= 0: continue
            it['x'], it['y'] = clamp(it, cw_, ch_)

    def refresh(*_, _force=False):
        try: return refresh_(*_, _force=_force)
        except Exception as ex_:
            cache['sig'] = None; st.set('⚠ ' + str(ex_))
            try: show('⚠ ' + str(ex_))
            except Exception: pass

    def refresh_(self=None, _force=False):
        try:
            c = cfg()
            fit_sheet(c['roll'], c['ch'])
            sig = repr((sorted((k, str(v)) for k, v in c.items() if k not in ('dst', 'dstbytes')), prof['p'],
                        B['proof'].get(), [(m['uid'], m['cm'], round(m['x'], 3), round(m['y'], 3)) for m in items]))
            if sig == cache['sig'] and not _force: return
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        cache['sig'] = sig
        draw_list()
        cw_, ch_ = c['roll'], c['ch']
        PV = pv(cw_, ch_)
        zv.set(f'زوْم المعاينة: {zoom["z"]*100:.0f}%' + (' — ملائمة الشاشة' if abs(zoom['z'] - 1.0) < 1e-9 else ''))
        dpi, nch = c['ppcm'] * 2.54, (4 if c['mode'] == 'CMYK' else 3)
        txt = (f"الصورة النهائية: {cw_:g} × {ch_:g} سم = {round(cw_*c['ppcm'])} × {round(ch_*c['ppcm'])} بكسل"
               f"  |  الدقة: {dpi:.2f} dpi = {c['ppcm']:.2f} بكسل/سم")
        txt += (f"\nالألوان: {c['mode']} — "
                + (os.path.basename(prof['p']) if prof['p'] else ('sRGB' if c['mode'] == 'RGB' else 'غير مُدار')))
        if c['mode'] == 'CMYK' and not prof['p']:
            txt += '\n⚠ لا يوجد ملف ICC: تحويل بسيط غير مضبوط. اختر ملف المعمل.'
        txt += f"\nعدد الصور: {len(items)}" + (f"  |  مغطى من الكانفس: {comp_pages(c)[1]*100:.1f}%" if items else '')
        txt += f"\nالحجم الخام التقريبي: {cw_*ch_*c['ppcm']**2*nch/1e6:.0f} ميجا (قبل الضغط)"
        if items:
            _lo = min((it['px'][0] / max(it['cm'][0], 1e-6) * 2.54) for it in items)
            if dpi < _lo * 0.98:
                txt += (f"\n⚠ دقة التصدير {dpi:.0f} dpi أقل من دقة الصور ({_lo:.0f} dpi) — الصورة النهائية هتفقد تفاصيل. "
                        f"اطلع «الدقة» لـ {_lo:.0f}.")
        warn = []
        for i, it in enumerate(items):
            if it.get('shrunk'):
                warn.append(f"⚠ صورة {i+1} أكبر من الصورة النهائية — بتتصغّر بنسبة واحدة عشان تدخل كاملة من غير قص.")
        txt += ('\nاسحب أي صورة بالماوس تحطها في مكانها.' if items else '')
        show(txt + (('\n' + '\n'.join(warn)) if warn else ''))

        cv.delete('all'); refs.clear()
        cv.create_rectangle(0, 0, cw_ * PV, ch_ * PV, fill='white', outline='#444', width=2)
        for i, it in enumerate(items):
            w, h = it['cm']; tag = f'it{i}'
            pk = (it['uid'], round(w * PV), round(h * PV), c['mode'], prof['p'], c['intent'], c['bpc'], B['proof'].get())
            ph_ = cache['photo'].get(pk)
            try:
                if ph_ is None:
                    tw_, th_ = max(1, round(w * PV)), max(1, round(h * PV))
                    if max(tw_, th_) > max(it['t'].size) and i < len(files):
                        try:
                            im2, icc2 = open_img(files[i])
                            it_src, it_icc = im2.resize((tw_, th_), LZ), icc2
                        except Exception:
                            it_src, it_icc = it['t'], it['icc']
                    else:
                        it_src, it_icc = it['t'], it['icc']
                    t = disp(it_src, it_icc, c, it['uid'])
                    t = t.convert('RGB').resize((tw_, th_))
                    ph_ = ImageTk.PhotoImage(t)
                    if len(cache['photo']) > 600: cache['photo'].clear()
                    cache['photo'][pk] = ph_
                refs.append(ph_)
                cv.create_image(it['x'] * PV, it['y'] * PV, image=ph_, anchor='nw', tags=tag)
            except Exception:
                cv.create_rectangle(it['x'] * PV, it['y'] * PV, (it['x'] + w) * PV, (it['y'] + h) * PV, fill='#ddd', tags=tag)
            cv.create_rectangle(it['x'] * PV, it['y'] * PV, (it['x'] + w) * PV, (it['y'] + h) * PV,
                                outline=ACC_SEL if sel['i'] == i else '#999', width=2 if sel['i'] == i else 1, tags=tag)
            cv.create_rectangle(it['x'] * PV, it['y'] * PV, it['x'] * PV + 24, it['y'] * PV + 20, fill='#222', outline='', tags=tag)
            cv.create_text(it['x'] * PV + 12, it['y'] * PV + 10, text=str(i + 1), fill='white', tags=tag)
        cv.configure(scrollregion=(0, 0, max(cw_ * PV + 4, 10), max(ch_ * PV + 4, 10)))
        cv.xview_moveto(0); cv.yview_moveto(0)

    def meta_for(p):
        try: fb = ppcm_now()
        except Exception: fb = 150 / 2.54
        pw, ph, cw_, ch_, guess, dpi_ = img_info(p, fb)
        im = Image.open(p); icc = im.info.get('icc_profile')
        if im.mode == 'RGB': im.draft('RGB', (800, 800))
        t = ImageOps.exif_transpose(im); t.thumbnail((400, 400))
        t = t if t.mode in ('RGB', 'CMYK') else to_rgb(t)
        return dict(uid=next(UID), t=t, icc=icc, px=(pw, ph), cm=(cw_, ch_), nat=(cw_, ch_), guess=guess, dpi=dpi_,
                    name=os.path.basename(p), x=0.0, y=0.0)

    def place_new(it):
        try: cw_, ch_ = cwh()
        except Exception: cw_, ch_ = 100.0, 120.0
        if cur['wh'] != (round(cw_, 4), round(ch_, 4)):        # الكانفس اتغيّر: كمّل تحت آخر صورة بدل ما نتراكب
            cur['wh'] = (round(cw_, 4), round(ch_, 4))
            cur['x'], cur['rowh'] = 0.0, 0.0
            cur['y'] = max([q['y'] + q['cm'][1] for q in items] or [0.0])
        w, h = it['cm']
        if cur['x'] > 0 and cur['x'] + w > cw_ + 1e-9:
            cur['x'] = 0.0; cur['y'] += cur['rowh']; cur['rowh'] = 0.0
        it['x'], it['y'] = cur['x'], cur['y']
        it['x'], it['y'] = clamp(it)
        cur['x'] += w; cur['rowh'] = max(cur['rowh'], h)

    def add():
        ps = fd.askopenfilenames(filetypes=[('صور', '*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp')])
        for k_, p in enumerate(ps, 1):
            st.set(f'جارٍ تحميل الصور… {k_}/{len(ps)}'); root.update()
            try:
                it = meta_for(p); place_new(it)
                files.append(p); items.append(it)
            except Exception as e:
                st.set(f'تعذّر فتح {p}: {e}')
        refresh(_force=True)
        if ps and not str(st.get()).startswith('⚠'):
            st.set(f'تم تحميل {len(ps)} صورة — اسحب أي صورة بالماوس تحطها في مكانها، أو غيّر مقاس الصورة النهائية.')

    def delete(_e=None):
        for i in sorted(lb.curselection(), reverse=True):
            files.pop(i); items.pop(i)
        sel['i'] = None; refresh(_force=True); st.set('تم حذف الصورة')

    def pick():
        p = fd.askopenfilename(initialdir=r'C:\Windows\System32\spool\drivers\color', filetypes=[('ICC', '*.icc *.icm')])
        if p: prof['p'] = p; pl.set(os.path.basename(p)); refresh()

    def hit(x, y):
        for i in range(len(items) - 1, -1, -1):            # الأعلى هو آخر واحدة اترسمت
            it = items[i]; w, h = it['cm']
            if it['x'] - 1e-9 <= x <= it['x'] + w + 1e-9 and it['y'] - 1e-9 <= y <= it['y'] + h + 1e-9:
                return i
        return None

    zoom = {'z': 1.0}

    def zoom_set(k):
        zoom['z'] = max(0.25, min(8.0, k)); refresh(_force=True)

    def pv(cw_=None, ch_=None):
        """مقياس المعاينة: بيخلّي الورقة كلها جوه الكانفس (ملائمة)، والزوْم بيضرب فيه."""
        if cw_ is None or ch_ is None:
            try: cw_, ch_ = cwh()
            except Exception: cw_, ch_ = 100.0, 120.0
        W_, H_ = cv.winfo_width(), cv.winfo_height()
        if W_ <= 60: W_ = 780
        if H_ <= 60: H_ = 620
        base = min((W_ - 28) / max(cw_, 1e-6), (H_ - 28) / max(ch_, 1e-6))
        return max(0.2, min(base, 60.0)) * zoom['z']

    fitv = {'wh': (0, 0), 'job': None}

    def on_cv_conf(e):
        """لو حجم نافذة المعاينة اتغير: يعيد حساب الملائمة (لو هو مش مكبّر بإيده)."""
        if (e.width, e.height) == fitv['wh']: return
        fitv['wh'] = (e.width, e.height)
        if abs(zoom['z'] - 1.0) > 1e-9: return
        if fitv['job'] is not None:
            try: root.after_cancel(fitv['job'])
            except Exception: pass
        fitv['job'] = root.after(250, lambda: refresh(_force=True))

    def on_press(e):
        PV = pv(); x, y = cv.canvasx(e.x) / PV, cv.canvasy(e.y) / PV
        i = hit(x, y)
        drag['i'] = i
        sel['i'] = i
        if i is not None:
            drag['dx'], drag['dy'] = x - items[i]['x'], y - items[i]['y']
            lb.selection_clear(0, 'end'); lb.selection_set(i)
            cv.configure(cursor='fleur')
        else:
            draw_list()
            refresh(_force=True)

    def on_motion(e):
        i = drag['i']
        if i is None: return
        PV = pv(); x, y = cv.canvasx(e.x) / PV, cv.canvasy(e.y) / PV
        it = items[i]; w, h = it['cm']
        nx, ny = x - drag['dx'], y - drag['dy']
        ox, oy = it['x'], it['y']
        it['x'], it['y'] = nx, ny
        it['x'], it['y'] = clamp(it)
        dx, dy = (it['x'] - ox) * PV, (it['y'] - oy) * PV
        if abs(dx) > 0.5 or abs(dy) > 0.5:
            cv.move(f'it{i}', dx, dy)
            draw_list(); lb.selection_clear(0, 'end'); lb.selection_set(i)

    def on_release(e):
        if drag['i'] is not None:
            i = drag['i']
            st.set(f"صورة {i+1}: مكانها بقى ({items[i]['x']:.1f}, {items[i]['y']:.1f}) سم.")
        drag['i'] = None
        cv.configure(cursor='')

    def wheel(e):
        w = e.widget
        while w is not None:
            if w is cv or w is LC:
                w.yview_scroll(-1 if e.delta > 0 else 1, 'units'); return
            w = w.master

    def run(kind):
        if not items:
            st.set('ضيف صور الأول.'); return
        if cache['busy']:
            st.set('استنى العملية الجارية تخلص.'); return
        try:
            c = cfg(); comp_pages(c)
            ext = {'PDF': '.pdf', 'PSD': '.psd', 'SVG': '.svg', 'TIFF': '.tif', 'JPG': '.jpg', 'PNG': '.png'}[kind]
            p = fd.asksaveasfilename(defaultextension=ext, filetypes=[(kind, '*' + ext)])
            if not p: return
            import threading
            cache['busy'] = True
            st.set('جارٍ التصدير… (البرنامج شغال)')
            base = os.path.splitext(p)[0]; fl = list(files); res = {}

            def work():
                try:
                    if kind == 'PDF': export_pdf(p, fl, c); res['m'] = p
                    elif kind == 'SVG': export_svg(p, fl, c); res['m'] = p
                    elif kind == 'PSD':
                        res['m'] = '، '.join(os.path.basename(o) + f' ({os.path.getsize(o)/1e6:.0f} ميجا)' for o in export_psd(base, fl, c))
                    else:
                        export_raster(base, kind, fl, c)
                        res['m'] = os.path.basename(f'{base}-1.' + {'JPG': 'jpg', 'TIFF': 'tif', 'PNG': 'png'}[kind])
                except Exception as e:
                    res['e'] = e

            th = threading.Thread(target=work, daemon=True); th.start()

            def poll():
                if th.is_alive(): root.after(300, poll); return
                cache['busy'] = False
                st.set('⚠ ' + str(res['e']) if 'e' in res else 'تم التصدير: ' + res['m'])
            root.after(300, poll)
        except Exception as e:
            st.set('⚠ ' + str(e))

    LAY = {'cands': [], 'sel': 0, 'win': None, 'undo': None, 'busy': False}

    def cand_thumb(cand, W=250):
        """صورة مصغّرة للتوزيع كامل عشان يتشاف قبل ما يتختار."""
        try: cw_, ch_ = cwh()
        except Exception: return None
        H = max(1, round(W * ch_ / cw_))
        cv_ = Image.new('RGB', (W, H), (255, 255, 255))
        for (i, x, y, w, h) in cand['items']:
            if i >= len(items): continue
            t = items[i]['t'].convert('RGB')
            sz = (max(1, round(w / cw_ * W)), max(1, round(h / ch_ * H)))
            cv_.paste(t.resize(sz, LZ), (round(x / cw_ * W), round(y / ch_ * H)))
            ImageDraw.Draw(cv_).rectangle([round(x / cw_ * W), round(y / ch_ * H),
                                           round(x / cw_ * W) + sz[0], round(y / ch_ * H) + sz[1]], outline=(150, 150, 150))
        return cv_

    def apply_cand(cand):
        """يحوّل التوزيع المختار لمكان ومقاس كل صورة في المحرر — وبيتحفظ اللي قبله للرجوع."""
        LAY['undo'] = [(i, it['cm'], it['x'], it['y'], it.get('nat')) for i, it in enumerate(items)]
        for (i, x, y, w, h) in cand['items']:
            if i >= len(items): continue
            items[i]['cm'] = (w, h); items[i]['nat'] = (w, h); items[i]['shrunk'] = False
            items[i]['x'] = x; items[i]['y'] = y
        cur['wh'] = None
        cache['sig'] = None
        refresh(_force=True)
        st.set(f"اتطبّق التوزيع ({cand['fill']*100:.0f}% من المساحة). لو مش عاجبك: «رجّع التوزيع اللي قبل كده».")

    def undo_layout():
        u = LAY['undo']
        if not u:
            st.set('مفيش توزيع قبله يترجع.'); return
        for (i, cm, x, y, nat) in u:
            if i < len(items):
                items[i]['cm'] = cm; items[i]['nat'] = nat or cm
                items[i]['shrunk'] = False; items[i]['x'] = x; items[i]['y'] = y
        LAY['undo'] = None; cur['wh'] = None; cache['sig'] = None
        refresh(_force=True); st.set('رجعت الأماكن والمقاسات اللي كانت قبل التوزيع.')

    def layouts(seed=None):
        """يقترح 10–15 توزيع ويوريهم في شبكة، والاختيار بيتطبّق على المحرر."""
        if not items:
            st.set('ضيف صور الأول.'); return
        if LAY['busy']:
            st.set('استنى الاقتراح الجاري يخلص.'); return
        try: cw_, ch_ = cwh()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        if seed is None:
            seed = int.from_bytes(os.urandom(3), 'big')
        st.set('جارٍ اقتراح التوزيعات…'); root.update_idletasks()
        try:
            cands = comp_layouts([it['cm'] for it in items], cw_, ch_, 15, seed)
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        if not cands:
            st.set('⚠ مفيش توزيع طلع — الصور مش داخلة في المقاس ده خالص.'); return
        LAY['cands'], LAY['sel'] = cands, 0
        _b = cands[0]['fill']
        st.set(f"طلع {len(cands)} توزيع — أعلى تغطية {_b*100:.0f}%"
               + ('' if _b >= 0.85 else ' — المقاس ده مش بيتعبّى بالكامل بالصور دي، ودي أقرب التوزيعات')
               + ' — اختار واحد منهم.')
        chooser()

    def chooser():
        import tkinter as tk
        from tkinter import ttk
        if LAY['win'] is not None:
            try: LAY['win'].destroy()
            except Exception: pass
        w = tk.Toplevel(root); LAY['win'] = w
        w.title('اقتراحات التوزيع — كل صورة كاملة من غير قص')
        w.transient(root)
        sw_, sh_ = root.winfo_screenwidth(), root.winfo_screenheight()
        try: cw_, ch_ = cwh()
        except Exception: cw_, ch_ = 100.0, 120.0
        W_win = int(max(720, min(1180, (sw_ or 1280) - 80)))
        H_win = int(max(520, min(820, (sh_ or 800) - 120)))
        try: w.geometry(f'{W_win}x{H_win}')
        except Exception: pass
        nc = max(1, len(LAY['cands']))
        cols = 4 if nc > 4 else nc
        rows = (nc + cols - 1) // cols
        cell_w = (W_win - 60) / float(cols)
        cell_h = (H_win - 190) / float(rows)
        TW = int(max(60, min(cell_w - 18, (cell_h - 36) * cw_ / max(ch_, 1e-6))))   # عرض المعاينة: الورقة كلها تبان
        top = ttk.Frame(w, padding=6); top.pack(fill='x')
        _best = LAY['cands'][0]['fill'] if LAY['cands'] else 0.0
        ttk.Label(top, text=f"{len(LAY['cands'])} توزيع لنفس الصور على {float(V['cw'].get()):g}×{float(V['ch'].get()):g} سم"
                           f" — أعلى تغطية {_best*100:.0f}%"
                           + ('' if _best >= 0.85 else ' — الصور دي مش بتعبّي المقاس بالكامل، ودي أقرب التوزيعات')
                           + ' — دوس على أي توزيع تختاره، وبعدها «استخدم التوزيع المحدد».',
                  anchor='e', justify='right', wraplength=900).pack(side='right')
        body = ttk.Frame(w, padding=6); body.pack(fill='both', expand=True)
        grid = ttk.Frame(body); grid.pack(fill='both', expand=True)
        pics = []
        labs = []

        def paint():
            for c_ in grid.winfo_children(): c_.destroy()
            pics.clear(); labs.clear()
            for k, cd in enumerate(LAY['cands']):
                t = cand_thumb(cd, TW)
                if t is None: continue
                ph = ImageTk.PhotoImage(t); pics.append(ph)
                cell = ttk.Frame(grid, padding=4)
                cell.grid(row=k // cols, column=k % cols, sticky='nsew')
                lbx = tk.Label(cell, image=ph, bd=3, relief='solid' if k == LAY['sel'] else 'flat',
                               highlightthickness=2,
                               highlightbackground=ACC_SEL if k == LAY['sel'] else '#cccccc')
                lbx.pack()
                ttk.Label(cell, text=f"توزيع {k+1} — تغطية {cd['fill']*100:.0f}%"
                                     + ('' if abs(cd['scale'] - 1.0) < 0.005 else
                                        (f" — مكبّر ×{cd['scale']:.2f}" if cd['scale'] > 1 else f" — مصغّر ×{cd['scale']:.2f}")),
                          anchor='e').pack(fill='x')
                labs.append((k, lbx))

                def pick(_e=None, k=k):
                    LAY['sel'] = k; paint()
                lbx.bind('<Button-1>', pick)
                lbx.bind('<Double-Button-1>', lambda _e, k=k: (LAY.__setitem__('sel', k), use()))
            for c_ in range(cols): grid.columnconfigure(c_, weight=1)
            for r_ in range(max(1, (len(labs) + cols - 1) // cols)): grid.rowconfigure(r_, weight=1)

        def use():
            if not LAY['cands']: return
            apply_cand(LAY['cands'][max(0, min(LAY['sel'], len(LAY['cands']) - 1))])
            try: w.destroy()
            except Exception: pass
            LAY['win'] = None

        def again():
            LAY['win'] = None
            try: w.destroy()
            except Exception: pass
            layouts()

        bar = ttk.Frame(w, padding=6); bar.pack(fill='x')
        ttk.Button(bar, text='استخدم التوزيع المحدد', command=use).pack(side='right', padx=4)
        ttk.Button(bar, text='اقترح توزيعات تانية', command=again).pack(side='right', padx=4)
        ttk.Button(bar, text='إلغاء', command=lambda: (w.destroy(), LAY.__setitem__('win', None))).pack(side='right', padx=4)
        paint()

    def send_frame():
        """تبعتها لأداة الفريم كصورة واحدة بمقاسها الحقيقي."""
        if not items:
            st.set('ضيف صور الأول.'); return
        try: c = cfg()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        st.set('جارٍ تجهيز الصورة المجمعة…'); root.update()
        try:
            f, px, cm, dpi = comp_to_file(files, c)
        except Exception as e:
            st.set('⚠ تعذّر تجهيز الصورة المجمعة: ' + str(e)); return
        COMP_PENDING.append({'p': f, 'px': px, 'cm': cm, 'dpi': dpi, 'name': f'مجمع {len(items)} صورة'})
        if STATE.get('open_frame'): STATE['open_frame']()
        if STATE.get('sync_frame'):
            try: STATE['sync_frame']()
            except Exception: pass
        st.set(f'اتبعتت الصورة المجمعة لأداة الفريم — {cm[0]:g}×{cm[1]:g} سم @ {dpi} dpi. حدّد التخانة واللون هناك.')

    def send_roll():
        """تبعتها لأداة الرص كصورة واحدة بمقاسها الحقيقي، ومستنية «ابدأ الرص» هناك."""
        if not items:
            st.set('ضيف صور الأول.'); return
        try: c = cfg()
        except Exception as e:
            st.set('⚠ ' + str(e)); return
        st.set('جارٍ تجهيز الصورة المجمعة…'); root.update()
        try:
            f, px, cm, dpi = comp_to_file(files, c)
        except Exception as e:
            st.set('⚠ تعذّر تجهيز الصورة المجمعة: ' + str(e)); return
        PENDING.append({'p': f, 'cm': cm, 'name': f'مجمع {len(items)} صورة'})
        if STATE.get('open_roll'): STATE['open_roll']()
        if STATE.get('sync'):
            try: STATE['sync']()
            except Exception: pass
        st.set(f'اتبعتت الصورة المجمعة لأداة الرص — {cm[0]:g}×{cm[1]:g} سم @ {dpi} dpi. دوس «ابدأ الرص» هناك.')

    # زر اقتراح التوزيعات: المستخدم عايزه فوق اللوحة مش تحت — الوظيفة زي ما هي بالظبط
    btn('اقترح توزيعات جاهزة (10–15)…', layouts)
    btn('إضافة صور…', add)
    lb = tk.Listbox(Lf, height=8, width=38, selectmode='extended'); lb.grid(row=r[0], column=0, columnspan=2, sticky='we'); r[0] += 1
    lb.bind('<Delete>', delete); sel_bind(lb)
    ttk.Label(Lf, text='اسحب أي صورة في المعاينة تحطها في مكانها • Delete يمسح المحددة • «اقترح توزيعات جاهزة» يظبطلك توزيعات تختار منها • Ctrl+كليك يزوّد/يشيل وShift+كليك للمدى وCtrl+A للكل',
              foreground='#666', wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    btn('حذف الصورة المحددة', delete)
    btn('مسح الكل', lambda: (files.clear(), items.clear(), sel.update(i=None),
                            cur.update(x=0.0, y=0.0, rowh=0.0, wh=None), refresh(_force=True)))
    ent('عرض الصورة النهائية (سم)', 'cw'); ent('طول الصورة النهائية (سم)', 'ch')
    ent('الدقة', 'res'); cmb('وحدة الدقة', 'unit', ['dpi (بكسل/بوصة)', 'بكسل/سم'])
    cmb('وضع الألوان (الإخراج)', 'mode', ['RGB', 'CMYK'])
    btn('ملف ICC للوجهة (بروفايل المعمل)…', pick)
    ttk.Label(Lf, textvariable=pl, anchor='e').grid(row=r[0], column=0, columnspan=2, sticky='e'); r[0] += 1
    cmb('Rendering Intent', 'intent', list(INTENTS))
    chk('Black Point Compensation', 'bpc'); chk('معاينة الألوان بعد التحويل (Proof)', 'proof')
    chk('خطوط قصّ', 'cut'); chk('PSD خفيف: بدون صورة مدمجة', 'lite')
    ent('جودة JPEG (50–100)', 'q'); cmb('ضغط TIFF', 'tiffc', ['LZW (بدون فقد)', 'ZIP (بدون فقد، أصغر)', 'JPEG (أصغر بكثير)'])
    for k in ('PSD', 'PDF', 'SVG', 'TIFF', 'JPG', 'PNG'):
        btn('حفظ الصورة النهائية ' + k + (' (طبقات لفوتوشوب)' if k == 'PSD' else ''), lambda k=k: run(k))
    btn('ابعت لأداة الفريم', send_frame)
    btn('رجّع التوزيع اللي قبل كده', undo_layout)
    btn('ابعت لأداة الرص', send_roll)
    ttk.Label(Lf, textvariable=st, wraplength=300, justify='right').grid(row=r[0], column=0, columnspan=2, sticky='e')
    sf = ttk.Frame(Mf); sf.pack(fill='x', padx=6)
    tx = tk.Text(sf, height=7, wrap='word', state='disabled', relief='flat', font=('Segoe UI', 10))
    tsb = ttk.Scrollbar(sf, command=tx.yview); tx.configure(yscrollcommand=tsb.set); tx.tag_configure('r', justify='right')
    tsb.pack(side='left', fill='y'); tx.pack(side='left', fill='x', expand=True)
    zf = ttk.Frame(Mf); zf.pack(fill='x', padx=6)
    ttk.Button(zf, text='زوّم +', command=lambda: zoom_set(zoom['z'] * 1.25)).pack(side='right', padx=2)
    ttk.Button(zf, text='زوّم −', command=lambda: zoom_set(zoom['z'] / 1.25)).pack(side='right', padx=2)
    ttk.Button(zf, text='ملائمة الشاشة', command=lambda: zoom_set(1.0)).pack(side='right', padx=2)
    ttk.Label(zf, textvariable=zv, foreground='#6b7280').pack(side='right', padx=8)
    cv = tk.Canvas(Mf, bg='#7a8490', width=800, height=700, confine=False, highlightthickness=0)
    sb = ttk.Scrollbar(Mf, command=cv.yview); cv.configure(yscrollcommand=sb.set)
    sb.pack(side='left', fill='y'); cv.pack(side='left', fill='both', expand=True)
    cv.bind('<Configure>', on_cv_conf)
    cv.bind('<ButtonPress-1>', on_press); cv.bind('<B1-Motion>', on_motion); cv.bind('<ButtonRelease-1>', on_release)
    for _w in (cv, LC): _w.bind('<MouseWheel>', wheel)
    refresh(_force=True)


def main():
    """شاشة البداية + التنقل: الأدوات بتفضل شغالة في الخلفية، والرجوع للرئيسية مابيقفلش حاجة ولا بيضيّع شغل."""
    import tkinter as tk
    from tkinter import ttk, messagebox
    rt = tk.Tk(); rt.withdraw(); rt.title('أداة الرول')
    win = {'roll': None, 'frame': None, 'chain': None, 'comp': None}
    start = {'w': None}
    status = tk.StringVar(value='')
    BG, CARD, CARD_H, INK, SUB, ACC = '#eef1f6', '#ffffff', '#f2f6ff', '#111827', '#6b7280', '#2f5fd0'
    KINDS = (('roll', 'رص الرول', 'صورك تترص على الرول بأفضل ترتيب، وتصدّرها PSD بطبقات أو PDF أو TIFF أو JPG أو PNG أو SVG.', roll_app),
             ('frame', 'حط فريم', 'فريم بتخانة بالسنتيمتر ولون، بيزيد على حرف الصورة من غير ما ياكل منها، وبعدها تحفظ أو تبعتها للرص.', frame_app),
             ('chain', 'رص السلاسل', 'كل صورتين (وش وضهر) وحدة واحدة فوق بعض، بتترص على ورق بمقاسك وبتكمّل على أوراق.', chain_app),
             ('comp', 'اعمل المجمع', 'بتجمّع كذا صورة بأي مقاس في صورة واحدة بمقاس انت بتحدده، وتحرّك كل صورة بالماوس، وبعدها تحفظها أو تبعتها للفريم أو للرص.', comp_app))

    def alive(w):
        try: return w is not None and bool(w.winfo_exists())
        except Exception: return False

    def center(w, W, H):
        try:
            w.update_idletasks()
            sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
            w.geometry(f'{W}x{H}+{max(0, (sw - W) // 2)}+{max(0, (sh - H) // 2 - 40)}')
        except Exception:
            w.geometry(f'{W}x{H}')

    def counts():
        """الشغل المفتوح في كل أداة (عشان الرئيسية تقول إيه اللي لسه محفوظ)."""
        out = {}
        for k in ('roll', 'frame', 'chain', 'comp'):
            f = STATE['info'].get(k)
            try: out[k] = f() if (f and alive(win[k])) else None
            except Exception: out[k] = None
        return out

    def work_txt():
        c = counts(); bits = []
        if c['roll'] is not None:
            a, b = c['roll']
            bits.append('أداة الرص: ' + (f'{a} صورة' + (f' + {b} مستنية للرص' if b else '') if (a or b) else 'مفيش صور'))
        if c['frame'] is not None:
            n = c['frame']
            bits.append('أداة الفريم: ' + (f'{n} صورة' if n else 'مفيش صور'))
        if c['chain'] is not None:
            n = c['chain']
            bits.append('رص السلاسل: ' + (f'{n} صورة ({(n + 1) // 2} وحدة)' if n else 'مفيش صور'))
        if c['comp'] is not None:
            n = c['comp']
            bits.append('اعمل المجمع: ' + (f'{n} صورة' if n else 'مفيش صور'))
        return ('الشغل المفتوح — ' + '   •   '.join(bits)) if bits else 'لسه مفيش شغل مفتوح — اختار أداة تبدأ بيها.'

    def refresh_home():
        try: status.set(work_txt())
        except Exception: pass

    def hide(w):
        try: w.withdraw()
        except Exception: pass

    def show(w):
        w.deiconify(); w.lift(); w.focus_force()

    def home(*_):
        """يرجّع الشاشة الرئيسية؛ الصور والفريمات المستنية والإعدادات بتفضل زي ما هي."""
        for k in win:
            if alive(win[k]): hide(win[k])
        if not alive(start['w']): start['w'] = build_start()
        refresh_home(); show(start['w'])

    def go(kind):
        fn = dict((k, f) for k, _t, _d, f in KINDS)[kind]
        if not alive(win[kind]):
            w = tk.Toplevel(rt); w.withdraw()
            w.protocol('WM_DELETE_WINDOW', lambda w=w: home())
            win[kind] = w
            try:
                fn(w)
            except Exception as e:
                w.destroy(); win[kind] = None
                messagebox.showerror('أداة الرول', 'تعذّر فتح الأداة:\n' + repr(e), parent=start['w'] or rt)
                return
            w.bind('<Escape>', lambda _e: home())
        hide(start['w']); show(win[kind])
        try: win[kind].state('zoomed')          # التكبير بيتطبّق بعد ما النافذة تظهر
        except Exception: pass

    STATE['go'], STATE['home'] = go, home
    STATE['open_roll'] = lambda: go('roll')
    STATE['open_frame'] = lambda: go('frame')
    STATE['open_chain'] = lambda: go('chain')
    STATE['open_comp'] = lambda: go('comp')

    def quit_app():
        n = 0
        for v in counts().values():
            if v: n += sum(v) if isinstance(v, tuple) else v
        if n and not messagebox.askyesno('خروج', f'فيه {n} صورة متحمّلة في الأدوات وهتضيع لو قفلت البرنامج.\nتقفل؟',
                                        parent=start['w'] or rt):
            return
        rt.destroy()

    def art_roll(cv):
        cv.create_rectangle(8, 10, 84, 82, fill='#e8eefc', outline='')
        for x, y, w, h in ((14, 16, 32, 42), (50, 16, 28, 26), (50, 46, 28, 26), (14, 62, 64, 14)):
            cv.create_rectangle(x, y, x + w, y + h, fill='#ffffff', outline=ACC)

    def art_frame(cv):
        cv.create_rectangle(14, 14, 78, 78, fill='#20242c', outline='')
        cv.create_rectangle(27, 27, 65, 65, fill='#ffffff', outline='#c9cfdb')

    def art_chain(cv):
        cv.create_rectangle(6, 8, 86, 84, fill='#e8eefc', outline='')
        for x, y in ((14, 16), (46, 16), (14, 46), (46, 46)):
            cv.create_rectangle(x, y, x + 26, y + 12, fill='#ffffff', outline=ACC)
            cv.create_rectangle(x, y + 13, x + 26, y + 25, fill='#ffffff', outline='#9fb3e0')

    def art_comp(cv):
        cv.create_rectangle(6, 8, 86, 84, fill='#e8eefc', outline='')
        cv.create_rectangle(12, 14, 80, 78, fill='#ffffff', outline=ACC)
        for x, y, w, h in ((18, 20, 30, 24), (34, 34, 30, 24), (22, 48, 26, 20)):
            cv.create_rectangle(x, y, x + w, y + h, fill='#dfe7fb', outline='#9fb3e0')

    def card(parent, title, sub, kind, art):
        f = tk.Frame(parent, bg=CARD, width=282, height=248, highlightbackground='#d7dce6', highlightthickness=1, cursor='hand2')
        f.pack_propagate(False)
        cvv = tk.Canvas(f, width=92, height=92, bg=CARD, highlightthickness=0, cursor='hand2')
        cvv.pack(pady=(14, 4))
        art(cvv)
        t1 = tk.Label(f, text=title, bg=CARD, fg=INK, font=('Segoe UI', 15, 'bold'), cursor='hand2')
        t1.pack()
        t2 = tk.Label(f, text=sub, bg=CARD, fg=SUB, font=('Segoe UI', 9), justify='right', wraplength=238, cursor='hand2')
        t2.pack(padx=8, pady=(6, 10))

        def paint(bg, bd):
            f.configure(bg=bg, highlightbackground=bd); cvv.configure(bg=bg); t1.configure(bg=bg); t2.configure(bg=bg)
        for w in (f, cvv, t1, t2):
            w.bind('<Enter>', lambda _e: paint(CARD_H, ACC))
            w.bind('<Leave>', lambda _e: paint(CARD, '#d7dce6'))
            w.bind('<Button-1>', lambda _e: go(kind))
        return f

    def build_start():
        w = tk.Toplevel(rt)
        w.title('أداة الرول — الرئيسية')
        w.configure(bg=BG); w.resizable(False, False)
        w.protocol('WM_DELETE_WINDOW', quit_app)
        head = tk.Frame(w, bg=BG); head.pack(fill='x', padx=34, pady=(26, 0))
        tk.Label(head, text='أداة الرول', bg=BG, fg=INK, font=('Segoe UI', 26, 'bold'), anchor='e').pack(fill='x')
        tk.Label(head, text='رصّ البورتريهات على الرول، حط فريم، رصّ السلاسل، أو اعمل المجمع',
                 bg=BG, fg=SUB, font=('Segoe UI', 10), anchor='e').pack(fill='x', pady=(6, 0))
        tk.Frame(w, bg='#d7dce6', height=1).pack(fill='x', padx=34, pady=16)
        rowf = tk.Frame(w, bg=BG); rowf.pack(fill='x', padx=34)
        for n, (kind, title, sub, _fn) in enumerate(KINDS):
            art = {'roll': art_roll, 'frame': art_frame, 'chain': art_chain, 'comp': art_comp}[kind]
            card(rowf, title, sub, kind, art).pack(side='right', padx=(0, 12) if n < len(KINDS) - 1 else (0, 0))
        foot = tk.Frame(w, bg=BG); foot.pack(fill='x', padx=34, pady=(18, 20), side='bottom')
        tk.Button(foot, text='خروج', command=quit_app, font=('Segoe UI', 10), relief='flat', bg='#dde2ea', fg=INK,
                  activebackground='#cfd6e2', padx=18, pady=4, cursor='hand2', borderwidth=0).pack(side='left')
        tk.Label(foot, textvariable=status, bg=BG, fg=SUB, font=('Segoe UI', 9), anchor='e', justify='right').pack(
            side='right', fill='x', expand=True, padx=(0, 10))
        w.update_idletasks()
        center(w, max(1040, rowf.winfo_reqwidth() + 68), 520)
        return w

    start['w'] = build_start()
    refresh_home()
    rt.mainloop()


if __name__ == '__main__':
    main()
