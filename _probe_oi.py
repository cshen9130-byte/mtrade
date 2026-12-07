import struct
import live_positions as lp

OUT = lp.Path(__file__).with_name("_probe_oi.txt")
handle = lp.kernel32.OpenProcess(0x0410, False, lp.find_pid())
lines = []

def dump(data, base, at, title):
    blob = data[max(0, at - 16) : at + 0x120]
    origin = 16 if at >= 16 else at
    lines.append(title + " " + hex(base + at))
    for i in range(0, len(blob) - 8):
        v = struct.unpack_from("<d", blob, i)[0]
        if v == v and 1 < abs(v) < 1e8:
            lines.append(f"  d {i - origin:+d} {v:.6g}")
    for i in range(0, len(blob) - 4, 4):
        n = struct.unpack_from("<I", blob, i)[0]
        if 1000 < n < 5000000 and blob[i:i+4] != b"\x00\x00\x00\x00":
            lines.append(f"  i {i - origin:+d} {n}")

n = 0
for base, size in lp.regions(handle):
    data = lp.read(handle, base, size)
    if not data or n >= 2:
        continue
    start = 0
    while n < 2:
        at = data.find(b"MA701\x00", start)
        if at < 0:
            break
        start = at + 1
        if data[at + 31 : at + 35] == b"CZCE":
            dump(data, base, at, "MA")
            n += 1
    start = 0
    while n < 2:
        at = data.find(b"bu2701\x00", start)
        if at < 0:
            break
        start = at + 1
        if data[at + 31 : at + 35] == b"SHFE":
            dump(data, base, at, "bu")
            n += 1
            break
lp.kernel32.CloseHandle(handle)
OUT.write_text("\n".join(lines) or "none", encoding="utf-8")
print("n", n)
