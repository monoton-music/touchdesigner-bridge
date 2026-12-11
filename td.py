#!/usr/bin/env python3
"""Inspect and edit a running TouchDesigner. Connect with "td.py open FILE.toe", or paste the line from "td.py setup" into TD.

  td.py guide [part of a heading]      Guide to read before use (workflow, how TD behaves, checking the image and movement)

  td.py setup                          Print the line to paste into the TD textport and copy it to the clipboard
  td.py status | reload | stop         State of the TD side, reload, stop
  td.py open FILE.toe                  Launch TD and wait until connected. Creates an empty project if FILE is missing
  td.py open FILE.toe --install        Add the loader DAT to an existing .toe, or point the one there at this bridge, then open it
                                       (original kept as .bak). Says first when a .toe opened as it is will not connect
  td.py install [FILE.toe]             Only add the loader DAT. Without FILE, add it to the running TD (save it yourself)
                                       The DAT looks first at the path from the project's folder when the bridge is in the
                                       same git checkout as the .toe, or with --relative; then at this bridge's own path
  td.py uninstall                      Remove the loader DAT from the running TD

Inspect
  td.py info                           Build, license and its limits, measured fps, skipped frames, OP count
  td.py look PATH                      A TOP as numbers: tonal spread, black and clipped area, hues, where the light sits
  td.py motion PATH [--frames 8] [--every 2]   How a TOP moves: change per step, flow speed and direction, evenness; saves a contact sheet
                                       --crop X,Y,W,H looks at one region at full detail; --follow 'EXPR' [--size 240] keeps a moving
                                       thing centred (the expression gives its pixel x, y from the top left at every shot)
  td.py compare TOP TARGET par=value ...   The same frame of a TOP with and without a change: both as numbers, how much differs and where,
                                       and a sheet of A, B and the difference. A flag works too (bypass=1). For a DAT: compare TOP DAT --swap 'OLD' --with 'NEW'
                                       Every TOP the picture is made from is cooked before each reading; a change that has not shown
                                       is held for 3 frames before it is called no difference
  td.py measure TOP [--above 0.5] [--crop X,Y,W,H]   Mean, min and max per channel and the pixels over each level (--above '0.5,0.9'),
                                       at full resolution, after every TOP it is made from has cooked
  td.py sheet TOP 'EXPR' 'EXPR' ...    Several moments on one numbered sheet: each shot in the first frame its expression is true, in order
                                       --every S --count N takes N shots S seconds apart; --cols 4 --max 480 --crop --file
  td.py record PATH [--seconds 3] [--file F] [--codec h264]   Record a TOP to a movie file, to watch the motion as it plays
  td.py trace PATH PAR ... [frames=120]    Follow parameters over time: range, speed, jolts, reversals per second, and their shape
  td.py cook [PATH] [--n 20] [--frames 60] [--type '*TOP'] [--sort gpu]   Heaviest cook times first
  td.py mem [PATH] [--n 20] [--sort cpu]                     Largest memory use first
  td.py ls [PATH] [--depth 1] [--type PAT] [--name PAT] [--pos]   List children; --pos adds where each sits in the network
  td.py find [PATH] [--name PAT] [--type PAT] [--text STR] [--expr STR]
  td.py op PATH                        Summary of one OP (type, position, connections, parameters, errors, cook)
  td.py flow COMP                      All wiring inside a COMP as a -> b
  td.py par PATH [PATTERN] [--all]     Parameter values (non-default only)
  td.py parinfo PATH [PATTERN]         Parameter definitions (label, type, menu values, range)
  td.py err [PATH]                     Errors and warnings
  td.py text PATH [--grep STR] [--start N]   DAT contents
  td.py chop PATH [PATTERN]            Current CHOP values
  td.py geo PATH [--attr 'A B']        Point counts, bounds and attribute names of a SOP or POP; --attr prints ranges and first values
  td.py pix PATH [--u 0.5 --v 0.5]     Color of one point of a TOP
  td.py top PATH [--max 768] [--crop X,Y,W,H] [--file F]   Save a TOP as PNG and return the path. Shrinks the long side by a whole factor
                                       (0 keeps every pixel); --crop saves one region, in pixels from the top left
  td.py shot [COMP] [--file F]         Save a picture of the TD window alone. With COMP, the network editor shows that COMP, framed, first:
                                       the network as a person sees it, wires and all
  td.py panel COMP [--file F]          Save a picture of a panel COMP as TD draws it (a floating viewer at its size, closed after);
                                       in Perform mode, of the Perform window
  td.py click COMP [--u 0.5 --v 0.5]   Press and release the mouse on a panel COMP (u, v from its bottom left), as a person would: its
                                       callbacks run. Says which panel took it and which panel values changed. --right, --frames N held
  td.py wait --when 'EXPR'             Return the frame and the time once a Python expression is true; holds a shell script until then
  td.py conn PATH                      Inputs and outputs
  td.py types [PATTERN]                OP types that can be created
  td.py doc NAME [--grep 'a|b'] [--start N]  Read the bundled help (noiseTOP, Noise_TOP, ...); --grep is a regular expression, case ignored

Change (each one is a single undo step)
  td.py set PATH name=value ...        Set parameters (=expr for an expression)
  td.py pulse PATH NAME                Press a pulse
  td.py flag PATH bypass=1 ...         Flags (bypass lock display render viewer allowCooking)
  td.py new PARENT TYPE [NAME] [--x N --y N] [name=value ...]   Create an OP
  td.py build PARENT -  |  build PARENT --f FILE   Create and wire several OPs. One per line:
                                       "name type [par=value ...]", "a -> b", "a -> b[1]"
                                       in a COMP that holds others, the new OPs go beside what they are wired to. Wired into an existing
                                       wire (b -> new, new -> c) they sit on it, and c and what is right of it move over when there is no room
  td.py copy SRC PARENT [NAME] | rename PATH NAME
  td.py wire SRC DST [--index 0] [--out 0] | unwire DST [--index 0]
  td.py write PATH -  |  write PATH --f FILE     Replace DAT contents (a table DAT takes tab-separated rows)
                                       a shader DAT is marked GLSL, docked to its OP and compiled; errors come back
  td.py move PATH X Y                  Set where an OP sits (network units; a node is 130 wide and 90 high)
  td.py layout COMP [--deep] [--yes]   Arrange the OPs along the wiring so none overlap; boxes keep their OPs and are refitted; --deep does every COMP below too
                                       a COMP holding OPs td.py did not place is left alone without --yes (for when you were asked to tidy it)
  td.py overlaps [COMP]                OPs lying on top of each other and wires running right to left, here and in every COMP below
  td.py box COMP 'TITLE' NAME ...       arrange these OPs of the COMP and put a titled box around them (OPs someone else placed stay where they are)
  td.py note PATH 'TEXT'              comment shown on the node. In build, text after # on a line does the same
  td.py knob COMP Name=0.5@child.par  add a custom parameter to the COMP and drive child.par from it
                                       (several at once; without @... it only adds the parameter; --page Controls)
  td.py rm PATH --yes                  Delete (without --yes, only reports what would go); '/project1/tmp*' deletes every match
  td.py undo

  td.py py 'CODE' | py --f FILE | py -   Any Python. Returns result and whatever it prints
                                       OPs it makes that lie on another are arranged afterwards, as build arranges them, and the reply
                                       lists what moved. --no-arrange (or arrange = False in the script) keeps the places it gives

The last name in PATH may use * ? (par, set, flag, rm). Example: td.py par '/project1/noise*' seed
With several TDs open, choose one with --to (part of the .toe name, or the pid) or the TOUCHDESIGNER_BRIDGE_TO environment variable.
Every command takes --limit N for the number of lines and --timeout S for the wait.
top, motion, compare and record save under the temp folder unless --file names a path. What a TD leaves there is
removed the next time a TD loads the bridge, once that TD has been gone for ten minutes.
Every command except py takes --when 'EXPR' [--wait 60]: it runs in the first frame in which the Python expression is true,
  and is refused if that does not happen within --wait seconds. The expression sees the same names as py (op, absTime, ...).
  Example: td.py top /project1/out_final --when 'absTime.seconds % 38 > 9' --max 0 --crop 800,400,320,180
The folder can be changed with the TOUCHDESIGNER_BRIDGE_DIR environment variable.
Output is UTF-8 on every system. In Git Bash on Windows, OP paths that Git Bash turned into C:/Program Files/Git/...
are turned back (MSYS_NO_PATHCONV=1 is not needed).
A git clone says when a newer version is out, checked at most once an hour; TOUCHDESIGNER_BRIDGE_UPDATE=0 turns that off.
A TD whose bridge differs from the one beside td.py is reloaded first; TOUCHDESIGNER_BRIDGE_RELOAD=0 leaves it as it is
  (for a TD that another checkout, person or agent loaded).
Windows PowerShell 5.1 drops double quotes inside an argument: for py, pipe the code to py - or pass --f FILE.
"""
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))


