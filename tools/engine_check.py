#!/usr/bin/env python3
"""Engine-neutral live check of terminal modes across detach/reattach/takeover.

usage: engine_check.py SHPOOL_BINARY ENGINE   (ENGINE: vt100 | vterm)

Runs its own daemon on a private socket and config (the real daemon is not touched).
Instead of matching exact bytes, it feeds what each client receives into a small model of a
terminal's modes (alternate screen, kitty keyboard stacks per screen, mouse 1000, focus 1004,
modifyOtherKeys, cursor style) and checks the state the client's terminal ends up in.
Reattach checks start the model "dirty" (every mode on, as a tab left by a session in Claude
would be), so a restore that doesn't reset first fails them."""
import fcntl, os, pty, re, select, shutil, struct, subprocess, sys, tempfile, termios, time

BIN, ENGINE = sys.argv[1], sys.argv[2]
TMP = tempfile.mkdtemp(prefix='shp-', dir=os.path.expanduser('~/.cache'))
SOCK, CFG = f'{TMP}/s.sock', f'{TMP}/config.toml'
open(CFG, 'w').write(f'session_restore_engine = "{ENGINE}"\nprompt_prefix = ""\n')
NAME = f'modetest-{os.getpid()}'
results = []


class Term:
    """What a terminal's modes are after it has been sent some bytes."""
    SEQ = re.compile(rb'\x1bc|\x1b\[([?<>=]?)([\d;:]*)( ?)([A-Za-z~])')

    def __init__(self, dirty=False):
        self.alt = dirty
        self.kitty = [[1] if dirty else [], [5] if dirty else []]   # stacks: normal, alternate
        self.mouse = self.focus = dirty
        self.mok = 2 if dirty else 0
        self.cursor = 5 if dirty else 0

    def feed(self, data):
        for m in self.SEQ.finditer(data):
            if m.group(0) == b'\x1bc':
                self.__init__()
                continue
            pre, params, inter, final = m.group(1), m.group(2), m.group(3), m.group(4)
            nums = [int(p) if p else 0 for p in params.replace(b':', b';').split(b';')] if params else []
            stack = self.kitty[self.alt]
            if pre == b'?' and final in b'hl':
                on = final == b'h'
                for n in nums:
                    if n in (1049, 1047, 47): self.alt = on
                    elif n in (1000, 1002, 1003): self.mouse = on
                    elif n == 1004: self.focus = on
            elif pre == b'>' and final == b'u':
                stack.append(nums[0] if nums else 0)
            elif pre == b'<' and final == b'u':
                for _ in range(nums[0] if nums else 1):
                    if stack: stack.pop()
            elif pre == b'=' and final == b'u':
                flags, mode = (nums + [0, 1])[:2]
                cur = stack[-1] if stack else 0
                new = flags if mode == 1 else cur | flags if mode == 2 else cur & ~flags
                if stack: stack[-1] = new
                else: stack.append(new)
            elif pre == b'>' and final == b'm' and nums and nums[0] == 4:
                self.mok = nums[1] if len(nums) > 1 else 0
            elif inter == b' ' and final == b'q':
                self.cursor = nums[0] if nums else 0

    def flags(self, screen):
        s = self.kitty[screen]
        return s[-1] if s else 0

    def state(self):
        return dict(alt=self.alt, kitty_normal=self.flags(0), kitty_alt=self.flags(1),
                    mouse=self.mouse, focus=self.focus, mok=self.mok, cursor=self.cursor)


NEUTRAL = dict(alt=False, kitty_normal=0, kitty_alt=0, mouse=False, focus=False, mok=0, cursor=0)
SESSION = dict(alt=True, kitty_normal=1, kitty_alt=5, mouse=True, focus=True, mok=2, cursor=5)


def state_of(data, dirty):
    t = Term(dirty)
    t.feed(data)
    return t.state()


def diff(got, want):
    return {k: (got[k], want[k]) for k in want if got[k] != want[k]}


