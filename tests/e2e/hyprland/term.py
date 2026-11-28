import os, sys, termios, tty
fd = sys.stdin.fileno()
tty.setraw(fd)
n = 0
sys.stdout.write("\033]2;READY\007"); sys.stdout.flush()
while True:
    b = os.read(fd, 1)
    if not b:
        break
    if b in (b"\r", b"\n"):
        n += 1
        sys.stdout.write("\033]2;ENTER %d\007" % n); sys.stdout.flush()