def _is_wsl():
    try:
        with open('/proc/version') as fp:
            return 'microsoft' in fp.read().lower()
    except OSError:
        return False


IS_WSL = _is_wsl()


class Refused(RuntimeError):
    """A reason td.py cannot go on, said in one line instead of a traceback."""


def _mount_root(conf='/etc/wsl.conf'):
    """Where WSL mounts the Windows drives, with a slash at the end: /mnt/ unless [automount] root in
    /etc/wsl.conf says otherwise (root = / puts C: at /c)."""
    import configparser
    p = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        p.read(conf, encoding='utf-8')
        root = p.get('automount', 'root', fallback='/mnt/').strip().strip('"\'')
    except (configparser.Error, OSError, UnicodeDecodeError):
        root = '/mnt/'
    return (root.rstrip('/') + '/') if root.startswith('/') else '/mnt/'


MNT = _mount_root() if IS_WSL else '/mnt/'


def _cache(update=None):
    path = os.path.expanduser('~/.cache/touchdesigner-bridge.json')
    try:
        with open(path) as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        data = {}
    if update:
        data.update(update)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fp:
            json.dump(data, fp)
    return data


def _powershell():
    """powershell.exe from WSL: on PATH, or where Windows keeps it when the distribution leaves the Windows
    folders off PATH (appendWindowsPath = false in /etc/wsl.conf)."""
    import shutil
    return shutil.which('powershell.exe') or MNT + 'c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'


def _windows_dirs():
    """Look up the Windows temp folder and home from WSL. Cached, because starting powershell is slow.
    One per line: a user name may hold a space. A cached temp folder that has gone is looked up again."""
    c = _cache()
    if 'temp' not in c or 'home' not in c or not os.path.isdir(c['temp']):
        try:
            r = subprocess.run(
                [_powershell(), '-NoProfile', '-NonInteractive', '-Command',
                 '[Console]::OutputEncoding = [Text.Encoding]::UTF8; [IO.Path]::GetTempPath(); $env:USERPROFILE'],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=30, cwd=MNT + 'c' if os.path.isdir(MNT + 'c') else None)
            out = [x.strip() for x in r.stdout.decode('utf-8', 'replace').splitlines() if x.strip()]
            detail = r.stderr.decode('utf-8', 'replace').strip()[:200] or 'no answer'
        except (OSError, subprocess.SubprocessError) as e:
            out, detail = [], str(e)
        if len(out) < 2:
            raise Refused(
                'could not ask Windows for its temp folder from WSL (%s). Set TOUCHDESIGNER_BRIDGE_DIR to the '
                'folder TD uses, such as %sc/Users/NAME/AppData/Local/Temp/touchdesigner-bridge' % (detail, MNT))
        c = _cache({'temp': from_td(out[0]), 'home': from_td(out[1])})
    return c['temp'], c['home']


def queue_dir():
    d = os.environ.get('TOUCHDESIGNER_BRIDGE_DIR')
    if d:
        # Shared with Windows through WSLENV, it arrives as C:\...: TD's own spelling of the same folder.
        return from_td(d)
    if IS_WSL:
        return os.path.join(_windows_dirs()[0], 'touchdesigner-bridge')
    # On Windows and macOS, the temp folder of the user running TD is visible as is.
    import tempfile
    return os.path.join(tempfile.gettempdir(), 'touchdesigner-bridge')


GUIDE_FRESH = 12 * 3600   # how long a reading of the guide counts, in seconds: about one working session


def guide_seen(mark=False):
    """Whether the guide was printed lately. mark records that it was (or that its absence has been pointed
    out once, which is enough)."""
    path = os.path.join(queue_dir(), 'guide_seen')
    try:
        seen = time.time() - os.path.getmtime(path) < GUIDE_FRESH
    except OSError:
        seen = False
    if mark:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as fp:
                fp.write('')
        except OSError:
            pass
    return seen


UPDATE_EVERY = 3600   # how often a checkout asks its remote for a newer version, in seconds


def newer_version(here=HERE):
    """Say when the remote branch this clone follows has commits it lacks. Asks at most once per UPDATE_EVERY,
    and only fetches: pulling is left to the person or the agent, who can read what changed first.
    Returns the message, or None. Says nothing when git is missing, offline or slow."""
    if os.environ.get('TOUCHDESIGNER_BRIDGE_UPDATE') == '0' or not os.path.exists(os.path.join(here, '.git')):
        return None
    key = 'update_checked ' + here
    if time.time() - _cache().get(key, 0) < UPDATE_EVERY:
        return None
    try:
        _cache({key: time.time()})   # first, so that commands run side by side do not all fetch
    except OSError:
        pass
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')

    def git(*a, timeout=10):
        # stdin closed: `py -` reads its script from stdin after this, and git must not take it.
        return subprocess.run(['git', '-C', here] + list(a), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, env=env)
    try:
        if git('rev-parse', '--abbrev-ref', '@{upstream}').returncode:
            return None
        if git('fetch', '--quiet', timeout=15).returncode:
            return None
        log = git('log', '--format=%s', 'HEAD..@{upstream}').stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    if not log:
        return None
    return ('touchdesigner-bridge: a newer version is out (%d commit%s: %s%s). To update: git -C "%s" pull'
            % (len(log), '' if len(log) == 1 else 's', '; '.join(log[:3]), '; ...' if len(log) > 3 else '', here))


def _same_file(td_path, local):
    """Whether a path TD gave and a local path name the same file. On Windows and WSL, compared as TD sees
    both: a path with spaces, forward slashes or .. is not turned into a local one first."""
    if IS_WSL or os.name == 'nt':
        def norm(p):
            return posixpath.normpath(p.replace('\\', '/')).lower()
        # TD gives a Windows path; a bridge loaded through a path inside WSL may come back in its local form.
        return norm(td_path) == norm(to_td(local)) or norm(from_td(td_path)) == norm(local)
    return os.path.realpath(td_path) == os.path.realpath(local)