class Client:
    def __init__(self, *args):
        pid, fd = pty.fork()
        if pid == 0:
            os.environ['TERM'] = 'xterm-256color'
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
            os.execv(BIN, [BIN, '-s', SOCK, '-c', CFG, 'attach', *args, NAME])
        self.pid, self.fd, self.buf = pid, fd, b''

    def read(self, secs):
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                try:
                    d = os.read(self.fd, 65536)
                except OSError:
                    return self.buf
                if not d:
                    return self.buf
                self.buf += d
        return self.buf

    def wait_for(self, pat, secs=10):
        end = time.time() + secs
        while time.time() < end:
            if re.search(pat, self.buf, re.S):
                return True
            self.read(0.1)
        return False

    def send(self, data):
        os.write(self.fd, data)

    def exited(self, secs=5):
        end = time.time() + secs
        while time.time() < end:
            self.read(0.1)
            p, _ = os.waitpid(self.pid, os.WNOHANG)
            if p:
                return True
        return False

    def detach(self):
        self.send(b'\x00'); time.sleep(0.2); self.send(b'\x11')   # Ctrl-Space Ctrl-q
        return self.exited(5)


def shp(*args):
    return subprocess.run([BIN, '-s', SOCK, '-c', CFG, *args], capture_output=True, text=True)


def wait_detached(secs=5):
    end = time.time() + secs
    while time.time() < end:
        if any(l.split('\t')[0].strip() == NAME and 'disconnected' in l for l in shp('list').stdout.splitlines()):
            return True
        time.sleep(0.1)
    return False


def check(name, ok, detail=''):
    results.append((name, ok))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'   {detail}'))


SET = (b"printf '\\e[>1u\\e[?1049h\\e[>5u\\e[?1000h\\e[?1004h\\e[>4;2m\\e[5 q';"
       b" echo modes-\"\"on\r")
CLEAR = b"printf '\\e[<u\\e[?1000l\\e[?1004l\\e[>4m\\e[?1049l\\e[<u\\e[0 q'; echo modes-\"\"off\r"

daemon = subprocess.Popen([BIN, '-s', SOCK, '-c', CFG, 'daemon'], stdout=subprocess.DEVNULL,
                          stderr=open(f'{TMP}/daemon.log', 'w'))
try:
    for _ in range(50):
        if os.path.exists(SOCK): break
        time.sleep(0.1)
    print(f'== {shp("version").stdout.strip()}, engine {ENGINE}')

    a = Client()
    a.read(2)
    a.send(SET)
    check('modes set in the session', a.wait_for(rb'modes-on', 5), a.buf[-300:])
    a.read(0.5)
    check('detach: client exits', a.detach())
    got = state_of(a.buf, False)
    check('detach: client terminal left neutral', got == NEUTRAL, diff(got, NEUTRAL))

    wait_detached()
    b = Client()
    b.read(2)
    for dirty in (False, True):
        got = state_of(b.buf, dirty)
        how = 'dirty' if dirty else 'clean'
        check(f'reattach ({how} terminal): every session mode restored', got == SESSION, diff(got, SESSION))

    mark = len(b.buf)
    c = Client('-f')
    c.read(2)
    got = state_of(c.buf, False)
    check('takeover: new client (clean terminal) gets the session modes', got == SESSION, diff(got, SESSION))
    check('takeover: old client exits', b.exited(5))
    got = state_of(b.buf, False)
    check('takeover: old client terminal left neutral', got == NEUTRAL, diff(got, NEUTRAL))

    c.send(CLEAR)
    check('modes cleared in the session', c.wait_for(rb'modes-off', 5), c.buf[-300:])
    c.read(0.5)
    c.detach()
    wait_detached()
    d = Client()
    d.read(2)
    got = state_of(d.buf, True)
    check('reattach after clearing (dirty terminal): nothing left on', got == NEUTRAL, diff(got, NEUTRAL))

    d.send(b'exit\r')
    check('shell exit: client exits', d.exited(5))
    got = state_of(d.buf, False)
    check('shell exit: client terminal left neutral', got == NEUTRAL, diff(got, NEUTRAL))
finally:
    shp('kill', NAME)
    daemon.terminate()
    try:
        daemon.wait(5)
    except subprocess.TimeoutExpired:
        daemon.kill()
    shutil.rmtree(TMP, ignore_errors=True)

print(f'\n{sum(ok for _, ok in results)}/{len(results)} passed')
sys.exit(0 if all(ok for _, ok in results) else 1)
