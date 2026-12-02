"""Search a RenderDoc capture (converted with `renderdoccmd convert -c zip.xml`) for camera matrices taken from a
memory snapshot (tools/debug/ext_read.py), and summarise constant-buffer updates.

    python -I tools/debug/rdc_constants.py <capture.zip.xml> <mem.json>
"""
import collections
import json
import re
import sys
import zipfile

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

xml_path, mem_path = sys.argv[1], sys.argv[2]
xml = open(xml_path, encoding="utf-8").read()
z = zipfile.ZipFile(xml_path[: -len(".xml")])

blobs = []
for idx, body in re.findall(r'<chunk id="\d+" chunkIndex="(\d+)" name="ID3D11DeviceContext::Unmap"(.*?)</chunk>', xml, re.S):
    res = re.search(r'name="pResource"[^>]*>(\d+)<', body)
    b = re.search(r'byteLength="(\d+)">(\d+)</buffer>', body)
    if res and b:
        blobs.append((int(idx), int(res.group(1)), int(b.group(1)), int(b.group(2))))
for idx, body in re.findall(r'<chunk id="\d+" chunkIndex="(\d+)" name="ID3D11DeviceContext::UpdateSubresource"(.*?)</chunk>', xml, re.S):
    res = re.search(r'name="pDstResource"[^>]*>(\d+)<', body)
    b = re.search(r'name="pSrcData"[^>]*byteLength="(\d+)">(\d+)</buffer>', body)
    if res and b:
        blobs.append((int(idx), int(res.group(1)), int(b.group(1)), int(b.group(2))))
blobs = [b for b in blobs if b[2] <= 65536]   # constant-buffer sized updates only
print(f"{len(blobs)} Unmap/UpdateSubresource blobs, {len(set(r for _, r, _, _ in blobs))} resources")
print("most frequent (resource, bytes):", collections.Counter((r, l) for _, r, l, _ in blobs).most_common(10))

m = json.load(open(mem_path, encoding="utf-8"))
cam = m["cams"][0]
P = np.array(cam["P"]).reshape(4, 4)
V = np.array(cam["views"][0]["V"]).reshape(4, 4)
C = np.array(cam["views"][1]["V"]).reshape(4, 4)
base = {"P": P, "V": V, "C": C, "V@P": V @ P, "V@Pt": V @ P.T, "Vt@Pt": V.T @ P.T, "P@V": P @ V, "Pt@Vt": P.T @ V.T}
cands = dict(base)
cands.update({k + "^T": v.T for k, v in base.items()})
names = list(cands)
mats = np.stack([cands[k].ravel() for k in names])          # (K, 16)
tol = 2e-3 * np.maximum(1.0, np.abs(mats))

hits = collections.Counter()
first = {}
for idx, res, ln, bl in blobs:
    data = z.read("%06d" % bl)
    f = np.frombuffer(data[: len(data) // 4 * 4], dtype="<f4").astype(np.float64)
    if len(f) < 16:
        continue
    win = sliding_window_view(f, 16)                          # (N, 16)
    # compare every window against every candidate
    diff = np.abs(win[:, None, :] - mats[None, :, :]) <= tol[None, :, :]
    ok = diff.all(axis=2)                                     # (N, K)
    for off, k in zip(*np.nonzero(ok)):
        key = (names[k], res, ln, int(off))
        hits[key] += 1
        first.setdefault(key, idx)
for key, n in hits.most_common(20):
    print("match", key, "x", n, "first chunk", first[key])
if not hits:
    print("no exact camera matrix found; nearest windows to V@Pt by max abs error:")
    target = (V @ P.T).ravel()
    best = []
    for idx, res, ln, bl in blobs:
        data = z.read("%06d" % bl)
        f = np.frombuffer(data[: len(data) // 4 * 4], dtype="<f4").astype(np.float64)
        if len(f) < 16:
            continue
        win = sliding_window_view(f, 16)
        for name in ("V@Pt", "Vt@Pt", "P", "V"):
            t = cands[name].ravel()
            err = np.abs(win - t).max(axis=1)
            j = int(err.argmin())
            best.append((float(err[j]), name, res, ln, j, idx))
    for b in sorted(best)[:10]:
        print("  ", b)