def bridge_is_stale(d):
    """Why the TD answering in d runs a touchdesigner_bridge.py other than the one beside this td.py, or ''.
    Compared by content (a SHA-1 the bridge takes of its file when it loads), so an old copy that TD loaded
    from another folder is caught whenever it was loaded. A bridge that predates the SHA-1 is old by that
    alone. Said once per load in TD and file content, so a reload that does not take cannot repeat on every
    command."""
    try:
        with open(os.path.join(d, 'out', 'alive.json'), encoding='utf-8') as fp:
            a = json.load(fp)
        with open(os.path.join(HERE, 'touchdesigner_bridge.py'), 'rb') as fp:
            mine = hashlib.sha1(fp.read()).hexdigest()
    except (OSError, ValueError):
        return ''
    if not isinstance(a, dict):
        return ''
    if a.get('sha1') == mine:
        return ''
    if 'sha1' not in a:
        why = 'the bridge in TD was older than touchdesigner_bridge.py'
    else:
        where = a.get('file') or ''
        here = os.path.join(HERE, 'touchdesigner_bridge.py')
        same = where and _same_file(where, here)
        why = ('the bridge in TD was loaded from %s, not from %s' % (where, here) if where and not same else
               'the bridge in TD differed from touchdesigner_bridge.py')
    # One key per load in TD: a reload that does not take is not repeated, and a later load of another
    # copy into the same TD is caught again.
    key = 'reloaded %s %s' % (a.get('pid'), a.get('loaded'))
    if _cache().get(key) == mine:
        return ''
    try:
        _cache({key: mine})
    except OSError:
        pass
    return why


def reload_bridge(d, timeout):
    return send(d, '.py', setup_line() + "\nresult = 'reloaded'", timeout)


