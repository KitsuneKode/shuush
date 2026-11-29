import os, sys, termios, tty
fd = sys.stdin.fileno()
tty.setraw(fd)
NAMES = {b"\r": "Enter", b"\x1b": "Esc", b"\t": "Tab", b"\x1b[Z": "S-Tab", b"\x1b[A": "Up", b"\x1b[B": "Down",
         b"\x1b[C": "Right", b"\x1b[D": "Left", b"\x03": "C-c", b"\x17": "C-w", b"\x15": "C-u", b"\x7f": "BS",
         b"\x1b[13;2u": "S-Enter", b"\x1b[27;2;13~": "S-Enter"}
n, printable, keys = 0, 0, []
sys.stdout.write("\033]2;%sREADY\007" % os.environ.get("PROBE_NAME", "")); sys.stdout.flush()
while True:
    b = os.read(fd, 256)
    if not b:
        break
    i = 0
    while i < len(b):
        hit = next((k for k in sorted(NAMES, key=len, reverse=True) if b.startswith(k, i)), None)
        if hit:
            keys.append(NAMES[hit])
            n += hit == b"\r"
            i += len(hit)
        elif 32 <= b[i] < 127:
            printable += 1
            keys.append("P")
            i += 1
        else:
            keys.append("x%02x" % b[i])
            i += 1
    sys.stdout.write("\033]2;%sENTER %d · K %s · V %d\007" % (os.environ.get("PROBE_NAME", ""), n, " ".join(keys[-6:]), printable)); sys.stdout.flush()