def mac_windows(pid):
    """The ordinary windows of a process on macOS that are on screen, as (id, width, height). Standard library only."""
    import ctypes
    import ctypes.util
    V, L = ctypes.c_void_p, ctypes.c_long
    cg = ctypes.CDLL(ctypes.util.find_library('CoreGraphics'))
    cf = ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))
    cg.CGWindowListCopyWindowInfo.restype, cg.CGWindowListCopyWindowInfo.argtypes = V, [ctypes.c_uint32, ctypes.c_uint32]
    cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = L, [V]
    cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = V, [V, L]
    cf.CFDictionaryGetValue.restype, cf.CFDictionaryGetValue.argtypes = V, [V, V]
    cf.CFStringCreateWithCString.restype, cf.CFStringCreateWithCString.argtypes = V, [V, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFNumberGetValue.argtypes = [V, L, V]
    cf.CFRelease.argtypes = [V]
    keys = {}

    def key(name):
        if name not in keys:
            keys[name] = cf.CFStringCreateWithCString(None, name.encode(), 0x08000100)     # UTF-8
        return keys[name]

    def num(d, name):
        v = cf.CFDictionaryGetValue(d, key(name))
        out = ctypes.c_double()
        return out.value if v and cf.CFNumberGetValue(v, 13, ctypes.byref(out)) else None  # 13: a double

    info = cg.CGWindowListCopyWindowInfo(1, 0)      # the windows on screen
    found = []
    for n in range(cf.CFArrayGetCount(info) if info else 0):
        w = cf.CFArrayGetValueAtIndex(info, n)
        # Layer 0 holds ordinary windows; a floating viewer of TD sits a few layers up (3). Menus and the
        # like sit far higher.
        if num(w, 'kCGWindowOwnerPID') != pid or not 0 <= (num(w, 'kCGWindowLayer') or 0) <= 8:
            continue
        b = cf.CFDictionaryGetValue(w, key('kCGWindowBounds'))
        found.append((int(num(w, 'kCGWindowNumber')), int(num(b, 'Width') or 0) if b else 0,
                      int(num(b, 'Height') or 0) if b else 0))
    for k in keys.values():
        cf.CFRelease(k)
    if info:
        cf.CFRelease(info)
    return found


def mac_window(pid):
    """The id of the largest ordinary window of a process on macOS, or None."""
    found = sorted(mac_windows(pid), key=lambda w: w[1] * w[2])
    return found[-1][0] if found and found[-1][1] * found[-1][2] > 0 else None


def shot(d, comp, file, timeout):
    """Save a picture of the TD window, and only that window: what a person sees in the network editor."""
    if comp:
        # Show that COMP in the network editor, framed, before the picture is taken.
        out = send(d, '.json', json.dumps({'cmd': 'show', 'args': [comp], 'kw': {}}), timeout)
        if out is None or not out['ok']:
            return 1, ((out or {}).get('error') or no_answer(d, timeout))
        time.sleep(0.5)     # the editor redraws on a later frame
    if sys.platform != 'darwin':
        # On Windows (and from WSL) TD takes the picture of its own window: a shell reached over SSH has no
        # desktop to take it from.
        kw = {'file': to_td(file)} if file else {}
        out = send(d, '.json', json.dumps({'cmd': 'window', 'args': [], 'kw': kw}), timeout)
        if out is None or not out['ok']:
            return 1, ((out or {}).get('error') or no_answer(d, timeout))
        return 0, to_local(out['result'])
    wid = mac_window(int(os.path.basename(d)))
    if wid is None:
        return 1, 'the TD window is not on screen (minimised, or on another desktop)'
    file = file or os.path.join(d, 'img', 'window.png')
    os.makedirs(os.path.dirname(os.path.abspath(file)), exist_ok=True)
    r = subprocess.run(['screencapture', '-x', '-o', '-l', str(wid), file], capture_output=True, text=True)
    if r.returncode or not os.path.exists(file):
        return 1, 'screencapture failed: %s. The TD window may be on another desktop, or the terminal may lack Screen Recording permission (System Settings > Privacy & Security)' % (r.stderr.strip() or r.returncode)
    return 0, file


def panel_mac(d, path, file, timeout):
    """Save a picture of a panel COMP as TD draws it (macOS): TD opens a floating viewer at the panel's own size,
    and the picture is of that window alone. In Perform mode it is of the Perform window."""
    pid = int(os.path.basename(d))
    before = set(w[0] for w in mac_windows(pid))
    out = send(d, '.json', json.dumps({'cmd': 'viewer', 'args': [path], 'kw': {}}), timeout)
    if out is None or not out['ok']:
        return 1, ((out or {}).get('error') or no_answer(d, timeout))
    perform = out['result'] == 'perform'
    try:
        wid, end = None, time.time() + 5
        while time.time() < end:
            if perform:
                wid = mac_window(pid)
            else:
                new = sorted((w for w in mac_windows(pid) if w[0] not in before and w[1] * w[2] > 0), key=lambda w: w[1] * w[2])
                wid = new[-1][0] if new else None
            if wid is not None:
                break
            time.sleep(0.1)
        if wid is None:
            return 1, 'the viewer of %s did not appear on screen' % path
        time.sleep(0.4)     # the viewer draws its first frames after it appears
        file = file or os.path.join(d, 'img', path.strip('/').replace('/', '_') + '_panel.png')
        os.makedirs(os.path.dirname(os.path.abspath(file)), exist_ok=True)
        r = subprocess.run(['screencapture', '-x', '-o', '-l', str(wid), file], capture_output=True, text=True)
        if r.returncode or not os.path.exists(file):
            return 1, 'screencapture failed: %s. The TD window may be on another desktop, or the terminal may lack Screen Recording permission (System Settings > Privacy & Security)' % (r.stderr.strip() or r.returncode)
        return 0, ('Perform mode is on: the Perform window: %s' if perform else '%s') % file
    finally:
        if not perform:
            send(d, '.json', json.dumps({'cmd': 'viewer', 'args': [path], 'kw': {'close': True}}), timeout)


def to_td(path):
    """Convert a local path to the path TD sees. A path that is already a Windows path is passed as it is;
    on WSL, os.path.abspath would otherwise treat 'D:\\x\\y.mp4' as a file name in the current folder."""
    if IS_WSL and re.match(r'^[A-Za-z]:[\\/]', path):
        return path
    path = os.path.abspath(path)
    if IS_WSL:
        return subprocess.run(['wslpath', '-w', path], capture_output=True, text=True).stdout.strip()
    return path


def from_td(path):
    """Convert a path returned by TD to a local path. A path with spaces is treated as one path."""
    m = re.match(r'^([A-Za-z]):[\\/](.*)$', path) if IS_WSL else None
    return '%s%s/%s' % (MNT, m.group(1).lower(), m.group(2).replace('\\', '/')) if m else path


def _build_of(path):
    """The build numbers in a path as a sort key, so the newest install comes last."""
    return [int(n) for n in re.findall(r'\d+', path)]


def installed_bins():
    """The bin folders of the builds in the default location, the oldest first."""
    import glob
    if sys.platform == 'darwin':
        # The app is named with its build (TouchDesigner 2025.33230.app); the tools sit in Contents/MacOS.
        found = glob.glob('/Applications/TouchDesigner*.app/Contents/MacOS')
    else:
        root = MNT + 'c/Program Files' if IS_WSL else os.environ.get('ProgramFiles', r'C:\Program Files')
        found = glob.glob(os.path.join(root, 'Derivative', 'TouchDesigner*', 'bin'))
    return sorted(found, key=_build_of)


def find_bin(base):
    """The TouchDesigner bin folder. Tries the environment variable, a running TD, a TD seen before, then the default location."""
    d = os.environ.get('TOUCHDESIGNER_BIN')
    if not d:
        seen = [a.get('bin') for _, a in instances(base) if a.get('bin')]
        d = from_td(seen[0]) if seen else _cache().get('bin')
    if not d or not os.path.isdir(d):
        found = installed_bins()
        d = found[-1] if found else None
    if d:
        _cache({'bin': d})
    return d


def _build_in(text):
    """A build number (2025.32460) found in a path or a line of text, as a pair of numbers. None without one."""
    m = re.search(r'(?<!\d)(\d{4})\.(\d{4,6})(?!\d)', text or '')
    return (int(m.group(1)), int(m.group(2))) if m else None


def toe_build(bin_dir, file):
    """The build a .toe was saved with, or None when it cannot be read. toeexpand -b prints it without expanding."""
    exe = os.path.join(bin_dir, 'toeexpand' + ('' if sys.platform == 'darwin' else '.exe'))
    try:
        r = subprocess.run([exe, '-b', to_td(os.path.abspath(file))], cwd=bin_dir, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in r.stdout.splitlines():
        if line.startswith('build '):
            return _build_in(line)
    return None


def bin_for(file, bin_dir, bins=None):
    """The bin folder to open file with, and a line to tell the user (or None). bin_dir is the usual choice.

    A build older than the one that saved a project skips what it does not know (every POP, in a 2023 build),
    and saving from it loses that for good. So a project goes to the build that saved it when that is
    installed, and otherwise never to an older one. TOUCHDESIGNER_BIN is taken as said.
    Returns (None, why) when only older builds are there.
    """
    if os.environ.get('TOUCHDESIGNER_BIN') or not os.path.exists(file):
        return bin_dir, None
    saved = toe_build(bin_dir, file)
    if saved is None or _build_in(bin_dir) == saved:
        return bin_dir, None
    bins = installed_bins() if bins is None else bins
    name = '%d.%d' % saved
    same = [b for b in bins if _build_in(b) == saved]
    if same:
        return same[-1], 'opening with build %s, the build that saved this project' % name
    usual = _build_in(bin_dir)
    if usual is None or usual > saved:
        return bin_dir, None
    newer = [b for b in bins if (_build_in(b) or (0, 0)) > saved]
    if newer:
        return newer[0], 'opening with build %d.%d: this project was saved with %s, which is not installed' % (_build_in(newer[0]) + (name,))
    return None, ('This project was saved with build %s, and only older builds were found. An older build skips what it '
                  'does not know, and saving from it loses that. Install %s or later, or set TOUCHDESIGNER_BIN to open it anyway.'
                  % (name, name))


LOADER = 'local/touchdesigner_bridge'


def _repo_of(path):
    """The top folder of the git checkout that holds path, or None."""
    d = os.path.realpath(path)
    while True:
        if os.path.exists(os.path.join(d, '.git')):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def bridge_relative(toe_dir, force=False):
    """The path of touchdesigner_bridge.py as seen from the folder of a .toe, with forward slashes, for the
    loader DAT to look in first. Given when asked for (force), or when the bridge and the project sit in the
    same git checkout, so the pair still finds each other on another computer. None otherwise, and when the
    two are on different drives."""
    if not force and (_repo_of(toe_dir) is None or _repo_of(toe_dir) != _repo_of(HERE)):
        return None
    bridge, folder = os.path.realpath(os.path.join(HERE, 'touchdesigner_bridge.py')), os.path.realpath(toe_dir)
    if IS_WSL:
        # TD reads the path on Windows, where /mnt/c and /mnt/d are separate drives and the WSL file system is
        # another one again: a path that climbs from one to the other means nothing there.
        def top(p):
            rest = p[len(MNT):].split('/') if p.startswith(MNT) else []
            return rest[0].lower() if len(rest) > 1 and len(rest[0]) == 1 else None
        if top(bridge) is None or top(bridge) != top(folder):
            return None
    try:
        return os.path.relpath(bridge, folder).replace(os.sep, '/')
    except ValueError:
        return None


def _literal(path):
    """A path as a Python string literal: raw, which reads best, unless the path holds a quote."""
    return "r'%s'" % path if "'" not in path and not path.endswith('\\') else repr(path)


def loader_text(rel=None):
    """Contents of the Execute DAT that loads the bridge when the project starts. It looks at the path relative
    to the project's folder first (rel, when given) and then at this bridge's own path, and says in the
    textport where it looked when neither is there."""
    paths = (["os.path.join(project.folder, %s)" % _literal(rel)] if rel else []) + \
        [_literal(to_td(os.path.join(HERE, 'touchdesigner_bridge.py')))]
    return ("# touchdesigner-bridge. Loads the bridge when the project starts. Remove with: td.py uninstall\n"
            "def onStart():\n"
            "\timport os\n"
            "\tpaths = [%s]\n"
            "\tfor path in paths:\n"
            "\t\tif os.path.isfile(path):\n"
            "\t\t\tbreak\n"
            "\telse:\n"
            "\t\tprint('touchdesigner-bridge: touchdesigner_bridge.py is not at ' + ' or '.join(paths) + '. To point "
            "this DAT at the bridge, close TD and run: td.py open THIS.toe --install')\n"
            "\t\treturn\n"
            "\ttry:\n"
            "\t\twith open(path, encoding='utf-8') as f:\n"
            "\t\t\texec(compile(f.read(), path, 'exec'), dict(globals()))\n"
            "\texcept Exception as e:\n"
            "\t\tprint('touchdesigner-bridge:', e)\n"
            "\treturn\n") % ', '.join(paths)


def loader_files(rel=None):
    """The three files of the loader DAT inside an expanded .toe. The format follows toeexpand output."""
    text = loader_text(rel).encode('utf-8')
    head = b'2\n' + bytes.fromhex('2a000000' + '01000000' * 4 + '02') + len(text).to_bytes(4, 'big')
    return [
        (LOADER + '.n', b'DAT:execute\ntile 0 0 130 90\nflags =  parlanguage 0\nend\n'),
        (LOADER + '.parm', b'?\nstart 0 on\nlanguage 0 python\n?\n'),
        (LOADER + '.text', head + text),
    ]


def _const(node):
    """The value of a constant in a syntax tree. ast.Str of Python 3.7 holds it in .s, which later versions
    warn about when it is only asked for."""
    return node.value if hasattr(node, 'value') else getattr(node, 's', None)


def loader_paths(text, toe_dir):
    """Where the text of a loader DAT looks for the bridge, as paths on this computer: a path relative to the
    project's folder is joined to toe_dir. Returns (as written, as seen here) pairs."""
    import ast
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    inside = set()
    for node in ast.walk(tree):
        # os.path.join(project.folder, '...') holds a path from the project's folder.
        if isinstance(node, ast.Call) and len(node.args) == 2 and isinstance(node.args[0], ast.Attribute) \
                and node.args[0].attr == 'folder':
            arg = node.args[1]
            value = _const(arg)
            if isinstance(value, str):
                inside.add(id(arg))
                out.append((value, os.path.normpath(os.path.join(toe_dir, value))))
    for node in ast.walk(tree):
        value = _const(node) if type(node).__name__ in ('Constant', 'Str') else None
        if isinstance(value, str) and id(node) not in inside and value.lower().endswith('.py'):
            out.append((value, from_td(value)))
    return out


def _expanded(base, file, bin_dir):
    """Expand a .toe into a work folder. Returns (work folder, run a tool there, toc lines)."""
    import shutil
    work = os.path.join(base, 'work-%d' % os.getpid())
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)

    def tool(name):
        exe = os.path.join(bin_dir, name + ('' if sys.platform == 'darwin' else '.exe'))
        r = subprocess.run([exe, 'p.toe'], cwd=work, capture_output=True, text=True)
        return r.stdout + r.stderr
    lines = None
    if os.path.exists(file):
        shutil.copyfile(file, os.path.join(work, 'p.toe'))
        said = tool('toeexpand')
        toc = os.path.join(work, 'p.toe.toc')
        if not os.path.exists(toc):
            shutil.rmtree(work, ignore_errors=True)
            raise RuntimeError('toeexpand failed: ' + said.strip())
        with open(toc, newline='') as fp:
            lines = fp.read().split('\n')
    return work, tool, lines


def _loader_text_in(work):
    """The text of the loader DAT in an expanded .toe, without the binary header in front of it. An empty DAT
    has no text file."""
    try:
        with open(os.path.join(work, 'p.toe.dir', LOADER + '.text'), 'rb') as fp:
            text = fp.read().decode('utf-8', 'replace')
    except FileNotFoundError:
        return ''
    at = text.find('# touchdesigner-bridge')
    return text[at:] if at >= 0 else text


def loader_state(base, file, bin_dir):
    """Whether an existing .toe will connect when opened: ('none', []) without the loader DAT, ('ok', paths)
    when one of the paths it looks at holds the bridge here, ('stale', paths) when none does. paths are
    (as written, as seen here) pairs."""
    import shutil
    work, _, lines = _expanded(base, file, bin_dir)
    try:
        if LOADER + '.n' not in lines:
            return 'none', []
        # From the real folder: TD follows a link in the project's path before it climbs with ..
        paths = loader_paths(_loader_text_in(work), os.path.realpath(os.path.dirname(os.path.abspath(file))))
        return ('ok' if [1 for _, here in paths if os.path.isfile(here)] else 'stale'), paths
    finally:
        shutil.rmtree(work, ignore_errors=True)


def toe_with_loader(base, file, bin_dir, relative=False):
    """Put the loader DAT into file, or point the one there at this bridge. If file is missing, create an empty
    project. TD need not be running. relative writes the path from the project's folder even when the two are
    not in one git checkout.

    Uses toeexpand and toecollapse, which ship with TD. The original file is kept as .bak.
    Returns (what was done, the paths the DAT looked at before), what was done being 'created', 'installed',
    'updated' or 'already'.
    """
    import shutil
    rel = bridge_relative(os.path.dirname(os.path.abspath(file)), relative)
    files = loader_files(rel)
    work, tool, lines = _expanded(base, file, bin_dir)
    try:
        tree, toc = os.path.join(work, 'p.toe.dir'), os.path.join(work, 'p.toe.toc')
        was = []
        if lines is not None:
            if LOADER + '.n' in lines:
                old = _loader_text_in(work)
                if old == loader_text(rel):
                    return 'already', loader_paths(old, os.path.realpath(os.path.dirname(os.path.abspath(file))))
                was = loader_paths(old, os.path.realpath(os.path.dirname(os.path.abspath(file))))
                if LOADER + '.text' not in lines:
                    lines.insert(lines.index(LOADER + '.n') + 1, LOADER + '.text')
                result = 'updated'
            else:
                # Add at the end of the /local entries. A child listed before its parent cannot be read.
                at = max(i for i, x in enumerate(lines) if x.startswith('local.') or x.startswith('local/'))
                lines[at + 1:at + 1] = [n for n, _ in files]
                result = 'installed'
            os.remove(os.path.join(work, 'p.toe'))
        else:
            os.makedirs(tree)
            for name, body in (('.start', b'cookrate 60\nrealtime on\n'),
                               ('project1.n', b'COMP:container\ntile 0 0 160 130\nflags =  viewer 1 parlanguage 0\nend\n'),
                               ('local.n', b'COMP:base\ntile -200 -175 160 130\nflags =  viewer 1 parlanguage 0\nend\n')):
                with open(os.path.join(tree, name), 'wb') as fp:
                    fp.write(body)
            lines = ['.start', 'project1.n', 'local.n'] + [n for n, _ in files] + ['']
            result = 'created'
        os.makedirs(os.path.join(tree, 'local'), exist_ok=True)
        for name, body in files:
            if result == 'updated' and not name.endswith('.text'):
                continue        # the DAT stays where its owner put it; only what it loads changes
            with open(os.path.join(tree, name), 'wb') as fp:
                fp.write(body)
        with open(toc, 'w', newline='') as fp:
            fp.write('\n'.join(lines))
        said = tool('toecollapse')
        if not os.path.exists(os.path.join(work, 'p.toe')):
            raise RuntimeError('toecollapse failed: ' + said.strip())
        if result in ('installed', 'updated'):
            shutil.copyfile(file, file + '.bak')
        shutil.copyfile(os.path.join(work, 'p.toe'), file)
        return result, was
    finally:
        shutil.rmtree(work, ignore_errors=True)


def launch(bin_dir, file):
    """Launch TD. Returns without waiting."""
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform == 'darwin':
        # bin_dir is NAME.app/Contents/MacOS. Open by the bundle path: the app name carries the build.
        app = os.path.dirname(os.path.dirname(os.path.abspath(bin_dir)))
        subprocess.Popen(['open', '-n', '-a', app if app.endswith('.app') else 'TouchDesigner', file], **quiet)
    else:
        subprocess.Popen([os.path.join(bin_dir, 'TouchDesigner.exe'), to_td(file)], cwd=bin_dir,
                         start_new_session=True, **quiet)


def setup_line():
    """The line to paste into the TD textport, written with the path TD sees."""
    # compile() with the path, so the bridge knows which file it was loaded from.
    p = to_td(os.path.join(HERE, 'touchdesigner_bridge.py'))
    return "exec(compile(open(r'%s', encoding='utf-8').read(), r'%s', 'exec'))" % (p, p)


def copy_to_clipboard(text):
    for cmd in (['clip.exe'], ['pbcopy'], ['clip']):
        try:
            subprocess.run(cmd, input=text.encode('utf-16-le' if 'clip' in cmd[0] else 'utf-8'), check=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            continue
    return False


ALIVE_SECONDS = 10   # a heartbeat older than this means the TD is not answering


def _fs_now(base):
    """The time by the clock of the file system that holds base: the modification time of a file written there
    now. From WSL the queue is on Windows, and a WSL clock that has drifted (it can, after the computer sleeps)
    would call every heartbeat old. None when nothing can be written there."""
    probe = os.path.join(base, '.clock-%d' % os.getpid())
    try:
        with open(probe, 'w') as fp:
            fp.write('')
        return os.path.getmtime(probe)
    except OSError:
        return None
    finally:
        try:
            os.remove(probe)
        except OSError:
            pass


def heartbeats(base):
    """Every TD that has written a heartbeat in base, alive or not, as (folder, state, seconds since) triples."""
    found = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return found
    for name in names:
        d = os.path.join(base, name)
        a = None
        for attempt in range(4):
            # TD rewrites this file every few frames. Read at that instant it is missing, locked (Windows) or
            # half written, which is not the same as a TD that has gone: look again before giving up on it.
            try:
                with open(os.path.join(d, 'out', 'alive.json'), encoding='utf-8') as fp:
                    a = json.load(fp)
                break
            except FileNotFoundError:
                if not os.path.isdir(os.path.join(d, 'out')):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.03)
        if isinstance(a, dict) and isinstance(a.get('time'), (int, float)):
            found.append((d, a, time.time() - a['time']))
    if IS_WSL and any(not 0 <= age < ALIVE_SECONDS for _, _, age in found):
        now = _fs_now(base)
        if now is not None:
            found = [(d, a, now - a['time']) for d, a, _ in found]
    return found


def instances(base):
    """The TDs that are responding, as (folder, state) pairs. Each TD process has its own folder."""
    # A little ahead is a clock that differs by a moment, not a TD from the future.
    return [(d, a) for d, a, age in heartbeats(base) if -ALIVE_SECONDS < age < ALIVE_SECONDS]


def _ago(seconds):
    seconds = max(0, int(round(seconds)))
    return '%d s' % seconds if seconds < 120 else '%d min' % (seconds // 60) if seconds < 7200 else '%d h' % (seconds // 3600)


def not_responding(base, to=None):
    """Why no TD can be picked: where td.py looked, and the TDs that stopped answering and when."""
    gone = sorted(((age, a) for _, a, age in heartbeats(base) if not -ALIVE_SECONDS < age < ALIVE_SECONDS),
                  key=lambda x: x[0])
    lines = ['TD is not responding (looked in %s).' % base]
    for age, a in gone[:3]:
        lines.append('  %s (pid %s) last answered %s ago: it is busy (a long cook, a dialog box), paused in the '
                     'debugger, or closed' % (a.get('toe'), a.get('pid'), _ago(age)))
    if not os.path.isdir(base):
        lines.append('  No TD has loaded the bridge on this computer yet.')
    elif IS_WSL and not os.environ.get('TOUCHDESIGNER_BRIDGE_DIR'):
        lines.append('  From WSL this is the Windows temp folder; a TD started with another TEMP, or with '
                     'TOUCHDESIGNER_BRIDGE_DIR set, answers elsewhere.')
    lines.append('  td.py open FILE.toe launches TD with the bridge; td.py setup prints the line to paste into the '
                 'textport of a TD that is already open.')
    return '\n'.join(lines)


def pick(base, to=None):
    """Pick one target. to is part of a .toe name or a pid. Returns the reason when none can be picked."""
    found = instances(base)
    every = found
    if to is not None:
        found = [(d, a) for d, a in found if str(to) == str(a.get('pid')) or str(to).lower() in str(a.get('toe', '')).lower()]
    if len(found) == 1:
        return found[0][0], None
    if not found:
        if every:
            return None, 'no TD matches --to %s. running: %s' % (to, ', '.join(
                '%s (pid %s)' % (a.get('toe'), a.get('pid')) for d, a in every))
        return None, not_responding(base, to)
    return None, 'multiple TDs. choose with --to: ' + ', '.join('%s (pid %s)' % (a['toe'], a.get('pid')) for d, a in found)


# Options that never take a value, so that the argument after one stays positional: py --no-arrange 'CODE'.
SWITCHES = ('no-arrange', 'relative', 'install', 'yes', 'deep', 'all', 'pos', 'right')


def parse(argv):
    """Split positional arguments from --key value. Values are read as JSON when they parse."""
    def val(s):
        try:
            return json.loads(s)
        except ValueError:
            return s
    args, kw, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith('--') and len(a) > 2:
            if a[2:] not in SWITCHES and i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                kw[a[2:]] = val(argv[i + 1])
                i += 2
            else:
                kw[a[2:]] = True
                i += 1
        else:
            args.append(a)
            i += 1
    return args, kw


def to_local(text):
    """On WSL, convert returned Windows paths to /mnt/x."""
    if not IS_WSL:
        return text
    # A path inside this WSL distribution comes back as \\wsl.localhost\NAME\... (or \\wsl$\NAME\...).
    distro = os.environ.get('WSL_DISTRO_NAME')
    if distro:
        text = re.sub(r'\\\\wsl(?:\.localhost|\$)\\%s((?:\\[^\s"\\]+)*)' % re.escape(distro),
                      lambda m: m.group(1).replace('\\', '/') or '/', text, flags=re.I)
    return re.sub(r'\b([A-Za-z]):\\([^\s"]*)',
                  lambda m: '%s%s/%s' % (MNT, m.group(1).lower(), m.group(2).replace('\\', '/')), text)


def send(d, ext, body, timeout):
    rid = '%d-%s' % (time.time() * 1000, uuid.uuid4().hex[:6])
    req = os.path.join(d, 'in', rid + ext)
    try:
        with open(req + '.tmp', 'w', encoding='utf-8') as fp:
            fp.write(body)
        os.replace(req + '.tmp', req)
    except OSError:
        return None     # the TD has gone and its folder with it; no_answer says so
    res = os.path.join(d, 'out', rid + '.json')
    end = time.time() + timeout
    while time.time() < end:
        try:
            with open(res, encoding='utf-8') as fp:
                out = json.load(fp)
        except (OSError, ValueError):
            time.sleep(0.002)
            continue
        os.remove(res)
        return out
    try:
        os.remove(req)
    except OSError:
        pass
    return None


def no_answer(d, timeout):
    """Why a request sent to the TD in d got no answer within timeout seconds."""
    try:
        with open(os.path.join(d, 'out', 'alive.json'), encoding='utf-8') as fp:
            a = json.load(fp)
        age = time.time() - a['time']
        if IS_WSL and not 0 <= age < ALIVE_SECONDS:
            now = _fs_now(os.path.dirname(d))
            age = age if now is None else now - a['time']
    except (OSError, ValueError, KeyError, TypeError):
        return 'no answer: the TD (pid %s) has gone. td.py status lists the TDs that respond' % os.path.basename(d)
    if age < ALIVE_SECONDS:
        return ('no answer within %g s, though %s (pid %s) is still running frames. The request may take longer: '
                'give more time with --timeout S' % (timeout, a.get('toe'), a.get('pid')))
    return ('no answer within %g s: %s (pid %s) has not run a frame for %s. It is busy (a long cook, a dialog box), '
            'paused in the debugger, or closed' % (timeout, a.get('toe'), a.get('pid'), _ago(age)))


def utf8_stdio():
    """Read and write UTF-8 whatever the console's code page. On Windows Python otherwise writes cp1252 (or the
    local code page) and stops with UnicodeEncodeError at the first Japanese comment in a DAT, and reads a
    script piped to py - in that code page too."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            # utf-8-sig on stdin: Windows PowerShell puts a byte order mark in front of what it pipes to a
            # program when $OutputEncoding is UTF-8, and Python cannot compile a script that starts with one.
            stream.reconfigure(encoding='utf-8-sig' if stream is sys.stdin else 'utf-8',
                               errors='replace' if stream is not sys.stdin else 'strict')
        except (AttributeError, ValueError, OSError):
            pass


def read_text(path):
    """A script, DAT text or build spec from a file. Windows PowerShell 5.1 writes UTF-8 with a byte order
    mark (Set-Content -Encoding utf8) or UTF-16 (Out-File and >); both are read as written."""
    try:
        with open(path, 'rb') as fp:
            data = fp.read()
    except OSError as e:
        raise Refused('cannot read %s: %s' % (path, e.strerror or e))
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = data.decode('utf-16')
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError as e:
            raise Refused('%s is not UTF-8 (%s). Save it as UTF-8' % (path, e))
    return text.replace('\r\n', '\n')


def read_stdin():
    """The script or text piped in, without a byte order mark and with \\n line ends."""
    try:
        text = sys.stdin.read()
    except UnicodeDecodeError as e:
        raise Refused('what was piped in is not UTF-8 (%s). In Windows PowerShell 5.1, run '
                         '$OutputEncoding = [Text.UTF8Encoding]::new($false) first, or pass the file with --f' % e)
    return text.lstrip('\ufeff').replace('\r\n', '\n')


def _msys_dir(path):
    """path, or the folder above it, when that folder is an MSYS root (it holds usr/bin/msys-2.0.dll), with
    forward slashes. Git for Windows sets EXEPATH to its bin folder on some installs (C:\\Program Files\\Git\\bin)
    and to its top folder on others."""
    path = path.replace('\\', '/').rstrip('/')
    for d in (path, path.rsplit('/', 1)[0] if '/' in path else path):
        if os.path.isfile(os.path.join(d, 'usr', 'bin', 'msys-2.0.dll')):
            return d
    return None


def msys_root(argv=()):
    """The Windows folder that a POSIX path starting with / is turned into by Git Bash (MSYS), with forward
    slashes, or None outside Git Bash. Git Bash rewrites every argument that looks like a POSIX path before
    Python sees it, so /project1/noise1 arrives as C:/Program Files/Git/project1/noise1. Looked for only when
    an argument starts with a drive; then asked of cygpath, else taken from EXEPATH, else from the argument
    itself (the part of it that holds usr/bin/msys-2.0.dll)."""
    if os.name != 'nt':
        return None
    drives = [m.group(1) for m in (re.match(r'^(?:[^=]*=)?([A-Za-z]:[\\/].*)$', a) for a in argv) if m]
    if not drives:
        return None
    try:
        root = subprocess.run(['cygpath', '-m', '/'], capture_output=True, text=True, timeout=5).stdout.strip()
        root = _msys_dir(root) if root else None
    except (OSError, subprocess.SubprocessError):
        root = None
    if not root and os.environ.get('EXEPATH'):
        root = _msys_dir(os.environ['EXEPATH'])
    if not root:
        for path in drives:
            parts = re.split(r'[\\/]', path)
            for k in range(2, len(parts) + 1):
                root = _msys_dir('/'.join(parts[:k]))
                if root and root == '/'.join(parts[:k]):
                    break
                root = None
            if root:
                break
    return root


# Commands whose positional arguments are files on this computer, not OP paths.
FILE_ARGS = ('open', 'install', 'guide', 'setup')


def undo_msys(argv, root):
    """Turn arguments Git Bash rewrote back into the OP paths that were typed: the whole argument, or the value
    after name= (Git Bash rewrites that part too). Options (--file F) are left alone, being files."""
    if not root or not argv or argv[0] in FILE_ARGS:
        return argv
    pre = root.lower() + '/'
    out, skip = [argv[0]], False
    for a in argv[1:]:
        if skip:
            out.append(a)
            skip = False
            continue
        if a.startswith('--'):
            skip = a[2:] in ('file', 'f')
            out.append(a)
            continue
        head, eq, tail = a.partition('=') if '=' in a and not a.replace('\\', '/').lower().startswith(pre) else ('', '', a)
        t = tail.replace('\\', '/')
        if t.lower() == root.lower() or t.lower() == pre[:-1]:
            tail = '/'
        elif t.lower().startswith(pre):
            tail = '/' + t[len(pre):]
        out.append(head + eq + tail)
    return out


def _max_shots(args):
    return max(len(args) - 1, 1)


def main():
    utf8_stdio()
    argv = undo_msys(sys.argv[1:], msys_root(sys.argv[1:]))
    said = newer_version()
    if said:
        print(said, file=sys.stderr)
    if not argv or argv[0] in ('help', '-h', '--help'):
        print(__doc__.strip())
        return 0
    if argv[0] == 'guide':
        # The guide on what to know before use. Given part of a heading, prints only that section.
        with open(os.path.join(HERE, 'GUIDE.md'), encoding='utf-8') as fp:
            parts = re.split(r'(?m)^(?=## )', fp.read())
        if len(argv) > 1:
            parts = [x for x in parts[1:] if argv[1].lower() in x.split('\n', 1)[0].lower()] or \
                ['no such section. sections: ' + ', '.join(x.split('\n', 1)[0][3:] for x in parts[1:])]
        print(''.join(parts).strip())
        guide_seen(mark=True)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == 'setup':
        line = setup_line()
        print(line)
        print('Paste into the TD textport (Alt+T) and run.' +
              (' Copied to the clipboard.' if copy_to_clipboard(line) else ''), file=sys.stderr)
        return 0
    base = queue_dir()
    if cmd == 'status':
        found = instances(base)
        for d, a in found:
            print('running: %s build %s pid %s frame %d' % (a['toe'], a['build'], a.get('pid'), a['frame']))
        if not found:
            print('not running (%s)' % base)
        return 0 if found else 1

    args, kw = parse(rest)
    try:
        timeout = float(kw.pop('timeout', 30))
        if 'when' in kw and cmd not in ('open', 'install', 'py'):
            timeout += float(kw.get('wait', 60))     # the TD side holds the command until the moment comes
    except (TypeError, ValueError):
        print('--timeout and --wait take a number of seconds', file=sys.stderr)
        return 2
    if cmd in ('open', 'install') and args:
        # With the loader DAT in the .toe, just opening it connects. This works without TD running.
        file = args[0]
        bin_dir = find_bin(base)
        if bin_dir is None:
            print('TouchDesigner not found. Set TOUCHDESIGNER_BIN to its bin folder.', file=sys.stderr)
            return 2
        state, was = 'kept', []
        try:
            if cmd == 'open' and os.path.exists(file) and not kw.get('install'):
                # Opened as it is. Say first when it will not connect, rather than after the wait. A file the
                # tools cannot read is still opened: TD may read what toeexpand of this build cannot.
                try:
                    looked, was = loader_state(base, file, bin_dir)
                except (RuntimeError, OSError) as e:
                    print('note  could not look for the loader DAT in %s (%s); opening it anyway' % (file, e), file=sys.stderr)
                    looked, was = 'unknown', []
                if looked == 'none':
                    print('note  %s has no loader DAT, so TD will open without the bridge. Close TD and run '
                          'td.py open %s --install (the original is kept as .bak), or paste the line from td.py setup '
                          'into its textport' % (file, file), file=sys.stderr)
                elif looked == 'stale':
                    print('note  the loader DAT in %s looks for the bridge at %s, and it is not there on this '
                          'computer. Close TD and run td.py open %s --install to point it at %s (the original is kept '
                          'as .bak)' % (file, ' and '.join(w for w, _ in was), file, os.path.join(HERE, 'touchdesigner_bridge.py')),
                          file=sys.stderr)
                state = 'kept ' + looked
            else:
                if kw.get('relative') and bridge_relative(os.path.dirname(os.path.abspath(file)), True) is None:
                    print('note  --relative left out: the bridge and %s are on different drives, or one of them is '
                          'inside WSL, so no path leads from one to the other on Windows' % file, file=sys.stderr)
                state, was = toe_with_loader(base, file, bin_dir, relative=bool(kw.get('relative')))
        except (RuntimeError, OSError) as e:
            print(e, file=sys.stderr)
            return 1
        said_paths = ' and '.join(w for w, _ in was)
        if state == 'updated':
            print('pointed the loader DAT in %s at this bridge%s. it looked at %s before. the original is kept as .bak'
                  % (file, '' if not bridge_relative(os.path.dirname(os.path.abspath(file)), bool(kw.get('relative')))
                     else ', by its path from the project folder first', said_paths))
        elif cmd == 'install':
            print({'created': 'created %s', 'already': 'already installed: %s',
                   'installed': 'installed into %s. the original is kept as .bak'}[state] % file)
        if cmd == 'install':
            return 0
        bin_dir, said = bin_for(file, bin_dir)
        if bin_dir is None:
            print(said, file=sys.stderr)
            return 2
        if said:
            print(said)
        before = {a.get('pid') for _, a in instances(base)}
        launch(bin_dir, file)
        end = time.time() + float(kw.get('wait', 90))
        while time.time() < end:
            for _, a in instances(base):
                if a.get('pid') not in before:
                    print('running: %s build %s pid %s' % (a['toe'], a['build'], a.get('pid')))
                    return 0
            time.sleep(0.3)
        if state in ('kept none', 'kept stale'):
            print('Launched, but no response, for the reason given above.', file=sys.stderr)
        else:
            print('Launched, but no response. Look in the TD textport for a line from touchdesigner-bridge: it says '
                  'why the bridge did not load.', file=sys.stderr)
        return 3
    d, why = pick(base, kw.pop('to', os.environ.get('TOUCHDESIGNER_BRIDGE_TO')))
    if d is None:
        print(why, file=sys.stderr)
        return 2
    stale = cmd not in ('reload', 'stop', 'uninstall') and bridge_is_stale(d)
    if stale and os.environ.get('TOUCHDESIGNER_BRIDGE_RELOAD') == '0':
        # Someone else's TD, or another checkout in use against the same TD: leave its bridge as it is.
        print('touchdesigner-bridge: %s; left as it is (TOUCHDESIGNER_BRIDGE_RELOAD=0)' % stale, file=sys.stderr)
    elif stale:
        out = reload_bridge(d, timeout)
        print('touchdesigner-bridge: %s: ' % stale +
              ('reloaded' if out and out['ok'] else 'reload failed, run td.py reload'), file=sys.stderr)
    if cmd == 'shot':
        code, said = shot(d, args[0] if args else None, kw.get('file'), timeout)
        print(said, file=sys.stderr if code else sys.stdout)
        return code
    if cmd == 'panel' and sys.platform == 'darwin':
        if not args:
            print('usage: td.py panel PATH [--file F]', file=sys.stderr)
            return 2
        if 'when' in kw:
            # The picture is taken here, so the moment is waited for first, inside TD, as --when does.
            out = send(d, '.json', json.dumps({'cmd': 'wait', 'args': [], 'kw': {'when': kw['when'], 'wait': kw.get('wait', 60)}}), timeout)
            if out is None or not out['ok']:
                print(((out or {}).get('error') or no_answer(d, timeout)), file=sys.stderr)
                return 1
        code, said = panel_mac(d, args[0], kw.get('file'), timeout)
        print(said, file=sys.stderr if code else sys.stdout)
        return code
    if cmd == 'py':
        if 'f' in kw:
            code = read_text(kw['f'])
        elif args and args[0] == '-':
            code = read_stdin()
        elif args:
            code = args[0]
        else:
            print('no code', file=sys.stderr)
            return 2
        if kw.get('no-arrange'):
            # With an option, py goes as a JSON request; plain py stays a .py file, which older bridges read.
            out = send(d, '.json', json.dumps({'cmd': 'py', 'args': [code], 'kw': {'arrange': False}}), timeout)
        else:
            out = send(d, '.py', code, timeout)
    else:
        if cmd == 'install':
            # The running TD knows its project folder, which gives the path from there to this bridge.
            folder = from_td(dict(instances(base)).get(d, {}).get('folder') or '')
            args = [loader_text(bridge_relative(folder, bool(kw.pop('relative', False))) if folder else None)]
        if cmd in ('compare', 'record', 'sheet', 'panel') and isinstance(kw.get('file'), str):
            kw['file'] = to_td(kw['file'])       # TD writes the file, so give it a path it can see
        if cmd == 'record':
            try:
                timeout += float(kw.get('seconds', 3))
            except (TypeError, ValueError):
                pass
        if cmd == 'sheet':
            # Each shot may wait for its moment.
            try:
                timeout += max(0.0, float(kw['every']) * int(kw.get('count', 8)) if 'every' in kw
                               else float(kw.get('wait', 60)) * _max_shots(args))
            except (TypeError, ValueError):
                pass
        if cmd in ('set', 'flag', 'new', 'knob', 'trace', 'box', 'compare'):
            # Positional arguments of the form name=value are passed as parameters.
            for p in [a for a in args if '=' in a]:
                k, v = p.split('=', 1)
                try:
                    kw[k] = json.loads(v)
                except ValueError:
                    kw[k] = v
            args = [a for a in args if '=' not in a]
        elif cmd in ('write', 'build'):
            key = 'text' if cmd == 'write' else 'spec'
            if 'f' in kw:
                kw[key] = read_text(kw.pop('f'))
            elif len(args) > 1 and args[1] == '-':
                kw[key] = read_stdin()
                args = args[:1]
        elif cmd in ('top', 'motion') and isinstance(kw.get('file'), str):
            # TD writes the file, so give it a path it can see.
            kw['file'] = to_td(kw['file'])
        elif cmd == 'reload':
            out = reload_bridge(d, timeout)
            print(out['result'] if out and out['ok'] else ((out or {}).get('error') or no_answer(d, timeout)))
            return 0 if out and out['ok'] else 1
        out = send(d, '.json', json.dumps({'cmd': cmd, 'args': args, 'kw': kw}), timeout)

    if out is None:
        print(no_answer(d, timeout), file=sys.stderr)
        return 3
    if out.get('stdout'):
        sys.stdout.write(to_local(out['stdout']))
    if not out['ok']:
        sys.stderr.write(out['error'].rstrip('\n') + '\n')
        typed = (cmd == 'py' and 'f' not in kw and args[:1] != ['-']) or 'when' in kw
        if os.name == 'nt' and typed and 'SyntaxError' in out['error']:
            print(QUOTES_HINT, file=sys.stderr)
        return 1
    r = out.get('result')
    if r is not None:
        print(to_local(r) if isinstance(r, str) else json.dumps(r, ensure_ascii=False))
    if cmd in ('new', 'build', 'copy', 'write', 'layout', 'box', 'py') and not guide_seen(mark=True):
        # Said once, by the first command that builds, to an agent that went straight to the commands.
        print('note  read the guide before building, if you have not (`td.py guide`, or GUIDE.md): how to leave '
              'a network a person can work with, when to use operators or code, how TD behaves')
    return 0


# Windows PowerShell 5.1 (and PowerShell before 7.3) passes an argument to a program without the double quotes
# inside it, so py 'op("/project1")' arrives as op(/project1).
QUOTES_HINT = ('note  if this was typed in Windows PowerShell 5.1: it drops the double quotes inside an argument, so '
               'op("/a") arrives as op(/a). Use single quotes inside (\'op(\'\'/a\'\')\'), pipe the code to py -, '
               'or save it and pass --f FILE')


def run():
    try:
        return main()
    except Refused as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(run())
