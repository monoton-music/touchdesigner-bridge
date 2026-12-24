# The side that runs inside TouchDesigner. Load it with exec from the textport.
#
#   exec(open(r'C:\path\to\touchdesigner-bridge\touchdesigner_bridge.py', encoding='utf-8').read())
#
# Every frame it looks for requests placed in touchdesigner-bridge/<pid>/in under the temp folder, runs
# them on TD's main thread and writes the results to out. It opens no port. It creates no nodes
# of its own, so nothing is left in the .toe and it is gone when TD closes. To stop it, send td.py stop.
#
# TD objects can only be touched from the main thread, so instead of another thread or a socket,
# it calls itself again every frame with a delayed run(). delayRef is op.TDResources because with
# the default root the delay does not advance while the timeline is paused, and requests would
# go unanswered.
#
# To avoid depending on a particular build, it uses only long-standing APIs and falls back to the
# old name when a newer attribute is missing (_attr). The syntax also stays within Python 3.5.
import contextlib
import difflib
import fnmatch
import functools
import hashlib
import html
import inspect
import io
import json
import linecache
import math
import os
import re
import shlex
import sys
import tempfile
import time
import traceback
import types

_max = max  # kept because some commands take an argument named max

_HEARTBEAT_FRAMES = 60

# One folder per process, so requests do not mix when several TDs are open.
_dir = os.path.join(
    os.environ.get('TOUCHDESIGNER_BRIDGE_DIR') or os.path.join(tempfile.gettempdir(), 'touchdesigner-bridge'),
    str(os.getpid()))
_in = os.path.join(_dir, 'in')
_out = os.path.join(_dir, 'out')
_img = os.path.join(_dir, 'img')
for _d in (_in, _out, _img):
    os.makedirs(_d, exist_ok=True)

_STALE_SECONDS = 600


def _sweep(base, keep, now=None):
    """Remove the folders left by TD processes that have gone: their requests, replies and saved images.
    A folder belongs to a process that has gone when its heartbeat is missing or has not been written for
    ten minutes. A running TD writes it about once a second, also while the timeline is paused."""
    import shutil
    now = time.time() if now is None else now
    gone = 0
    try:
        names = os.listdir(base)
    except OSError:
        return gone
    for name in names:
        d = os.path.join(base, name)
        if not name.isdigit() or name == keep or not os.path.isdir(d):
            continue
        try:
            beat = os.path.getmtime(os.path.join(d, 'out', 'alive.json'))
        except OSError:
            try:
                beat = os.path.getmtime(d)
            except OSError:
                continue
        if now - beat > _STALE_SECONDS:
            shutil.rmtree(d, ignore_errors=True)
            gone += 1
    return gone


try:
    _sweep(os.path.dirname(_dir), str(os.getpid()))
except Exception:
    pass

# The generation number is shared across the TD process so that a reload stops the old loop.
_state = sys.modules.setdefault('_touchdesigner_bridge_state', types.SimpleNamespace(gen=0))
_state.gen += 1
_gen = _state.gen
_loaded = time.time()


def _source():
    """The file this bridge was loaded from and the SHA-1 of its content, which td.py compares with the file
    beside it to reload a bridge that differs. The file is known when the code was compiled with its path
    (the loader DAT and td.py do so); a bridge pasted as text has none."""
    path = sys._getframe(1).f_code.co_filename
    try:
        with open(path, 'rb') as fp:
            return path, hashlib.sha1(fp.read()).hexdigest()
    except (OSError, TypeError, ValueError):
        return '', None


_file, _sha1 = _source()
_ticks = [0]
_pending = []  # requests that span several frames (generators)


# ---- Helpers that keep the output short ----

def _attr(o, names, default=0.0):
    """Try the names newest first. Some attributes are missing in some builds."""
    for n in names:
        v = getattr(o, n, None)
        if v is not None:
            return v
    return default


_CPU = ('cpuCookTime', 'cookTime')
_GPU = ('gpuCookTime',)


class Refused(Exception):
    """A wrong call. Returns only a message that shows how to fix it, with no traceback."""


def _o(path):
    if any(ch in str(path) for ch in '*?['):
        # op() would quietly return the first match, and the command would act on that one alone.
        raise Refused('%s is a pattern, and this command takes one OP. * ? work in the last name for: '
                      'par set flag rm' % path)
    o = op(path)
    if o is None:
        # Walk up to where the path exists and add the near names found there.
        parts = str(path).strip('/').split('/')
        base, missing = root, parts[0] if parts else ''
        for i, part in enumerate(parts):
            nxt = op('/' + '/'.join(parts[:i + 1]))
            if nxt is None:
                missing = part
                break
            base = nxt
        names = [c.name for c in base.findChildren(maxDepth=1)] if base.isCOMP else []
        near = difflib.get_close_matches(missing, names, 5, 0.4) or names[:12]
        raise Refused('no such OP: %s. %s has: %s' % (path, base.path, ' '.join(near) or '(no children)'))
    return o


def _need(o, *families):
    """Check that the OP is of a family the command can handle."""
    if o.family not in families:
        raise Refused('%s is a %s, not a %s' % (o.path, o.OPType, ' or '.join(families)))
    return o


def _os(path):
    """If the last name has * ? [, return every matching child of its parent."""
    path = str(path)
    head, _, tail = path.rstrip('/').rpartition('/')
    if not any(ch in tail for ch in '*?['):
        return [_o(path)]
    found = [c for c in _o(head or '/').findChildren(maxDepth=1) if fnmatch.fnmatchcase(c.name, tail)]
    if not found:
        raise Refused('nothing matches %s' % path)
    return found


_SEQ_PAR = re.compile(r'^([a-z]+?)(\d+)[a-z]')


def _par(o, name):
    p = getattr(o.par, name, None)
    if p is None:
        # A parameter of a sequence block that does not exist yet (attr3func when there are 2 blocks):
        # add blocks up to that one.
        m = _SEQ_PAR.match(name)
        seq = getattr(getattr(o, 'seq', None), m.group(1), None) if m else None
        if seq is not None and int(m.group(2)) < 64:
            try:
                if seq.numBlocks <= int(m.group(2)):
                    seq.numBlocks = int(m.group(2)) + 1
                p = getattr(o.par, name, None)
            except Exception:
                p = None
    if p is None:
        raise _no_par(o, name)
    return p


def _no_par(o, name):
    near = difflib.get_close_matches(name, [q.name for q in o.pars('*')], 6, 0.4)
    return Refused('no such par: %s on %s. near: %s (td.py parinfo %s)' % (
        name, o.path, ' '.join(near) or '-', o.path))


def _clip(lines, limit):
    if limit and len(lines) > limit:
        return lines[:limit] + ['... +%d more. narrow the query or pass --limit N' % (len(lines) - limit)]
    return lines


def _num(v):
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, float):
        return '%g' % round(v, 5)
    return str(v)


def _rel(o, base):
    p = o.path
    b = base.path.rstrip('/')
    return p[len(b) + 1:] if p.startswith(b + '/') else p


def _match(value, pattern):
    return pattern is None or fnmatch.fnmatchcase(value.lower(), str(pattern).lower())


# ---- Commands. They return a string. yield waits one frame. ----

def c_ls(path='/', depth=1, type=None, name=None, limit=80, pos=False):
    """List children. relative path, type, [child count], [B=bypass X=cooking off]; pos adds where each sits."""
    o = _o(path)
    lines = []
    for k in o.findChildren(maxDepth=depth):
        if not (_match(k.OPType, type) and _match(k.name, name)):
            continue
        s = '%s %s' % (_rel(k, o), k.OPType)
        if k.isCOMP:
            s += ' [%d]' % len(k.children)
            if not getattr(k, 'allowCooking', True):
                s += ' X'
        if getattr(k, 'bypass', False):
            s += ' B'
        if pos:
            s += '  at %s %s' % (getattr(k, 'nodeX', '?'), getattr(k, 'nodeY', '?'))
        lines.append(s)
    return '\n'.join(_clip(lines, limit)) or '(none)'


def _par_lines(o, pattern='*', all=False):
    lines = []
    for p in o.pars(pattern):
        # Custom parameters are the controls someone put there: shown even at the value they were made with.
        if not all and p.isDefault and not getattr(p, 'isCustom', False):
            continue
        # TD makes every TOP with Viewer Smoothness at nearest while calling linear the default.
        if not all and p.name == 'filtertype' and str(p.val) == 'nearest':
            continue
        mode = str(p.mode).split('.')[-1]
        try:
            val = _num(p.eval())
        except Exception as e:
            val = '<%s>' % e.__class__.__name__
        s = '%s=%s' % (p.name, val)
        if mode == 'EXPRESSION':
            s += '  expr: %s' % p.expr
        elif mode == 'BIND':
            s += '  bind: %s' % getattr(p, 'bindExpr', '')
        elif mode == 'EXPORT':
            s += '  (export)'
        lines.append(s)
    return lines


def c_op(path, limit=40):
    """Summary of one OP. Type, flags, position, connections, non-default parameters, errors, cook."""
    o = _o(path)
    flags = [n for n in ('bypass', 'lock') if getattr(o, n, False)]
    if o.isCOMP and not getattr(o, 'allowCooking', True):
        flags.append('cooking-off')
    head = '%s %s at %s %s' % (o.path, o.OPType, getattr(o, 'nodeX', '?'), getattr(o, 'nodeY', '?'))
    if flags:
        head += ' [%s]' % ' '.join(flags)
    if o.isCOMP:
        head += ' children %d' % len(o.children)
    if getattr(o, 'isTOP', False):
        head += ' %dx%d' % (o.width, o.height)
    lines = [
        head,
        'in: %s' % (' '.join(i.path for i in o.inputs) or '-'),
        'out: %s' % (' '.join(i.path for i in o.outputs) or '-'),
        'cook: cpu %.3f ms gpu %.3f ms, total %s, last at frame %s (now %s)' % (
            _attr(o, _CPU), _attr(o, _GPU), getattr(o, 'totalCooks', '?'), _num(o.cookAbsFrame), _num(absTime.frame)),
    ]
    for label, text in (('E', o.errors()), ('W', o.warnings())):
        for ln in (text or '').splitlines():
            if ln.strip():
                lines.append('%s %s' % (label, ln.strip()))
    return '\n'.join(lines + _clip(_par_lines(o), limit))


def c_flow(path, limit=120):
    """Wiring inside a COMP, all of it as a -> b. Unconnected OPs are listed at the end."""
    o = _o(path)
    kids = o.findChildren(maxDepth=1)
    edges, wired = [], set()
    for k in kids:
        for i, src in enumerate(k.inputs):
            if src is None:
                continue
            edges.append('%s -> %s%s' % (_rel(src, o), k.name, '[%d]' % i if i else ''))
            wired.update((src.path, k.path))
    loose = [k.name for k in kids if k.path not in wired]
    lines = _clip(edges, limit)
    if loose:
        lines.append('unwired: %s' % ' '.join(loose[:60]) + (' ...' if len(loose) > 60 else ''))
    return '\n'.join(lines) or '(empty)'


def c_par(path, pattern='*', all=False, limit=80):
    """Parameters. Only non-default ones unless all is set. Expressions are shown after expr:."""
    return '\n'.join('%s %s\n%s' % (o.path, o.OPType, '\n'.join(_clip(_par_lines(o, pattern, all), limit))
                                    or '(all default)') for o in _os(path))


def c_err(path='/', limit=40):
    """Errors and warnings, including descendants."""
    o = _o(path)
    # At the root, look only at the children findChildren returns, to keep out warnings from TD's own /ui and /sys.
    targets = o.findChildren(maxDepth=1) if o.path == '/' else [o]
    # The same message shows up on many OPs, so group by message and print only the count and the first place.
    groups, order = {}, []
    # scriptErrors holds what a parameter expression or a callback raised: TD keeps those apart from errors.
    for label, method in (('E', 'errors'), ('E', 'scriptErrors'), ('W', 'warnings')):
        for t in targets:
            try:
                found = getattr(t, method)(recurse=True) or ''
            except Exception:
                found = ''
            for ln in found.splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                m = re.search(r'\s*\((/[^()]*)\)$', ln)
                where = m.group(1) if m else ''
                msg = re.sub(r'^(/\S*:)?\s*(Warning|Error):\s*', '', ln[:m.start()] if m else ln)
                key = (label, msg)
                if key not in groups:
                    groups[key] = [0, where, []]
                    order.append(key)
                groups[key][0] += 1
                groups[key][2].append(where)
    lines = []
    for label, msg in order:
        n, where, places = groups[(label, msg)]
        lines.append('%s%s %s%s' % (label, ' x%d' % n if n > 1 else '', msg, '  @ ' + where if where else ''))
        if _LIMITED.search(msg):
            lines.extend(_limited(places))
    if o.path.count('/') <= 1:  # the root, or a COMP right under it such as /project1
        lines += _perform_trouble()
    # A GLSL TOP reads three inputs; a fourth is outside sTD2DInputs and reads as black, with no error from TD.
    for g in [o] + list(o.findChildren() if hasattr(o, 'findChildren') else []):
        if getattr(g, 'OPType', '') == 'glslTOP' and len([i for i in g.inputs if i is not None]) > 3:
            lines.append('W %s has %d inputs, but a GLSL TOP reads only three: use a GLSL Multi TOP  @ %s'
                         % (g.name, len([i for i in g.inputs if i is not None]), g.path))
    # Nor does TD report a channel that holds Infinity or NaN, and one of them reaching a shader that keeps its own
    # state (particles, feedback) ruins it for good. Only CHOPs that are cooking anyway are read.
    for c in [o] + list(o.findChildren() if hasattr(o, 'findChildren') else []):
        if getattr(c, 'family', '') == 'CHOP' and c.cookAbsFrame >= absTime.frame - 2:
            bad = _bad_channels(c)
            if bad:
                lines.append('W %s: %s. td.py nan finds where such values start  @ %s' % (c.name, bad, c.path))
    return '\n'.join(_clip(lines, limit)) or 'no errors, no warnings'


def _bad_channels(c, most=4):
    """The channels of a CHOP that hold a value that is not finite, as text, or ''."""
    try:
        bad = [k.name for k in c.chans() if not all(math.isfinite(v) for v in k.vals)]
    except Exception:
        return ''
    return 'channels are not finite (NaN or infinite): %s%s' % (
        ' '.join(bad[:most]), ' ... %d in all' % len(bad) if len(bad) > most else '') if bad else ''


def _bad_pars(o, most=4):
    """The driven parameters of an OP whose value is not finite: as text with their expressions (or ''), and the
    OPs those values come from. A constant is what someone typed, so it is not looked at."""
    bad, refs = [], []
    try:
        pars = o.pars()
    except Exception:
        return '', refs
    for p in pars:
        try:
            if p.mode == ParMode.CONSTANT:
                continue
            v = p.eval()
        except Exception:
            continue        # an expression that raises is what err reports
        if not isinstance(v, float) or math.isfinite(v):
            continue
        expr = str(getattr(p, 'expr', '') or '') if p.mode == ParMode.EXPRESSION else ''
        bad.append(p.name + (' = ' + expr[:80] if expr else ''))
        for name in re.findall(r"""\bop\(\s*['"]([^'"]+)['"]""", expr):
            refs.append(op(name) if name.startswith('/') else getattr(_up(o), 'op', op)(name))
        if not expr:
            refs.append(getattr(p, 'exportOP', None) or getattr(getattr(p, 'bindMaster', None), 'owner', None))
    refs = [r for r in refs if hasattr(r, 'path') and r.path != o.path]
    return ('parameters are not finite: %s%s' % (', '.join(bad[:most]), ' ...' if len(bad) > most else '') if bad else ''), refs


def _bad_pixels(o):
    """How much of a TOP is not finite, as text, or ''. Only a float format can hold such a value."""
    import numpy
    a = o.numpyArray()
    if a is None:
        raise ValueError('no pixels')
    if a.dtype.kind != 'f':
        return ''
    ok = numpy.isfinite(a)
    if ok.all():
        return ''
    n = int((~ok.all(axis=2)).sum())
    return '%d of %d pixels are not finite (NaN or infinite)' % (n, a.shape[0] * a.shape[1])


def _flat(values):
    """The numbers in a list of points: plain numbers, or a tuple or vector for each point."""
    for v in values:
        if isinstance(v, (int, float)):
            yield v
        else:
            yield from v


def _bad_points(o):
    """How many values of a SOP's or POP's points are not finite, by attribute, as text, or ''. A generator: it reads
    a part of the points per frame, because each value passes through Python."""
    bad = []
    if o.family == 'POP':
        for name in [a.name for a in o.pointAttributes]:
            i, n, count = 0, 0, int(o.numPoints())
            while i < count:
                vals = o.points(name, startIndex=i, count=min(30000, count - i))
                if not len(vals):
                    break           # fewer points than a moment ago
                n += sum(1 for v in _flat(vals) if not math.isfinite(v))
                i += len(vals)
                yield
            if n:
                bad.append('%s (%d values)' % (name, n))
    else:
        names, i, found = [(a.name, int(a.size)) for a in o.pointAttribs], 0, {}
        count = o.numPoints             # taken once: a SOP that grows would never be read to its end
        while i < count:
            pts = o.points              # by number: a slice of it walks from the first point every time
            for pt in (pts[k] for k in range(i, min(i + 5000, count, len(pts)))):
                for name, vals in [('P', (pt.x, pt.y, pt.z))] + [
                        (a, [getattr(pt, a)[k] for k in range(size)]) for a, size in names]:
                    for v in vals:
                        if isinstance(v, float) and not math.isfinite(v):
                            found[name] = found.get(name, 0) + 1
            i += 5000
            yield
        bad = ['%s (%d values)' % kv for kv in found.items()]
    return 'points are not finite (NaN or infinite): %s' % ', '.join(bad) if bad else ''


def c_nan(path='/', all=False, limit=30):
    """Values that are not finite (NaN or infinite) and where they start: CHOP channels, parameters driven by an
    expression, a bind or an export, TOPs in a float format, and the points of SOPs and POPs. Of the OPs under a COMP,
    those that cook now are read (--all: every one); of a single OP, it and all it is made from. One TOP, or a part of
    the points of one OP, is read per frame."""
    o = _o(path)
    if o.isCOMP:
        ops, whole = [o] + list(o.findChildren()), False
    else:
        ops, whole = [o], True
    now = absTime.frame
    queue = [k for k in ops if all or whole or k.family not in ('TOP', 'CHOP', 'SOP', 'POP') or k.cookAbsFrame >= now - 2]
    idle = len(ops) - len(queue)
    seen, bad, unread, count = set(k.path for k in queue), {}, [], {'TOP': 0, 'CHOP': 0, 'points': 0}
    t0 = time.perf_counter()
    while queue:
        k = queue.pop(0)
        try:
            text, refs = _bad_pars(k)
            said = [text]
            if k.family == 'CHOP':
                count['CHOP'] += 1
                said.append(_bad_channels(k))
            elif k.family == 'TOP' and 'float' in str(getattr(k, 'pixelFormat', 'float')).lower():
                count['TOP'] += 1
                said.append(_bad_pixels(k))
                yield
                t0 = time.perf_counter()
            elif k.family in ('SOP', 'POP'):
                count['points'] += 1
                said.append((yield from _bad_points(k)))
                t0 = time.perf_counter()
            said = [t for t in said if t]
        except Exception as e:
            unread.append('%s (%s)' % (k.path, e.__class__.__name__))
            continue
        if said:
            bad[k.path] = (k, '; '.join(said), refs)
        if said or whole:
            # What feeds a broken OP is read too, even when it is not cooking: it may be where the value starts.
            for i in _sources(k) + refs:
                if i.path not in seen:
                    seen.add(i.path)
                    queue.append(i)
        if time.perf_counter() - t0 > 0.004:    # leave the frame to the project
            yield
            t0 = time.perf_counter()
    lines = []
    read = 'read %d float TOPs, %d CHOPs, the points of %d SOPs and POPs, and the driven parameters of %d OPs' % (
        count['TOP'], count['CHOP'], count['points'], len(seen))
    if idle:
        read += '; %d that are not cooking were left out (--all reads them)' % idle
    if unread:
        read += '; could not read %s' % ', '.join(unread[:3]) + (' ...' if len(unread) > 3 else '')
    if not bad:
        return 'nothing found. ' + read
    first = [p for p, (k, _, refs) in bad.items() if not [i for i in _sources(k) + refs if i.path in bad and i.path != p]]
    lines.append('%d OPs hold values that are not finite. %s' % (len(bad), read))
    if first:
        lines.append('they start at (nothing that feeds these holds one):')
        lines += _clip(['%s %s  %s' % (p, bad[p][0].OPType, bad[p][1]) for p in first], limit)
    else:
        lines.append('every one of them is fed by another, so a loop keeps the values: reset it after its source is mended')
    rest = [p for p in bad if p not in first]
    if rest:
        lines.append('and reach:' if first else 'in the loop and after it:')
        lines += _clip(['%s %s  %s' % (p, bad[p][0].OPType, bad[p][1]) for p in rest], limit)
    return '\n'.join(lines)


_LIMITED = re.compile(r'resolution limited', re.I)


def _limited(places, most=12):
    """For the TOPs a license shrank: the size each asked for and the size it was made at. The size asked for is
    known when the TOP sets its own; one that takes it from its input says only what it was made at."""
    out = []
    for where in places[:most]:
        o = op(where) if where else None
        if o is None or getattr(o, 'family', '') != 'TOP':
            continue
        asked = ''
        try:
            mode = str(o.par.outputresolution.eval())
            own = (int(o.par.resolutionw.eval()), int(o.par.resolutionh.eval()))
            if mode == 'custom':
                asked = '%dx%d' % own
            elif not [i for i in o.inputs if i is not None] and _max(own) > 1280:
                # With nothing wired in, a generator uses its own size; only a size over the limit can be
                # what was shrunk. A file or a device brings its own size, which is not known here.
                asked = '%dx%d (its own size, with nothing wired in)' % own
            else:
                asked = 'its size from %s' % mode
        except Exception:
            pass
        out.append('    %s asks %s, made at %dx%d' % (o.path, asked or '(not known)', o.width, o.height))
    if len(places) > most:
        out.append('    ... and %d more' % (len(places) - most))
    return out


def _perform_trouble():
    """What would leave the Perform window (F1) empty: TD reports none of it. The project names a Window COMP
    for Perform mode (/perform by default, which a new project may not have), and that COMP names what it shows."""
    try:
        where = project.performWindowPath
    except Exception:
        return []
    w = where if hasattr(where, 'path') else op(str(where or ''))
    if w is None:
        return ['W Perform mode shows %s, which does not exist: F1 opens an empty window. Make a Window COMP that '
                'shows the output and set project.performWindowPath to it' % (where or '(nothing)')]
    if getattr(w, 'OPType', '') != 'windowCOMP':
        return []
    try:
        shown = w.par.winop.eval()
    except Exception:
        shown = None
    if shown is None:
        return ['W Perform mode shows %s, whose Window Operator is empty or missing: F1 opens an empty window' % w.path]
    return []


def c_find(path='/', name=None, type=None, text=None, expr=None, limit=60):
    """Search by name, type, a string in DAT text, or a string in parameter expressions."""
    o = _o(path)
    lines = []
    for k in o.findChildren():
        if not (_match(k.name, name) and _match(k.OPType, type)):
            continue
        if text is not None:
            if not k.isDAT:
                continue
            try:
                if str(text) not in k.text:
                    continue
            except Exception:
                continue
        if expr is not None:
            hit = [p.name for p in k.pars('*') if str(p.mode).endswith('EXPRESSION') and str(expr) in p.expr]
            if not hit:
                continue
            lines.append('%s %s  %s' % (k.path, k.OPType, ' '.join(hit[:8])))
            continue
        lines.append('%s %s' % (k.path, k.OPType))
    return '\n'.join(_clip(lines, limit)) or '(none)'


def c_text(path, grep=None, start=1, limit=60):
    """DAT contents, with line numbers."""
    o = _need(_o(path), 'DAT')
    lines = []
    for i, ln in enumerate(o.text.splitlines(), 1):
        if i < start or (grep is not None and str(grep) not in ln):
            continue
        lines.append('%d: %s' % (i, ln))
    return '\n'.join(_clip(lines, limit)) or '(empty)'


def c_chop(path, pattern='*', limit=60):
    """Current values of CHOP channels."""
    o = _need(_o(path), 'CHOP')
    lines = []
    for c in o.chans(pattern):
        vals = c.vals
        lo, hi = min(vals), max(vals)
        if lo == hi:
            lines.append('%s=%s' % (c.name, _num(lo)))
        else:
            lines.append('%s %s..%s' % (c.name, _num(lo), _num(hi)))
    return '%s %dch x %d\n%s' % (o.path, o.numChans, o.numSamples, '\n'.join(_clip(lines, limit)))


def c_conn(path):
    """Input and output connections."""
    o = _o(path)
    return 'in: %s\nout: %s' % (
        ' '.join(i.path for i in o.inputs) or '-',
        ' '.join(i.path for i in o.outputs) or '-')


def _region(a, crop):
    """Cut a region out of an image array whose first row is the top. crop is 'x,y,w,h' in pixels from the
    top left corner. What falls outside the image is left black."""
    import numpy
    try:
        x, y, w, h = [int(round(float(v))) for v in (crop if isinstance(crop, (list, tuple)) else str(crop).split(','))]
    except (ValueError, TypeError):
        raise Refused("crop is 'x,y,w,h' in pixels from the top left corner, for example --crop 800,400,320,180")
    if w < 1 or h < 1:
        raise Refused('crop needs a width and a height of at least 1')
    out = numpy.zeros((h, w) + a.shape[2:], dtype=a.dtype)
    x0, y0, x1, y1 = _max(x, 0), _max(y, 0), min(x + w, a.shape[1]), min(y + h, a.shape[0])
    if x1 > x0 and y1 > y0:
        out[y0 - y:y1 - y, x0 - x:x1 - x] = a[y0:y1, x0:x1]
    return out


def _shrink(a, long_side):
    """Shrink an image array so that its long side is at most long_side, by averaging whole blocks of pixels.
    The factor is a whole number: with a fractional one the number of pixels averaged varies from place to
    place, which can leave patterns a pixel or two wide uneven. Returns the array and the factor."""
    k = 1 if not long_side or long_side < 1 else -(-_max(a.shape[0], a.shape[1]) // int(long_side))
    if k <= 1:
        return a, 1
    h, w = a.shape[0] // k * k, a.shape[1] // k * k
    if not h or not w:
        return a, 1
    try:
        # With a whole factor, cv2's area averaging is the same block mean, and several times faster.
        import cv2
        import numpy
        return cv2.resize(numpy.ascontiguousarray(a[:h, :w]), (w // k, h // k), interpolation=cv2.INTER_AREA), k
    except Exception:
        return a[:h, :w].reshape(h // k, k, w // k, k, -1).mean(axis=(1, 3)), k


def _save_png(a, file):
    """Write a float RGB(A) array, top row first, as an 8-bit PNG over black. False without cv2."""
    try:
        import cv2
        import numpy
    except Exception:
        return False
    # Drop alpha. TD colors are premultiplied, so RGB alone is the image over black.
    a = numpy.clip(numpy.nan_to_num(a[:, :, :3]), 0.0, 1.0)
    return bool(cv2.imwrite(file, (a[:, :, [2, 1, 0]] * 255.0 + 0.5).astype(numpy.uint8)))


def _picture_warning(a):
    """A line to add to a reply when the picture is not worth opening as it is: nothing in it, all of it
    clipped, or invalid values in it."""
    try:
        import numpy
        rgb = a[:, :, :3]
        bad = int((~numpy.isfinite(rgb)).sum())
        if bad:
            return ('\nnote  %d values are not numbers (NaN or infinite). A blur or bloom after this spreads them over '
                    'the frame: find the first stage that has them and replace them there' % bad)
        hi = float(rgb.max())
        if hi <= 0.002:
            return '\nnote  the picture is black. If nothing errors, check that something asks this TOP to cook, and what feeds it'
        if float((rgb.min(axis=2) >= 1.0).mean()) > 0.98:
            return '\nnote  the picture is white all over. Look at the stage before the post-processing'
    except Exception:
        pass
    return ''


def c_top(path, file=None, max=768, crop=None):
    """Save a TOP as an image and return the path. The long side is shrunk to at most max by a whole factor;
    max=0 keeps every pixel. crop='x,y,w,h' (pixels from the top left) saves only that region."""
    o = _need(_o(path), 'TOP')
    if isinstance(max, bool) or not isinstance(max, (int, float)) or max < 0:
        raise Refused('max is the longest side in pixels, for example --max 768. 0 keeps every pixel')
    if crop is True:
        raise Refused("crop is 'x,y,w,h' in pixels from the top left corner, for example --crop 800,400,320,180")
    file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + '.png')
    w, h = o.width, o.height
    if crop or (max and _max(w, h) > max):
        # Work on the array read back, so no TOP has to be created. Without cv2 or numpy, save at full size.
        try:
            a = o.numpyArray()[::-1]
            if crop:
                a = _region(a, crop)
            warn = _picture_warning(a)
            a, k = _shrink(a, max)
            if _save_png(a, file):
                return '%dx%d%s saved at %dx%d%s: %s%s' % (
                    w, h, ' crop %s' % crop if crop else '', a.shape[1], a.shape[0],
                    ' (1 pixel = %dx%d of the TOP)' % (k, k) if k > 1 else ' (every pixel)', file, warn)
        except Refused:
            raise
        except Exception:
            pass
        if crop:
            raise Refused('crop needs numpy and cv2 in this TouchDesigner')
    try:
        o.save(file)
    except Exception as e:
        raise Refused('cannot save %s: %s' % (file, e))
    try:
        warn = _picture_warning(o.numpyArray())
    except Exception:
        warn = ''
    return '%dx%d saved: %s%s' % (w, h, file, warn)


_HUES = ('red', 'orange', 'yellow', 'lime', 'green', 'mint', 'cyan', 'azure', 'blue', 'violet', 'magenta', 'rose')


def _small(o, long_side=256):
    """The TOP as a float array, top row first, thinned to about long_side pixels on the long side."""
    a = o.numpyArray()[::-1]
    k = _max(1, int(_max(a.shape[0], a.shape[1]) // long_side))
    return a[::k, ::k, :3].astype('float32')


def c_look(path):
    """Numbers that describe a TOP as a picture: tonal spread, black and clipped area, colour, where the light sits."""
    import numpy as np
    o = _need(_o(path), 'TOP')
    full = o.numpyArray()
    bad = int(np.isnan(full).sum() + np.isinf(full).sum())
    a = np.nan_to_num(_small(o))
    peak = float(a.max()) if a.size else 0.0
    a = np.clip(a, 0.0, 1.0)
    luma = a[:, :, 0] * .2126 + a[:, :, 1] * .7152 + a[:, :, 2] * .0722
    top = a.max(axis=2)
    low = a.min(axis=2)
    pct = [float(np.percentile(top, p)) for p in (1, 10, 50, 90, 99)]
    sat = np.where(top > 1e-4, (top - low) / np.maximum(top, 1e-4), 0.0)
    coloured = (sat > .25) & (top > .08)
    out = ['%s %dx%d' % (o.path, o.width, o.height) + ('  INVALID VALUES: %d (nan or inf)' % bad if bad else ''),
           'tone   p1 %s  p10 %s  p50 %s  p90 %s  p99 %s   peak %s' % tuple(_num(round(v, 3)) for v in pct + [peak]),
           'area   black(<0.02) %d%%  dark(<0.1) %d%%  mid(0.1-0.6) %d%%  bright(>0.6) %d%%  clipped white(>0.98) %s%%  one channel at full %s%%' % (
               round(float((top < .02).mean()) * 100), round(float((top < .1).mean()) * 100),
               round(float(((top >= .1) & (top <= .6)).mean()) * 100), round(float((top > .6).mean()) * 100),
               _num(round(float((low > .98).mean()) * 100, 1)),
               _num(round(float(((top > .98) & (low <= .98)).mean()) * 100, 1)))]
    if coloured.any():
        r, g, b = a[:, :, 0][coloured], a[:, :, 1][coloured], a[:, :, 2][coloured]
        hue = (np.degrees(np.arctan2(np.sqrt(3.0) * (g - b), 2 * r - g - b)) + 360.0) % 360.0
        weight = sat[coloured] * top[coloured]
        bins = np.bincount(((hue + 15.0) // 30).astype(int) % 12, weights=weight, minlength=12)
        share = bins / _max(float(bins.sum()), 1e-9)
        named = sorted(((s, n) for s, n in zip(share, _HUES) if s >= .03), reverse=True)
        out.append('colour %d%% of the frame is coloured, mean saturation %s:  %s' % (
            round(float(coloured.mean()) * 100), _num(round(float(sat[coloured].mean()), 2)),
            '  '.join('%s %d%%' % (n, round(s * 100)) for s, n in named)))
    else:
        out.append('colour none (grey or black)')
    h, w = luma.shape
    rows = []
    for j in range(3):
        rows.append(' '.join('%4s' % _num(round(float(luma[j * h // 3:(j + 1) * h // 3, i * w // 3:(i + 1) * w // 3].mean()), 2))
                             for i in range(3)))
    gx = np.abs(np.diff(luma, axis=1)).mean()
    gy = np.abs(np.diff(luma, axis=0)).mean()
    out.append('detail %s (mean brightness step between neighbouring pixels at this size)' % _num(round(float(gx + gy), 3)))
    out.append('light by thirds, top row first:\n  ' + '\n  '.join(rows))
    return '\n'.join(out)


def c_motion(path, frames=8, every=2, file=None, crop=None, follow=None, size=240):
    """How a TOP moves. Takes frames images, every frames apart, and reports how much changes per step, how
    fast and which way the picture flows, and how even the motion is. Saves the images side by side.
    crop='x,y,w,h' looks at one region at full detail instead of the whole picture thinned out.
    follow='EXPR' keeps a moving thing in view: the expression is worked out at every shot and gives the
    pixel (x, y from the top left) to centre a square of size pixels on. A region longer than 480 pixels
    is shrunk by a whole factor."""
    import numpy as np
    o = _need(_o(path), 'TOP')
    frames, every = _max(2, int(frames)), _max(1, int(every))
    if crop is True or follow is True:
        raise Refused("crop is 'x,y,w,h' in pixels from the top left; follow is a Python expression giving the pixel (x, y)")
    if follow:
        try:
            size = int(size)
        except (TypeError, ValueError):
            size = 0
        if size < 8:
            raise Refused('size is the side of the followed square in pixels, at least 8')
    shots, centres = [], []
    t0 = time.perf_counter()

    def shot():
        a = o.numpyArray()[::-1]
        if not crop and not follow:
            # Averaged, not thinned: thinning drops points and thin lines, and they flicker from shot to shot.
            return _shrink(a[:, :, :3], 320)[0].astype('float32')
        if follow:
            try:
                x, y = eval(str(follow), dict(_base))
                where = [float(x) - size / 2.0, float(y) - size / 2.0, size, size]
                centres.append((float(x), float(y)))
            except Exception as e:
                raise Refused('follow: %s: %s. It is a Python expression giving the pixel (x, y) to centre on, '
                              'from the top left' % (e.__class__.__name__, e))
        else:
            where = crop
        return _shrink(_region(a, where)[:, :, :3].astype('float32'), 480)[0]

    for i in range(frames):
        shots.append(np.clip(np.nan_to_num(shot()), 0.0, 1.0))
        if i < frames - 1:
            for _ in range(every):
                yield
    span = time.perf_counter() - t0
    grey = [s[:, :, 0] * .2126 + s[:, :, 1] * .7152 + s[:, :, 2] * .0722 for s in shots]
    change = [float(np.abs(b - a).mean()) for a, b in zip(grey, grey[1:])]
    out = ['%s %d frames, %d apart, %s s%s' % (o.path, frames, every, _num(round(span, 2)),
                                         '  (following %s: flow is measured relative to it)' % follow if follow else '  (crop %s)' % crop if crop else ''),
           'change per step  mean %s  min %s  max %s  (0 = still, about 0.1 = most of the picture replaced)' % (
               _num(round(sum(change) / len(change), 3)), _num(round(min(change), 3)), _num(round(_max(change), 3)))]
    if centres:
        # Where the followed point went. Outside the picture the shots are black, which reads as "still".
        lost = sum(1 for x, y in centres if not (0 <= x < o.width and 0 <= y < o.height))
        out.append('centre %d,%d -> %d,%d of %dx%d%s' % (
            round(centres[0][0]), round(centres[0][1]), round(centres[-1][0]), round(centres[-1][1]), o.width, o.height,
            '  OUTSIDE THE PICTURE in %d of %d shots' % (lost, len(centres)) if lost else ''))
    try:
        import cv2
    except Exception:
        cv2 = None
    if cv2 is not None:
        h, w = grey[0].shape
        ys, xs = np.mgrid[0:h, 0:w].astype('float32')
        rx, ry = (xs - w / 2.0) / w, (ys - h / 2.0) / w
        rad = np.sqrt(rx * rx + ry * ry) + 1e-6
        speed, rush, pan, roll = [], [], [], []
        for a, b in zip(grey, grey[1:]):
            f = cv2.calcOpticalFlowFarneback((a * 255).astype('uint8'), (b * 255).astype('uint8'), None, .5, 3, 21, 3, 5, 1.1, 0)
            fx, fy = f[:, :, 0] / w / every, f[:, :, 1] / w / every        # fraction of the width, per frame
            textured = (np.abs(cv2.Laplacian(a, cv2.CV_32F)) > .01)
            if textured.sum() < 50:
                textured = np.ones_like(a, dtype=bool)
            speed.append(float(np.sqrt(fx * fx + fy * fy)[textured].mean()))
            rush.append(float(((fx * rx + fy * ry) / rad)[textured].mean()))    # outward = moving forward
            roll.append(float(((fy * rx - fx * ry) / rad)[textured].mean()))
            pan.append((float(fx[textured].mean()), float(-fy[textured].mean())))
        mean = sum(speed) / len(speed)
        even = 0.0 if mean < 1e-6 else (sum((s - mean) ** 2 for s in speed) / len(speed)) ** .5 / mean
        p = lambda v: _num(round(v * 100, 2))
        out.append('flow   speed %s%% of the width per frame  (%s%% per second)' % (p(mean), _num(round(mean * 100 * project.cookRate, 0))))
        out.append('       outward %s%%  (positive = rushing forward, negative = pulling back)' % p(sum(rush) / len(rush)))
        out.append('       pan x %s%% y %s%%   roll %s%%' % (p(sum(v[0] for v in pan) / len(pan)), p(sum(v[1] for v in pan) / len(pan)), p(sum(roll) / len(roll))))
        out.append('       unevenness %s  (0 = constant speed; above about 0.5 the motion stutters or lurches)' % _num(round(even, 2)))
        file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + '_motion.png')
        cols = min(4, frames)
        blank = np.zeros_like(shots[0])
        tiles = shots + [blank] * (-len(shots) % cols)
        sheet = np.concatenate([np.concatenate(tiles[i:i + cols], axis=1) for i in range(0, len(tiles), cols)], axis=0)
        if cv2.imwrite(file, (sheet[:, :, [2, 1, 0]] * 255.0 + .5).astype('uint8')):
            out.append('sheet  %s  (in time order, left to right, top to bottom)' % file)
        else:
            out.append('sheet  NOT SAVED: cannot write %s' % file)
    else:
        out.append('flow   not measured: cv2 is not available in this TouchDesigner')
    return '\n'.join(out)


def c_compare(path, target, file=None, max=768, **change):
    """The same frame of a TOP with and without a change: compare /project1/out /project1/lv1 opacity=0.5, or
    for the text of a DAT, compare /project1/out /project1/shader swap='OLD' with='NEW'. The change is made,
    the picture is read again in the same frame, and the change is put back. Reports both pictures as
    numbers, how much differs and where, and saves them side by side with the difference.

    Before each reading every TOP the picture is made from is cooked, sources first: a change to a material,
    a geometry or a render flag does not mark the Render TOP as changed within the frame, and reading the last
    TOP alone gives the old picture. When the two still match, the change is held for a few frames and the
    picture read again, which tells a change that arrives a frame later from one that never arrives."""
    import numpy as np
    o = _need(_o(path), 'TOP')
    t = _o(target)
    swap, new = change.pop('swap', None), change.pop('with', '')
    flags = dict((n, bool(change.pop(n))) for n in list(change) if n in _FLAGS)
    if swap is None and not change and not flags:
        raise Refused("name the change: par=value ..., a flag (bypass=1), or swap='OLD' with='NEW' for the text of a DAT")
    if swap is not None:
        _need(t, 'DAT')
        if isinstance(swap, bool) or isinstance(new, bool):
            raise Refused("swap and with take text: --swap 'OLD' --with 'NEW'")
        swap, new = str(swap), str(new)
        if swap not in t.text:
            raise Refused('%s does not contain %r' % (t.path, swap))
    pars = [_par(t, n) for n in change]
    kept = [(q, q.mode, q.val, q.expr) for q in pars]
    kept_flags = [(n, getattr(t, n)) for n in flags]
    text = t.text if swap is not None else None

    chain = _upstream(o)
    # A TOP that keeps state from cook to cook would take an extra step each time it is cooked by force, and
    # that step alone would show as a difference. It is left to cook as it does.
    held = [c for c in chain if getattr(c, 'OPType', '') in _STATEFUL]
    chain = [c for c in chain if c not in held]

    def grab():
        for c in chain:
            try:
                c.cook(force=True)
            except Exception:
                pass
        return np.clip(np.nan_to_num(o.numpyArray()[::-1][:, :, :3].astype('float32')), 0.0, 1.0)

    def apply():
        if change:
            _set_pars(t, change)
        for n, v in flags.items():
            setattr(t, n, v)
        if swap is not None:
            t.text = text.replace(swap, new)

    def restore():
        if text is not None:
            t.text = text
        for n, v in kept_flags:
            setattr(t, n, v)
        for q, mode, val, expr in kept:
            if mode == ParMode.EXPRESSION:
                q.expr = expr
            else:
                q.val = val
            q.mode = mode

    def same(x, y):
        return x.shape == y.shape and not (np.abs(y - x) > 1.0 / 255.0).any()

    a = grab()
    late, moving = 0, False
    try:
        apply()
        b = grab()
        if same(a, b):
            # Nothing in this frame. Whether it shows later can be told only on a picture that stands still, so
            # first, with the change taken back, see whether the picture moves on its own over one frame.
            restore()
            yield
            a2 = grab()
            moving = not same(a, a2)
            if not moving:
                apply()
                while late < _COMPARE_HOLD and same(a, b):
                    yield
                    late += 1
                    b = grab()
    finally:
        restore()
    if a.shape != b.shape:
        raise Refused('the change alters the size of %s (%dx%d to %dx%d), so the two cannot be compared' % (
            o.path, a.shape[1], a.shape[0], b.shape[1], b.shape[0]))

    def line(tag, x):
        m = x.max(axis=2)
        q = np.percentile(m, (50, 90, 99))
        return '%s  mean %s  median %s  90%% %s  99%% %s' % (tag, _num(round(float(x.mean()), 4)), _num(round(float(q[0]), 4)),
                                                         _num(round(float(q[1]), 4)), _num(round(float(q[2]), 4)))
    d = np.abs(b - a).max(axis=2)
    moved = d > 1.0 / 255.0
    out = ['%s %dx%d  A = as it is, B = with %s' % (
        o.path, a.shape[1], a.shape[0],
        ' '.join(['%s=%s' % kv for kv in change.items()] + ['%s=%d' % kv for kv in flags.items()] + (['%r -> %r in %s' % (swap, new, t.path)] if swap is not None else []))),
        line('A', a), line('B', b)]
    if held:
        out.append('note  %s keep%s state from frame to frame and %s not cooked again for the readings' % (
            ' '.join(c.name for c in held[:4]), 's' if len(held) == 1 else '', 'was' if len(held) == 1 else 'were'))
    if not moved.any() and moving:
        out.append('NO VISIBLE DIFFERENCE in the same frame (largest change %s), with the %d TOPs it is made from cooked '
                   'again. The picture changes from frame to frame by itself, so a change that would arrive a frame or '
                   'more later cannot be told from that motion and was not looked for. To look for one, stop what '
                   'moves (pause the timeline) and compare again' % (_num(round(float(d.max()), 5)), len(chain)))
    elif not moved.any():
        out.append('NO VISIBLE DIFFERENCE: no pixel changes by a step of 8 bits (largest change %s), with the %d TOPs '
                   'it is made from cooked again and the change held for %d frames. Either the change does nothing to '
                   'this picture, or %s is not part of what it shows' % (
                       _num(round(float(d.max()), 5)), len(chain), late, t.path))
    else:
        if late:
            out.append('note  the difference showed only %d frame%s after the change: something between them '
                       'passes it on a frame late (a feedback loop, a cache, a CHOP that is sampled)' % (late, '' if late == 1 else 's'))
        ys, xs = np.nonzero(moved)
        out.append('differs in %s%% of the picture, by %s on average there and %s at most; B - A mean %s' % (
            _num(round(float(moved.mean()) * 100, 2)), _num(round(float(d[moved].mean()), 4)), _num(round(float(d.max()), 4)),
            _num(round(float((b - a).mean()), 4))))
        out.append('where: x %d..%d  y %d..%d from the top left' % (xs.min(), xs.max(), ys.min(), ys.max()))
    file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + '_compare.png')
    gain = 1.0 / _max(float(d.max()), 1e-6)
    sheet = np.concatenate([a, b, np.repeat(d[:, :, None], 3, axis=2) * gain], axis=1)
    sheet, k = _shrink(sheet, 3 * max if max else 0)
    if _save_png(sheet, file):
        out.append('sheet  %s  (A, B, and the difference scaled so its largest value is white)' % file)
    return '\n'.join(out)


_COMPARE_HOLD = 3     # frames compare holds a change that has not shown yet
# TOPs that carry state from one cook to the next: cooking them by force moves that state on.
_STATEFUL = ('feedbackTOP', 'cacheTOP', 'timemachineTOP', 'moviefileinTOP', 'videodeviceinTOP')


def _sources(x):
    """What an OP is made from: its wired inputs, the OPs of its own kind it names in a parameter (a Select TOP),
    and for an In operator the inputs of the COMP around it."""
    found = [i for i in (getattr(x, 'inputs', []) or []) if i is not None]
    try:
        for p in x.pars():
            if getattr(p, 'style', '') in ('TOP', 'CHOP', 'SOP', 'POP'):
                v = p.eval()
                if v is not None and hasattr(v, 'path'):
                    found.append(v)
    except Exception:
        pass
    if getattr(x, 'OPType', '') in ('inTOP', 'inCHOP', 'inSOP', 'inPOP'):
        up = _up(x)
        found.extend(i for i in (getattr(up, 'inputs', []) or []) if i is not None)
    return found


def _upstream(o, limit=400):
    """The TOP and every TOP it is made from, sources first, so that cooking them in this order passes a change
    all the way down. Followed are the wired inputs, a COMP wired in (through the Out TOPs inside it), a TOP
    named in a parameter (a Select TOP), and for an In TOP the inputs of the COMP around it."""
    out, seen = [], set()

    def walk(x):
        if x is None or x.path in seen or len(seen) >= limit:
            return
        seen.add(x.path)
        for i in _sources(x):
            fam = getattr(i, 'family', '')
            if fam == 'TOP':
                walk(i)
            elif fam == 'COMP':
                try:
                    for k in i.findChildren(type=outTOP, maxDepth=1):
                        walk(k)
                except Exception:
                    pass
        if getattr(x, 'family', '') == 'TOP':
            out.append(x)
    walk(o)
    return out


def c_measure(path, above=0.5, crop=None):
    """A TOP measured as numbers, at full resolution, after every TOP it is made from has cooked: per channel the
    mean, the smallest and the largest value, and how many pixels go over each level in above (their brightest
    channel). above takes one level or several, 0.5 or '0.5,0.9,1'. crop='x,y,w,h' measures one region."""
    import numpy as np
    o = _need(_o(path), 'TOP')
    try:
        levels = [float(x) for x in (above if isinstance(above, (list, tuple)) else str(above).split(','))]
    except (TypeError, ValueError):
        raise Refused("above takes one level or several: --above 0.5 or --above '0.5,0.9,1'")
    if crop is True:
        raise Refused("crop is 'x,y,w,h' in pixels from the top left corner, for example --crop 800,400,320,180")
    for c in _upstream(o):
        if getattr(c, 'OPType', '') in _STATEFUL:
            continue        # an extra cook would move its state on
        try:
            c.cook(force=True)
        except Exception:
            pass
    a = o.numpyArray()[::-1].astype('float64')
    if crop:
        a = _region(a, crop)
    n = a.shape[0] * a.shape[1]
    if not n:
        raise Refused('%s has no pixels to measure' % o.path)
    bad = int((~np.isfinite(a)).sum())
    # Values that are not numbers count as 0 here; how many there are is said on the first line.
    a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
    out = ['%s %dx%d%s  frame %d  %d pixels%s' % (o.path, o.width, o.height, '  crop %s' % crop if crop else '',
                                                 absTime.frame, n, '  INVALID VALUES: %d (nan or inf)' % bad if bad else '')]
    for k, name in enumerate('rgba'[:a.shape[2]]):
        ch = a[:, :, k]
        out.append('%s  mean %s  min %s  max %s' % (name, _num(round(float(ch.mean()), 5)), _num(round(float(ch.min()), 5)),
                                                   _num(round(float(ch.max()), 5))))
    top = a[:, :, :3].max(axis=2)
    for lv in levels:
        c = int((top > lv).sum())
        out.append('over %s  %d pixels (%s%%)' % (_num(lv), c, _num(round(100.0 * c / _max(n, 1), 3))))
    return '\n'.join(out)


def c_sheet(path, *at, **kw):
    """Several moments of a TOP on one sheet. Each argument is a Python expression, as in --when: the shot is
    taken in the first frame in which it is true, one after another in the order given. every=S count=N takes N
    shots S seconds apart instead. Options: cols (4), max (long side of one shot, 480), crop, file, wait
    (seconds each shot may wait, 60)."""
    import numpy as np
    o = _need(_o(path), 'TOP')
    every, count = kw.pop('every', None), kw.pop('count', None)
    try:
        cols, long_side, wait = int(kw.pop('cols', 4)), int(kw.pop('max', 480)), float(kw.pop('wait', 60))
    except (TypeError, ValueError):
        raise Refused('cols and max are whole numbers and wait a number of seconds')
    crop, file = kw.pop('crop', None), kw.pop('file', None)
    if kw:
        raise Refused('sheet takes cols, max, crop, file, wait, every and count, not: %s' % ' '.join(kw))
    if every is not None:
        if at:
            raise Refused('give either expressions or every and count, not both')
        try:
            every, count = float(every), int(8 if count is None else count)
        except (TypeError, ValueError):
            count = 0
        if count < 1 or not every > 0:
            raise Refused('every is seconds between shots, more than 0, and count the number of shots, at least 1: '
                          '--every 2 --count 8')
        wait = _max(wait, every + 10)       # each shot waits about every seconds for its moment
        at = ['absTime.seconds >= %s' % _num(round(absTime.seconds + every * i, 4)) for i in range(count)]
    if not at:
        raise Refused("name the moments: sheet TOP 'EXPR' 'EXPR' ... (each as in --when), or --every 2 --count 8")
    if cols < 1 or long_side < 16:
        raise Refused('cols is at least 1 and max at least 16')
    ns = dict(_base)
    shots, said = [], []
    for i, expr in enumerate(at):
        t0 = time.perf_counter()
        while True:
            try:
                ok = eval(str(expr), ns)
            except Exception as e:
                raise Refused('shot %d: %s: %s. Each moment is a Python expression, as in --when' % (i + 1, e.__class__.__name__, e))
            if ok:
                break
            if time.perf_counter() - t0 > wait:
                raise Refused('shot %d: %s was still false after %s s. Raise --wait, or check the expression' % (i + 1, expr, _num(wait)))
            yield
        a = o.numpyArray()[::-1][:, :, :3].astype('float32')
        if crop:
            a = _region(a, crop)
        a = np.clip(np.nan_to_num(_shrink(a, long_side)[0]), 0.0, 1.0)
        shots.append(a)
        said.append('%d  frame %d  %s s  %s' % (i + 1, absTime.frame, _num(round(absTime.seconds, 3)), expr))
        yield       # the next moment is looked for from the next frame on
    h = _max(s.shape[0] for s in shots)
    w = _max(s.shape[1] for s in shots)
    tiles = []
    for s in shots:
        t = np.zeros((h, w, 3), dtype='float32')
        t[:s.shape[0], :s.shape[1]] = s
        tiles.append(t)
    try:
        import cv2
        for n, t in enumerate(tiles):
            cv2.putText(t, str(n + 1), (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(t, str(n + 1), (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (1, 1, 1), 1, cv2.LINE_AA)
    except Exception:
        pass
    cols = min(cols, len(tiles))
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % cols)
    sheet = np.concatenate([np.concatenate(tiles[i:i + cols], axis=1) for i in range(0, len(tiles), cols)], axis=0)
    file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + '_sheet.png')
    if not _save_png(sheet, file):
        raise Refused('cannot write %s (it needs cv2 in this TouchDesigner)' % file)
    return '\n'.join(said + ['sheet  %s  (%d shots, numbered, left to right, top to bottom)' % (file, len(shots))])


def c_record(path, seconds=3, file=None, codec=None, audio=None):
    """Record a TOP to a movie file for a number of seconds, for a person to watch. A Movie File Out TOP is
    made next to the TOP for the length of the recording and removed afterwards. The project keeps running
    at its own rate while it records. audio names a CHOP whose sound goes into the movie."""
    o = _need(_o(path), 'TOP')
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        seconds = 0
    if isinstance(seconds, bool) or not 0 < seconds <= 600:
        raise Refused('seconds is how long to record, more than 0 and at most 600')
    return (yield from _record(o, file, codec, audio, lambda t: t >= seconds))


def _record(o, file, codec, audio, finished, prepare=None):
    """Record a TOP until finished(seconds since the start) is true. It is asked once a frame, the first time with 0
    just before the recording starts, so that what it does at 0 is in the first picture. prepare is
    a generator to go through right before that."""
    sound = _need(_o(audio), 'CHOP') if audio else None
    fell, trials = None, []
    m = _up(o).create('moviefileoutTOP', 'bridge_record')
    try:
        try:
            m.viewer = False
            m.nodeX, m.nodeY = o.nodeX, o.nodeY - 200
        except Exception:
            pass
        codecs = list(getattr(m.par.videocodec, 'menuNames', None) or [])
        if codec is None:
            codec = 'h264' if 'h264' in codecs else 'mjpa'
        elif codecs and codec not in codecs:
            raise Refused('no such codec: %s. codecs: %s' % (codec, ' '.join(codecs)))
        ext = '.mp4' if codec in ('h264', 'h265', 'mpeg4', 'av1') else '.gif' if codec == 'gif' else '.webm' if codec in ('vp8', 'vp9') else '.mov'
        file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + ext)
        m.inputConnectors[0].connect(o.outputConnectors[0])

        # A trial of a few frames in a file of its own comes first. It finds a codec that this license or build cannot
        # write, and it has the encoder and the sound running: a movie started without it can miss its first pictures
        # while the encoder loads, or hold the first one for as long as the sound had not cooked.
        def begin(name):
            m.par.videocodec.val = codec
            m.par.file.mode = ParMode.CONSTANT
            m.par.file.val = name
            if sound is not None:
                m.par.audiochop.val = sound.path
                m.par.audiocodec.val = sounds[-1]
            m.par.record.val = True

        sounds = [{'.mov': 'pcm16', '.webm': 'opus'}.get(os.path.splitext(file)[1].lower(), 'aac')]
        while True:
            trial = '%s.trial%s' % os.path.splitext(file)
            while os.path.exists(trial) and trial not in trials:      # somebody's file: it is deleted afterwards
                trial = '%s_%s' % os.path.splitext(trial)
            trials[:] = [trial]
            begin(trial)
            for _ in range(5):
                yield
            problem = m.errors()
            m.par.record.val = False
            yield
            try:
                if os.path.exists(trial):
                    os.remove(trial)
                trials[:] = []              # gone: from here on a file of this name is somebody's
            except OSError:
                pass                        # not closed yet: once more at the end
            if not problem:
                break
            if sound is not None and sounds == ['aac'] and 'AAC' in problem:
                sounds.append('mp3')        # not every build can write AAC, and an .mp4 takes MP3 too
            elif codec == 'h264' and ('mjpa' in codecs or 'mpeg4' in codecs):
                # H.264 goes through the graphics card's encoder, and a Non-Commercial license may not use it.
                # Without it, fall back to Motion JPEG and say why.
                fell = re.sub(r'^(Error|Warning):\s*|\s*\(/[^()]*\)$', '', problem.strip().splitlines()[-1].strip())
                # An .mp4 stays an .mp4 with MPEG-4 Part 2, which needs no license; Motion JPEG goes in a .mov.
                mp4 = os.path.splitext(file)[1].lower() in ('.mp4', '.m4v')
                if 'mpeg4' in codecs and (mp4 or 'mjpa' not in codecs):
                    codec = 'mpeg4'
                else:
                    codec, file = 'mjpa', os.path.splitext(file)[0] + '.mov'
                    sounds = ['pcm16']
            else:
                raise Refused('cannot record %s: %s' % (o.path, problem.strip().splitlines()[-1]))
        if prepare is not None:
            yield from prepare
            sound = _need(_o(audio), 'CHOP') if audio else None     # it may have been made anew
        if os.path.exists(file):
            os.remove(file)             # not sooner: what fails before this leaves the last movie
        if sound is not None:
            sound.cook(force=True)      # up to this frame, so that the movie does not start with what came before
        finished(0.0)
        t0, f0, s0 = time.perf_counter(), absTime.frame, absTime.seconds
        begin(file)
        yield
        problem = m.errors()
        if problem:
            raise Refused('cannot record %s: %s' % (o.path, problem.strip().splitlines()[-1]))
        while not finished(absTime.seconds - s0 + 1e-6):     # a frame that is due may read a hair early
            yield
        span, frames = time.perf_counter() - t0, absTime.frame - f0
        m.par.record.val = False
        yield
        yield
    finally:
        m.destroy()
        for trial in trials:
            try:
                os.remove(trial)
            except OSError:
                pass
    if not os.path.exists(file):
        raise Refused('recorded, but no file was written: %s' % file)
    return '%s %dx%d  %s s, %d frames (%s fps), %s%s, %s MB: %s%s' % (
        o.path, o.width, o.height, _num(round(span, 2)), frames, _num(round(frames / _max(span, 1e-6), 1)), codec,
        ' with the sound of %s (%s)' % (sound.path, sounds[-1]) if sound is not None else '',
        _num(round(os.path.getsize(file) / 1e6, 1)), file,
        '\nnote  recorded as %s, because H.264 failed: %s' % ('MPEG-4' if codec == 'mpeg4' else 'Motion JPEG', fell) if fell else '')


_WHEN_LINE = re.compile(r'^(-?\d+(?:\.\d+)?)(?:-(-?\d+(?:\.\d+)?))?$')
_SCORE_USE = ('a line is "TIME set OP name=value ...", "TIME pulse OP NAME", "T1-T2 ramp OP NAME [FROM] TO", '
              '"TIME call OP FUNCTION [arguments]", "TIME end", "bpm N" or "keep COMP"')


_WORD = re.compile(r'''(?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\])+''')


def _score_words(line):
    """The words of a line of a score, quotes and all, up to a comment ("# ", so a colour such as #FF0000 stays).
    A word that starts as a JSON object, list or string is taken whole, spaces included."""
    line, i, words = line.strip(), 0, []
    if line.startswith('#'):
        return words
    while i < len(line):
        if line[i].isspace():
            i += 1
            continue
        if re.match(r'#(\s|$)', line[i:]):
            break
        stop = 0
        if line[i] in '{["':
            try:
                stop = json.JSONDecoder().raw_decode(line, i)[1]
            except ValueError:
                pass
        if not stop or line[stop:stop + 1].strip():
            m = _WORD.match(line, i)
            stop = m.end() if m else 0
            if not m or line[stop:stop + 1].strip():
                raise Refused('No closing quotation')
        words.append(line[i:stop])
        i = stop
    return words


def _score(text):
    """Read a score. Returns the steps as (seconds, line number, run, until), the length in seconds and the
    parameters to put back. Everything named in it is looked up here, so that a mistake is found before it starts."""
    def value(word):
        try:
            return json.loads(word)
        except ValueError:
            return word

    def argument(raw, word):
        # As it is written first: "true" in quotes is text, and the quotes in {"k": 1} belong to it.
        try:
            return json.loads(raw)
        except ValueError:
            return value(word)

    def par(o, name):
        # Not _par: that one adds missing sequence blocks, and reading a score must not change anything.
        p = getattr(o.par, name, None)
        if p is None:
            raise _no_par(o, name)
        return p

    def number(word):
        try:
            return float(word)
        except ValueError:
            raise Refused('%s is not a number' % word)

    beat, steps, kept, end = 1.0, [], [], None
    for n, line in enumerate(re.split(r'\r\n|\r|\n', str(text)), 1):
        try:
            raw = _score_words(line)
            words = [' '.join(shlex.split(w)) for w in raw]
            if not words:
                continue
            if words[0] == 'bpm' and len(words) == 2:
                if steps:
                    raise Refused('bpm comes before the first timed line')
                if not number(words[1]) > 0:
                    raise Refused('bpm is more than 0')
                beat = 60.0 / number(words[1])
                continue
            if words[0] == 'keep' and len(words) == 2:
                kept += [p for p in _o(words[1]).customPars if getattr(p, 'style', '') not in ('Pulse', 'Momentary') and not p.readOnly]
                continue
            when = _WHEN_LINE.match(words[0])
            if not when or len(words) < 2:
                raise Refused(_SCORE_USE)
            at, until, what, rest = float(when.group(1)) * beat, when.group(2), words[1], words[2:]
            if (until is not None) != (what == 'ramp'):
                raise Refused('ramp takes a span (16-24)' if what == 'ramp' else 'only ramp takes a span')
            if what == 'end' and not rest:
                if not at > 0:
                    raise Refused('the end comes after 0')
                end = at
                continue
            if what == 'set' and len(rest) >= 2 and all('=' in w for w in rest[1:]):
                o = _o(rest[0])
                values = dict((k, value(v)) for k, v in (w.split('=', 1) for w in rest[1:]))
                kept += [par(o, k) for k in values]
                run_it = functools.partial(_set_pars, o, values)
            elif what == 'pulse' and len(rest) == 2:
                run_it = par(_o(rest[0]), rest[1]).pulse
            elif what == 'ramp' and len(rest) in (3, 4):
                p = par(_o(rest[0]), rest[1])
                kept.append(p)
                until = float(until) * beat
                if not until > at:
                    raise Refused('the span ends before it starts')
                run_it = (p, number(rest[2]) if len(rest) == 4 else None, number(rest[-1]))
            elif what == 'call' and len(rest) >= 2:
                o = _o(rest[0])
                fn = getattr(o.module if o.family == 'DAT' else o, rest[1], None)
                if not callable(fn):
                    raise Refused('%s has no function %s' % (o.path, rest[1]))
                # Looked up again when it runs: the DAT may have been edited since.
                run_it = (lambda o=o, name=rest[1], a=[argument(*w) for w in zip(raw[4:], words[4:])]:
                          getattr(o.module if o.family == 'DAT' else o, name)(*a))
            else:
                raise Refused(_SCORE_USE)
            steps.append((at, n, run_it, until))
        except (Refused, ValueError) as e:
            raise Refused('line %d: %s' % (n, e))
    if not steps:
        raise Refused('nothing to perform: ' + _SCORE_USE)
    steps.sort(key=lambda s: s[:2])
    if end is None:
        end = _max(0.0, _max((s[3] or s[0]) for s in steps)) + 1.0
    late = [s for s in steps if s[3] is not None and s[3] > end]
    if late:
        raise Refused('line %d: the ramp goes past the end' % late[0][1])
    return steps, end, kept


def c_perform(path=None, text='', file=None, codec=None, audio=None):
    """Play a score: lines that set, ramp and pulse parameters and call functions, each at its time, and record
    the TOP named while it plays (without one, only play). Lines before 0 run before the recording starts, lines at
    or after "end" once it has stopped, also when the score fails. The parameters it names are put back at the end."""
    o = _need(_o(path), 'TOP') if path else None
    steps, end, kept = _score(text)
    if o is None and (file or codec or audio):
        raise Refused('name the TOP to record')
    if audio:
        _need(_o(audio), 'CHOP')        # before anything of the score runs
    before = {}
    for p in kept:
        before.setdefault((p.owner.path, p.name), (p, p.mode, p.val, p.expr, p.bindExpr))
    todo, after = [s for s in steps if s[0] < end], [s for s in steps if s[0] >= end]
    ramps, done, began = [], [0], []

    def play(now):
        turn_all(now)       # first, so that a line at the moment a ramp ends finds it finished
        while todo and todo[0][0] <= now:
            at, n, run_it, until = todo.pop(0)
            done[0] += 1
            if until is None:
                attempt(n, run_it)
            else:
                p, a, b = run_it
                ramps.append((at, until, n, p, float(p.eval()) if a is None else a, b))
                turn_all(now, ramps[-1:])
        return now >= end

    def turn_all(now, some=None):
        for r in list(ramps if some is None else some):
            at, until, n, p, a, b = r
            x = min((now - at) / (until - at), 1.0)

            def turn():
                p.mode = ParMode.CONSTANT
                p.val = a + (b - a) * x * x * (3 - 2 * x)
            attempt(n, turn)
            if x >= 1:
                ramps.remove(r)

    def attempt(n, run_it):
        try:
            run_it()
        except Refused as e:
            raise Refused('line %d: %s. The score stopped there' % (n, e))
        except Exception as e:
            raise Refused('line %d: %s: %s. The score stopped there' % (n, e.__class__.__name__, e))

    lost = []
    def prepare():
        began.append(True)
        if steps[0][0] < 0:
            s0 = absTime.seconds - steps[0][0]
            while absTime.seconds < s0 - 1e-6:
                play(min(absTime.seconds - s0 + 1e-6, -1e-9))       # the sum may land a hair before the line's time
                yield
            # What was to happen between the last frame and 0.
            if (todo and todo[0][0] < 0) or any(r[1] < 0 for r in ramps):
                play(-1e-9)
                yield

    try:
        if o is not None:
            said = yield from _record(o, file, codec, audio, play, prepare())
        else:
            yield from prepare()
            s0 = absTime.seconds
            while not play(absTime.seconds - s0 + 1e-6):
                yield
            said = 'played, not recorded'
    finally:
        # No yield in here: this also runs when the bridge is reloaded while the score plays.
        for at, n, run_it, until in after if began else []:       # nothing to clean up after a codec it cannot write
            try:
                attempt(n, run_it)
                done[0] += 1
            except Refused as e:
                lost.append(str(e))
        for p, mode, val, expr, bind in before.values():
            try:
                was = (mode, val, expr or '', bind or '')
                if (p.mode, p.val, p.expr or '', p.bindExpr or '') == was:
                    continue
                # Constant first: a value given to a bound parameter goes to the one it is bound to. The value and
                # expression that are not in use now are put back too, and the mode last, because each changes it.
                p.mode = ParMode.CONSTANT
                if p.val != val:
                    p.val = val
                if (p.expr or '') != was[2]:
                    p.expr = was[2]
                if (p.bindExpr or '') != was[3]:
                    p.bindExpr = was[3]
                p.mode = mode
            except Exception as e:
                lost.append('%s.%s was not put back: %s' % (p.owner.path, p.name, e))
        if lost and sys.exc_info()[0] is not None:
            print('\n'.join(lost))      # the reply is the error that stopped the score
    if lost:
        raise Refused('%s\nthe score played, but not everything after it worked:\n%s' % (said, '\n'.join(lost)))
    return '%s\n%d of %d lines over %s s, %d parameters put back' % (said, done[0], len(steps), _num(round(end, 2)), len(before))


_BARS = ' .:-=+*#%@'


def c_trace(path, *names, **kw):
    """Follow parameters over time: trace /project1/cam ty rx rz frames=180.
    For each one: range, fastest change per second, hardest change of that speed (a jolt shows up here),
    how many times a second it reverses direction, and its shape as a strip of characters."""
    o = _o(path)
    frames = _max(8, int(kw.get('frames', 120)))
    pars = [_par(o, n) for n in names]
    if not pars:
        raise Refused('name the parameters to follow')
    rows = [[] for _ in pars]
    t0 = time.perf_counter()
    for _ in range(frames):
        for row, p in zip(rows, pars):
            row.append(float(p.eval()))
        yield
    span = _max(time.perf_counter() - t0, 1e-6)
    dt = span / frames
    out = ['%s %d frames, %s s' % (o.path, frames, _num(round(span, 2)))]
    for p, v in zip(pars, rows):
        d = [(b - a) / dt for a, b in zip(v, v[1:])]
        dd = [(b - a) / dt for a, b in zip(d, d[1:])]
        turns = sum(1 for a, b in zip(d, d[1:]) if a * b < 0)
        lo, hi = min(v), _max(v)
        cols = 60
        strip = ''.join(_BARS[int((v[int(i * (len(v) - 1) / (cols - 1))] - lo) / _max(hi - lo, 1e-9) * (len(_BARS) - 1))]
                        for i in range(cols))
        out.append('%-6s %s .. %s  speed max %s/s  jolt max %s/s2  reverses %s/s\n       [%s]' % (
            p.name, _num(round(lo, 3)), _num(round(hi, 3)), _num(round(_max(abs(x) for x in d), 2)),
            _num(round(_max([abs(x) for x in dd] or [0]), 1)), _num(round(turns / span, 1)), strip))
    return '\n'.join(out)


def _frame_times(frames):
    """Measure the raw frame time. Returns avg, max, median and the number of skipped frames."""
    ts = [time.perf_counter()]
    f0 = absTime.frame
    for _ in range(frames):
        yield
        ts.append(time.perf_counter())
    dts = sorted((b - a) * 1000.0 for a, b in zip(ts, ts[1:]))
    skipped = max(0, int(absTime.frame - f0) - frames)
    return sum(dts) / len(dts), dts[-1], dts[len(dts) // 2], skipped


def _frame_line(avg, mx, med, skipped, frames):
    return 'target %s fps  measured %.1f fps  frame ms avg %.2f med %.2f max %.2f  skipped %d/%d' % (
        _num(project.cookRate), 1000.0 / avg, avg, med, mx, skipped, frames)


def _pane():
    try:
        return ui.panes.current.owner.path
    except Exception:
        return '?'


def _license_line():
    """The license this TD runs under, and what a Non-Commercial one holds back. TD names the limit only in a
    warning on each TOP it shrinks, which is easy to read past."""
    try:
        kind = str(licenses.type)
        nc = bool(getattr(licenses, 'isNonCommercial', 'Non-Commercial' in kind))
    except Exception:
        return 'license unknown (this build has no licenses object)'
    return 'license %s%s' % (kind, ': every TOP is held to 1280x1280 (a larger one is scaled down, and its warning '
                                   'says so), and H.264/H.265 recording needs a Commercial license' if nc else '')


def c_info(frames=30):
    """Build, license, project and measured frame time."""
    t = yield from _frame_times(frames)
    return '\n'.join([
        'build %s  toe %s' % (app.build, project.name),
        _license_line(),
        _frame_line(*t, frames),
        'ops %d  realTime %s  frame %d' % (len(root.findChildren()), project.realTime, absTime.frame),
        'network editor at %s' % _pane(),
    ])


def _cook_times(ops, frames):
    """Add up what each OP cost over some frames: {path: [op, cooks, cpu ms, gpu ms]}. An OP keeps the times of
    its last cook for as long as it does not cook again, so those not cooking now are left out."""
    acc, last = {}, {}
    for _ in range(frames):
        f = absTime.frame
        for k in ops:
            try:
                at = k.cookAbsFrame
                was = last.get(k.id)
                last[k.id] = at
                if at < f - 1 if was is None else at == was:        # one cook is counted once
                    continue
                a = acc.get(k.path)
                if a is None:
                    a = acc[k.path] = [k, 0, 0.0, 0.0]
                a[1] += 1
                a[2] += _attr(k, _CPU)
                a[3] += _attr(k, _GPU)
            except Exception:
                pass
        yield
    return acc


def c_fps(path='/', n=3, frames=30):
    """The frame rate, what all cooking costs together, and the heaviest OPs, in three lines."""
    o = _o(path)
    t = yield from _frame_times(frames)
    acc = yield from _cook_times(o.findChildren(), frames)
    lines = [_frame_line(*t, frames)]
    for label, col in (('gpu', 3), ('cpu', 2)):
        top = [a for a in sorted(acc.values(), key=lambda a: -a[col])[:n] if a[col] > 0]
        lines.append('%s %.2f ms/frame%s' % (label, sum(a[col] for a in acc.values()) / frames,
                                             ': ' + '  '.join('%s %.2f' % (a[0].path, a[col] / frames) for a in top) if top else ''))
    return '\n'.join(lines)


def c_cook(path='/', n=20, frames=60, type=None, sort='cpu'):
    """Heaviest cook times first. Measures the raw frame time, then totals over frames frames."""
    o = _o(path)
    t = yield from _frame_times(20)
    ops = [k for k in o.findChildren() if _match(k.OPType, type)]
    acc = yield from _cook_times(ops, frames)
    fam = {}
    tree = {}
    base = o.path.rstrip('/')
    for k, cooks, cpu, gpu in acc.values():
        fam[k.family] = fam.get(k.family, 0.0) + cpu / frames
        # Add up the per-COMP totals here. childrenCPUCookTime goes stale at whatever it was when last read.
        parts = k.path[len(base) + 1:].split('/')[:-1]
        for i in range(1, len(parts) + 1):
            key = base + '/' + '/'.join(parts[:i])
            node = tree.setdefault(key, [0.0, 0.0, 0])
            node[0] += cpu / frames
            node[1] += gpu / frames
            node[2] += 1
    total = sum(fam.values())
    lines = [
        _frame_line(*t, 20),
        'cooking %d of %d ops under %s, gpu %.2f ms/frame, cpu %.2f ms/frame: %s' % (
            len(acc), len(ops), o.path, sum(a[3] for a in acc.values()) / frames, total,
            ' '.join('%s %.2f' % kv for kv in sorted(fam.items(), key=lambda kv: -kv[1]))),
        'cpu ms/frame | gpu ms/frame | cooks/%d | path type' % frames,
    ]
    col = 3 if sort == 'gpu' else 2
    rows = sorted(acc.values(), key=lambda a: -a[col])[:n]
    if not rows:
        lines[-1] = 'nothing is cooking. an OP cooks only when something asks for its output (a viewer, a window, an output OP)'
    for k, cooks, cpu, gpu in rows:
        lines.append('%.3f %.3f %d %s %s' % (cpu / frames, gpu / frames, cooks, k.path, k.OPType))
    comps = sorted(tree.items(), key=lambda kv: -kv[1][col - 2])[:_max(5, n // 2)]
    if comps:
        lines.append('by COMP, everything inside: cpu ms/frame | gpu ms/frame | cooking ops | path')
        for key, (cpu, gpu, count) in comps:
            lines.append('%.3f %.3f %d %s' % (cpu, gpu, count, key))
    return '\n'.join(lines)


def c_mem(path='/', n=20, sort='gpu'):
    """Largest memory use first, in MB: the OP itself and everything inside it."""
    o = _o(path)
    key = 'cpuMemory' if sort == 'cpu' else 'gpuMemory'
    rows = []
    for k in [o] + (list(o.findChildren()) if o.isCOMP else []):
        g, c = _attr(k, ('gpuMemory',), 0), _attr(k, ('cpuMemory',), 0)
        if g or c:
            rows.append((g, c, k))
    rows.sort(key=lambda r: -(r[1] if key == 'cpuMemory' else r[0]))
    lines = ['total gpu %.0f MB cpu %.0f MB in %d ops' % (
        sum(r[0] for r in rows) / 1e6, sum(r[1] for r in rows) / 1e6, len(rows)), 'gpu MB | cpu MB | path type']
    for g, c, k in rows[:n]:
        lines.append('%.1f %.1f %s %s' % (g / 1e6, c / 1e6, k.path, k.OPType))
    return '\n'.join(lines)


def c_parinfo(path, pattern='*', limit=60):
    """Parameter definitions. name "label" type @page, menu values, range, default."""
    o = _o(path)
    lines = []
    for p in o.pars(pattern):
        s = '%s "%s" %s' % (p.name, p.label, p.style)
        page = getattr(getattr(p, 'page', None), 'name', None)
        if page:
            s += ' @%s' % page
        names = getattr(p, 'menuNames', None)
        if names:
            s += ' menu: %s' % '|'.join(str(m) for m in names[:40])
        elif getattr(p, 'isNumber', False):
            s += ' %s..%s' % (_num(p.normMin), _num(p.normMax))
        s += ' default=%s' % _num(p.default)
        if getattr(p, 'readOnly', False):
            s += ' readonly'
        lines.append(s)
    return '\n'.join(_clip(lines, limit)) or '(none)'


def c_types(pattern='*', limit=80):
    """OP types that can be created. A plain word matches anywhere in the name, in any case (`types pop`)."""
    names = []
    plain = not any(ch in pattern for ch in '*?[')
    for fam in sorted(families):
        for t in families[fam]:
            n = getattr(t, '__name__', None) or str(t)
            if _match(n, pattern) or (plain and pattern.lower() in n.lower()):
                names.append(n)
    return ' '.join(_clip(sorted(names), limit)) or '(none)'


_doc_index = {}


def _doc_file(name):
    folder = os.path.join(app.samplesFolder, 'Learn', 'OfflineHelp', 'https.docs.derivative.ca')
    if not _doc_index:
        for f in os.listdir(folder):
            if f.endswith('.htm'):
                _doc_index[re.sub(r'[\W_]+', '', f[:-4]).lower()] = os.path.join(folder, f)
    key = re.sub(r'[\W_]+', '', str(name)).lower()
    if key in _doc_index:
        return _doc_index[key], []
    near = sorted(os.path.basename(v)[:-4] for k, v in _doc_index.items() if key in k)
    return None, near


def c_doc(name, grep=None, start=1, limit=40):
    """Read the bundled offline help. The name can be noiseTOP, Noise_TOP or noiseTOP_Class."""
    path, near = _doc_file(name)
    if path is None:
        return 'no page "%s". near: %s' % (name, ' '.join(near[:30]) or '-')
    with open(path, 'r', encoding='utf-8', errors='replace') as fp:
        s = fp.read()
    i = s.find('id="mw-content-text"')
    s = s[s.find('>', i) + 1:] if i >= 0 else s
    j = s.find('class="printfooter"')
    s = s[:j] if j >= 0 else s
    s = re.sub(r'(?is)<(script|style).*?</\1>', '', s)
    s = re.sub(r'(?i)<(br|/p|/li|/h\d|/tr|/pre|/div|/dd|/dt)[^>]*>', '\n', s)
    s = html.unescape(re.sub(r'<[^>]+>', '', s))
    out = []

    def found(ln):
        # A regular expression, case ignored ('hue|saturation'); text that is not one is looked for as it is.
        try:
            return re.search(str(grep), ln, re.I) is not None
        except re.error:
            return str(grep).lower() in ln.lower()
    for n, ln in enumerate((x.strip() for x in s.splitlines() if x.strip()), 1):
        if n < start or (grep is not None and not found(ln)):
            continue
        out.append('%d: %s' % (n, ln[:400]))
    return '\n'.join(_clip(out, limit)) or '(no match)'


def c_geo(path, n=5, attr=None):
    """Point and primitive counts, bounds and first points of a SOP or POP.
    attr='Height Rot' also prints the range and first values of those POP point attributes."""
    o = _need(_o(path), 'SOP', 'POP')

    def val(name):
        v = getattr(o, name, None)
        return v() if callable(v) else v

    lines = ['%s %s points %s prims %s' % (o.path, o.OPType, val('numPoints'), val('numPrims'))]
    try:
        # computeBounds returned 0 in real TD, so it is not used. Builds without bounds() read min and max.
        b = o.bounds() if callable(getattr(o, 'bounds', None)) else o
        lines.append('min %s max %s' % (
            ' '.join(_num(float(x)) for x in b.min), ' '.join(_num(float(x)) for x in b.max)))
    except Exception as e:
        lines.append('bounds: <%s>' % e.__class__.__name__)
    try:
        # POPs carry named attributes. Their names are what instancing and GLSL refer to.
        attrs = ['%s[%s]' % (a.name, a.size) for a in o.pointAttributes]
        if attrs:
            lines.append('point attributes: ' + ' '.join(attrs))
    except Exception:
        pass
    if getattr(o, 'isSOP', False):
        for i, pt in enumerate(o.points):
            if i >= n:
                break
            lines.append('%d: %s %s %s' % (i, _num(pt.x), _num(pt.y), _num(pt.z)))
    for name in (attr or '').split():
        try:
            import numpy
            vals = o.points(name)
            a = numpy.array([[float(x) for x in v] if hasattr(v, '__len__') else [float(v)]
                             for v in (vals[i] for i in range(min(len(vals), int(val('numPoints')))))], dtype='float64')
            lines.append('%s  min %s  max %s  first: %s' % (
                name, ' '.join(_num(round(float(x), 3)) for x in a.min(axis=0)),
                ' '.join(_num(round(float(x), 3)) for x in a.max(axis=0)),
                ' | '.join(' '.join(_num(round(float(x), 3)) for x in row) for row in a[:int(n)])))
        except Exception as e:
            lines.append('%s: <%s>' % (name, e.__class__.__name__))
    return '\n'.join(lines)


def c_wait():
    """Returns the frame and the time. With --when EXPR it returns once the expression is true: a way to
    hold a shell script until the project reaches a moment."""
    return 'frame %d  absTime %.3f s' % (absTime.frame, absTime.seconds)


def _when(expr, wait, fn, args, kw):
    """Hold a command until a Python expression is true, looking once a frame, then run it in that frame.
    What a still shows depends on the moment it is taken; waiting on the client side misses it by the length
    of a round trip, and a sleep in a shell script by more."""
    ns = dict(_base)
    t0 = time.perf_counter()
    last = None
    while True:
        try:
            last = eval(expr, ns)
        except Exception as e:
            raise Refused('when: %s: %s. It is a Python expression, for example --when "absTime.seconds %% 38 > 9"' % (e.__class__.__name__, e))
        if last:
            break
        if time.perf_counter() - t0 > wait:
            raise Refused('when: still false after %s s (last value %r). Raise --wait, or check the expression' % (_num(wait), last))
        yield
    result = fn(*args, **kw)
    if inspect.isgenerator(result):
        result = yield from result
    return result


def c_pix(path, u=0.5, v=0.5):
    """Color of one point of a TOP. Slow, because it reads back the whole texture."""
    o = _need(_o(path), 'TOP')
    return '%dx%d uv %s %s rgba %s' % (o.width, o.height, _num(u), _num(v),
                                       ' '.join(_num(float(c)) for c in o.sample(u=u, v=v)))


# ---- Commands that change the patch. Each change is grouped into one undo step. ----

def _undoable(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kw):
        try:
            undo = ui.undo
        except (NameError, AttributeError):
            undo = None
        if undo is not None:
            undo.startBlock('touchdesigner-bridge %s' % fn.__name__[2:])
        try:
            return fn(*args, **kw)
        finally:
            if undo is not None:
                try:
                    undo.endBlock()
                except Exception:
                    # Some operations (creating an Annotate COMP) close the undo block themselves.
                    pass
    return wrapped


def _why(o, e):
    """The reason TD gives for a failure, as one line: the script error it kept for the OP when there is one."""
    try:
        kept = [ln.strip() for ln in (o.scriptErrors() or '').splitlines() if ln.strip()]
    except Exception:
        kept = []
    said = kept[-1] if kept else (str(e).strip().splitlines() or [e.__class__.__name__])[-1]
    return re.sub(r'\s*\(/[^()]*\)$', '', said)


def _set_pars(o, values, check=True):
    """Set parameters of one OP. With check, each is evaluated at once and a failure puts it back; build
    turns that off and tries the expressions with _check_pars once everything it makes is there and wired."""
    out = []
    for name, v in values.items():
        p = _par(o, name)
        was = (p.mode, p.val, p.expr)
        try:
            if isinstance(v, str) and v.startswith('='):
                p.expr = v[1:]
                p.mode = ParMode.EXPRESSION
                out.append('%s=%s  expr: %s' % (name, _num(p.eval()), v[1:]) if check else '%s%s' % (name, v))
            else:
                p.mode = ParMode.CONSTANT
                p.val = v
                out.append('%s=%s' % (name, _num(p.eval()) if check else v))
        except Refused:
            raise
        except Exception as e:
            # A value TD will not take, or an expression that fails: put the parameter back and say so,
            # so that the answer is never a half-made change.
            why = _why(o, e)
            try:
                if was[0] == ParMode.EXPRESSION:
                    p.expr = was[2]
                else:
                    p.val = was[1]
                p.mode = was[0]
            except Exception:
                pass
            raise Refused('%s.%s was not set to %s: %s. It is as it was' % (o.name, name, v, why))
    return ' '.join(out)


def _check_pars(o, values):
    for name, v in values.items():
        if isinstance(v, str) and v.startswith('='):
            try:
                _par(o, name).eval()
            except Exception as e:
                raise Refused('%s.%s: the expression %s fails: %s' % (o.name, name, v[1:], _why(o, e)))


@_undoable
def c_set(path, **values):
    """Set parameters. A value starting with = is set as an expression."""
    targets = _os(path)
    if len(targets) == 1:
        return _set_pars(targets[0], values) + _trouble(targets)
    return '\n'.join('%s %s' % (t.path, _set_pars(t, values)) for t in targets) + _trouble(targets)


@_undoable
def c_pulse(path, name):
    """Press a pulse parameter."""
    _par(_o(path), name).pulse()
    return 'pulsed %s' % name


_FLAGS = ('bypass', 'lock', 'display', 'render', 'viewer', 'allowCooking', 'activeViewer', 'expose')


@_undoable
def c_flag(path, **flags):
    """Change flags: bypass lock display render viewer allowCooking."""
    for name in flags:
        if name not in _FLAGS:
            raise Refused('unknown flag: %s. flags: %s' % (name, ' '.join(_FLAGS)))
    targets = _os(path)
    for o in targets:
        for name, v in flags.items():
            setattr(o, name, bool(v))
    return '%d op(s): %s' % (len(targets), ' '.join('%s=%s' % (n, _num(bool(v))) for n, v in flags.items()))


@_undoable
def c_new(parent, type, name=None, x=None, y=None, **pars):
    """Create an OP. Write the type like noiseTOP. The remaining name=value are parameters."""
    p = _o(parent)
    o = _create(p, type, name)
    if x is not None and y is not None:
        o.nodeX, o.nodeY = int(x), int(y)
    else:
        _beside(p, [o])
    _claim([o])
    s = '%s %s' % (o.path, o.OPType)
    return s + (' ' + _set_pars(o, pars) if pars else '') + _hints([o]) + _trouble([o])


# What is worth knowing about a type at the moment one is made. Said by the command that makes it, so that it
# does not have to be read beforehand. Advice, not a rule: nothing is refused or changed because of it.
_ON_CREATE = {
    'geometryCOMP': 'it contains torus1: delete it if it is not needed. Instances that bank need instrord=zxy',
    'renderTOP': 'camera and geometry are looked up by name: set them explicitly',
    'cameraCOMP': 'tz starts at 5. A camera that banks needs rord=zxy (roll, pitch, then yaw)',
    'glslTOP': 'one input connector takes several wires (setInputs([a, b, c])); inputs past the third go in the tops parameter',
    'glslPOP': 'read an input attribute as TDIn_Name(), write Name[id], list what is written in outputattrs, and give each uniform a type (vec0type=vec4)',
    'poptoTOP': 'in its default mode it writes P and ignores Attributes Scope: set rgbamode=custom for another attribute',
    'particlePOP': 'the Null POP at the end of the forces wired after it goes in targetpop; after changing parameters press initializepulse and startpulse',
    'moviefileoutTOP': 'td.py record does this for a few seconds without leaving an OP behind',
    'rampTOP': 'its colours are the rows of the table DAT it makes beside itself (NAME_keys): read it with text, change it with write. '
               'A circular or radial ramp repeats past its edge unless extendleft=hold',
}


def _trouble(ops):
    """What is wrong with OPs that were just made or changed, for the reply of the command that did it. They
    are cooked first: an OP nothing looks at has not cooked yet, and until it has, TD knows of no error."""
    out = []
    for o in ops:
        try:
            o.cook()
        except Exception:
            pass
        for label, method in (('E', 'errors'), ('E', 'scriptErrors'), ('W', 'warnings')):
            try:
                found = getattr(o, method)() or ''
            except Exception:
                found = ''
            for ln in found.splitlines():
                ln = re.sub(r'\s*\(/[^()]*\)$', '', ln.strip())
                ln = re.sub(r'^(/\S*:)?\s*(Warning|Error):\s*', '', ln)
                if ln and (label, o.name, ln) not in out:
                    out.append((label, o.name, ln))
    return ''.join('\n%s %s: %s' % t for t in out[:12]) + ('\n... %d more: td.py err' % (len(out) - 12) if len(out) > 12 else '')


def _hints(ops):
    seen, out = set(), []
    for o in ops:
        t = o.OPType
        if t in _ON_CREATE and t not in seen:
            seen.add(t)
            out.append('note  %s: %s' % (t, _ON_CREATE[t]))
    return ('\n' + '\n'.join(out)) if out else ''


def _create(p, type, name=None):
    if not p.isCOMP:
        raise Refused('%s is not a COMP' % p.path)
    # Look the type up as a class first, for builds that do not accept the type name as a string.
    try:
        cls = eval(type)
    except Exception:
        cls = type
    try:
        o = p.create(cls, name) if name else p.create(cls)
    except Exception:
        known = [getattr(t, '__name__', str(t)) for fam in families.values() for t in fam]
        near = difflib.get_close_matches(str(type), known, 6, 0.4)
        raise Refused('cannot create %s in %s. near: %s (td.py types PATTERN)' % (type, p.path, ' '.join(near) or '-'))
    # Scripted OPs start with the node viewer off. Turn it on so the network shows what each node makes.
    try:
        o.viewer = True
    except Exception:
        pass
    return o


@_undoable
def c_build(parent, spec):
    """Create and wire several OPs. Each spec line is "name type [par=value ...]", "a -> b" or "a -> b[1]"."""
    p = _o(parent)
    made, links, tight, into, wired_at, later = {}, [], '', [], {}, []
    for n, raw in enumerate(spec.splitlines(), 1):
        m = re.match(r'^\s*(\S+)\s*->\s*([^\s\[#]+)(?:\[(\d+)\])?\s*(#.*)?$', raw)
        if m:
            at = (m.group(2), int(m.group(3) or 0))
            if at in wired_at:
                raise Refused('line %d: %s[%d] is already wired on line %d, and a second wire there would replace '
                              'the first. A further input is %s[%d]' % (n, at[0], at[1], wired_at[at], at[0], at[1] + 1))
            wired_at[at] = n
    x = _max([getattr(c, 'nodeX', 0) + getattr(c, 'nodeWidth', 130) for c in p.children] or [0]) + 70
    rewired = []      # inputs of OPs that were there, and what each was wired from, to put back on a failure
    try:
        for n, raw in enumerate(spec.splitlines(), 1):
            ln, _, note = raw.partition('#')
            ln, note = ln.strip(), note.strip()
            if not ln:
                continue
            m = re.match(r'^(\S+)\s*->\s*([^\s\[]+)(?:\[(\d+)\])?$', ln)
            if m:
                links.append((n, m.group(1), m.group(2), int(m.group(3) or 0)))
                continue
            parts = ln.split()
            if len(parts) < 2:
                raise Refused('line %d: expected "name type [par=value ...]" or "a -> b": %s' % (n, raw))
            o = _create(p, parts[1], parts[0])
            o.nodeX, o.nodeY = x, 0
            if note:
                # The text after # stays on the node as its comment, for whoever opens the network later.
                o.comment = note
            x += getattr(o, 'nodeWidth', 130) + 70
            vals = {}
            for kv in parts[2:]:
                k, _, v = kv.partition('=')
                try:
                    vals[k] = json.loads(v)
                except ValueError:
                    vals[k] = v
            if vals:
                later.append((o, vals))
            made[parts[0]] = o
        # Parameters are set once every OP of the spec exists, so that an expression may name one made further down.
        for o, vals in later:
            _set_pars(o, vals, check=False)
        for n, a, b, index in links:
            src = made.get(a) or _o(p.path.rstrip('/') + '/' + a)
            dst = made.get(b) or _o(p.path.rstrip('/') + '/' + b)
            if index >= len(dst.inputConnectors):
                raise Refused('line %d: %s' % (n, _no_input(dst, index)))
            if b not in made:
                con = dst.inputConnectors[index]
                try:
                    old = con.connections[0]
                    was = old.owner
                except Exception:
                    was = getattr(con, 'source', None)
                    old = was.outputConnectors[0] if was is not None else None
                if old is not None:
                    rewired.append((con, old))
                # A new OP takes over an input that was wired: it is being put into that wire.
                if a in made and was is not None and was.name not in made:
                    into.append((was, dst))
            dst.inputConnectors[index].connect(src.outputConnectors[0])
        # Expressions are tried last, with every OP made and wired: one may read a channel that only exists by now.
        for o, vals in later:
            _check_pars(o, vals)
    except Exception as e:
        # All or nothing: a spec that fails part-way leaves no OPs behind and no wire changed.
        for con, old in reversed(rewired):
            try:
                con.connect(old)
            except Exception:
                pass
        for o in made.values():
            try:
                if getattr(o, 'valid', True):
                    o.destroy()
            except Exception:
                pass
        if isinstance(e, Refused):
            raise Refused('%s. Nothing was made' % str(e).rstrip('.'))
        raise
    # When the COMP held nothing else, arrange the whole network along the wiring. Otherwise arrange only
    # what was made and set it beside what it is wired to; nothing that was already there moves.
    if made and len([c for c in p.children if getattr(c, 'dock', None) is None]) == len(made):
        _layout(made.values())
    elif made:
        tight = _beside(p, made.values(), into) + _backward(made.values())
    _claim(list(made.values()))
    return 'made %d: %s; wired %d' % (len(made), ' '.join(o.name for o in made.values()), len(links)) + _hints(made.values()) + tight + _trouble(made.values())


_GAP = 40  # the space left between neighbouring nodes, along the wiring and between rows
_RUN, _RUN_MAX = 0.3, 220  # sideways room a wire gets for each unit it goes up or down, and the most it gets


def _layout(ops, x0=0, y0=0):
    """Place OPs left to right along the wiring, from (x0, y0). A reference in a parameter counts as a wire
    from the OP that is named to the OP that names it. A side chain sits in the columns just before
    the OP it joins instead of piling up at the far left, and the branches of a fan-out start in one column.
    A chain runs along one row: an OP shares the row of what its first input feeds into, and each further
    input comes in from a row below, under everything that leads into the inputs before it. Chains keep the
    top-to-bottom order they had; a branch starts in the nearest clear row under where it leaves, and a chain
    nothing ties to the ones above starts past a narrow empty row. Unwired OPs that nothing refers to go in
    columns to the right, no taller than the wired part.
    DATs docked to an OP are tucked under it. Returns the width and height used."""
    ops = list(ops)
    inside = set(o.path for o in ops)
    order = dict((o.path, n) for n, o in enumerate(ops))
    depth = {}

    def src(i):
        # A wire out of a COMP starts at an Out operator inside it: here it starts at the COMP.
        return i if i is None or i.path in inside else _up(i)

    rin = dict((o.path, [i for i in map(src, o.inputs) if i is not None and i.path in inside]) for o in ops)
    rout = {}
    for o in ops:
        for i in rin[o.path]:
            rout.setdefault(i.path, []).append(o)

    # What each OP names in its parameters, among the OPs being arranged. Only looked up when some OP has no
    # wire at all: those are the ones a parameter can place.
    reads, feeds, fed = {}, {}, {}

    def leads(a, b):
        """Whether what a makes already reaches b, by wires or by the references taken so far. A reference
        that would close a ring is left out: the wires decide the order, and no wire is turned back for it."""
        todo, seen = [a], set([a.path])
        while todo:
            n = todo.pop()
            if n.path == b.path:
                return True
            for x in rout.get(n.path, []) + fed.get(n.path, []):
                if x.path not in seen:
                    seen.add(x.path)
                    todo.append(x)
        return False
    free = [o for o in ops if not [i for i in o.inputs if i is not None] and not o.outputs and o.path not in rout]
    if len(ops) > 1:
        by_name = dict((o.name, o) for o in ops)
        word = re.compile(r'(?<![\w/])(%s)(?!\w)' % '|'.join(re.escape(n) for n in by_name))
        for o in ops:
            for name in word.findall(_said(o)):
                if name != o.name and by_name[name] not in reads.setdefault(o.path, []):
                    reads[o.path].append(by_name[name])
        # People set an OP that another reads in a parameter to the left of the one reading it and close by,
        # as they would if the two were wired (in the networks that come with TD, three references in four).
        # So a reference is arranged as a wire that is not drawn: from the OP that is named to the OP that
        # names it. The exception is a material that reads nothing itself: it is assigned, not read from, and
        # sits right under its Geometry COMP.
        step = set(o.path for o in ops if o.family != 'MAT' or reads.get(o.path) or o not in free)
        for o in ops:
            for n in reads.get(o.path, ()):
                if n.path in step and n not in rin[o.path] and not leads(o, n):
                    feeds.setdefault(o.path, []).append(n)
                    fed.setdefault(n.path, []).append(o)

    def ins(o):
        return rin[o.path] + feeds.get(o.path, [])

    def outs(o):
        return rout.get(o.path, []) + fed.get(o.path, [])

    def walk(o, seen):
        if o.path in depth:
            return depth[o.path]
        if o.path in seen:
            return -1  # a feedback loop: do not follow it
        seen = seen | set([o.path])
        depth[o.path] = d = 1 + _max([walk(i, seen) for i in ins(o)] or [-1])
        return d

    # Start from the ends of the network, so that a loop is cut at the wire that leads back to its start.
    for o in sorted(ops, key=lambda o: (len(outs(o)) > 0, order[o.path])):
        walk(o, set())
    wired = [o for o in ops if ins(o) or outs(o)]
    # Move an OP up to the column before what it feeds, unless something that feeds it also feeds others:
    # then it stays in the column after its source, so that the branches of a fan-out line up.
    for o in sorted(wired, key=lambda o: -depth[o.path]):
        later = [depth[x.path] for x in outs(o) if depth[x.path] > depth[o.path]]
        if later and not [i for i in ins(o) if len(outs(i)) > 1]:
            depth[o.path] = min(later) - 1
    loose = [o for o in ops if o not in wired]
    row, cells = {}, {}

    def reach(o):
        """The leftmost column that o and what leads into it will take."""
        lo, todo, seen = depth[o.path], [o], set([o.path])
        while todo:
            n = todo.pop()
            lo = min(lo, depth[n.path])
            for i in ins(n):
                if i.path not in row and i.path not in seen and depth[i.path] < depth[n.path]:
                    seen.add(i.path)
                    todo.append(i)
        return lo

    def clear(r, lo, hi):
        # Free, with an empty cell on either side: an OP right next to an unrelated one reads as wired to it.
        return not [c for c in cells.get(r, ()) if lo - 1 <= c <= hi + 1]

    def below(r, lo, hi):
        r += 1
        while not clear(r, lo, hi):
            r += 1
        return r

    def place(o, r):
        row[o.path] = r
        cells.setdefault(r, set()).add(depth[o.path])
        # Only the OP on the first input carries the row on. When that one is not among the OPs being arranged
        # (it was already there), the others all come in from below.
        along = ([src(i) for i in o.inputs if i is not None] or feeds.get(o.path) or [None])[0] in ins(o)
        for i in ins(o):
            if i.path in row or depth[i.path] >= depth[o.path]:
                continue
            # An OP that also feeds something further along this row, past the OP it is reached from, would
            # have that wire hidden behind the OPs in between: it goes below, like a further input.
            hidden = [x for x in outs(i) if x is not o and row.get(x.path) == r
                      and depth[x.path] - depth[i.path] > 1]
            place(i, r if along and not hidden else below(r, reach(i), depth[i.path]))
            along = False

    ends = [o for o in wired if not [x for x in outs(o) if depth[x.path] > depth[o.path]]]
    # The end furthest along takes the top row, so the longest line through the network runs straight and the
    # shorter branches hang under it. Ends that already sit at different heights keep that order.
    # The rows depend on the order the ends are taken in, and a branch may land above an end taken before it.
    # So the rows are filled again in the order they came out, until that order gives the same rows:
    # arranging what is already arranged then changes nothing.
    # (A taller node is centred on its row, so its height is taken out to tell which row it was on.)
    height = dict((o.path, -o.nodeY - (int(getattr(o, 'nodeHeight', 90)) - 90) // 2) for o in wired)
    tried = []
    for _ in range(12):
        row.clear()
        cells.clear()
        for o in sorted(ends, key=lambda o: (height[o.path], -depth[o.path], order[o.path])) + wired:
            if o.path not in row:
                before = set(row)
                # A branch off what is already set down starts in the nearest clear row under where it leaves,
                # not under everything: it stays beside what it came from.
                todo, seen, anchors = [o], set([o.path]), []
                while todo:
                    for i in ins(todo.pop()):
                        if i.path in row:
                            anchors.append(i)
                        elif i.path not in seen and i.path in depth:
                            seen.add(i.path)
                            todo.append(i)
                if anchors:
                    near = sorted(anchors, key=lambda i: -depth[i.path])[0]
                    place(o, below(row[near.path], min(depth[k] for k in seen), depth[o.path]))
                else:
                    place(o, _max(cells) + 1 if cells else 0)
                new = [k for k in wired if k.path in row and k.path not in before]
                # What neither a wire nor a reference ties to the rows above is another line of work: it starts
                # past a narrow empty row, so the space says where one ends and the next begins.
                if before and not anchors:
                    for k in new:
                        cells[row[k.path]].discard(depth[k.path])
                        row[k.path] += 1
                    for k in new:
                        cells.setdefault(row[k.path], set()).add(depth[k.path])
                    for r in [r for r in cells if not cells[r]]:
                        del cells[r]
        # Whatever order the rows were filled in, no wire may be left running along a row behind an OP that sits
        # between its two ends: the OP it starts from goes down to the nearest clear row.
        for _ in range(len(wired) * 2):
            hit = [i for o in wired for i in ins(o) if row[i.path] == row[o.path]
                   and [c for c in cells[row[o.path]] if depth[i.path] < c < depth[o.path]]]
            if not hit:
                break
            i = hit[0]
            cells[row[i.path]].discard(depth[i.path])
            row[i.path] = below(row[i.path], depth[i.path], depth[i.path])
            cells.setdefault(row[i.path], set()).add(depth[i.path])
        got = dict((p, row[p]) for p in height)
        if got == height or len(tried) == 11:
            break
        if got in [g for h, g in tried]:
            # The orders go round in a ring: always settle on the same one of them.
            ring = tried[[g for h, g in tried].index(got):] + [(height, got)]
            height = sorted(ring, key=lambda hg: sorted(hg[1].items()))[0][0]
            tried = [None] * 11
            continue
        tried.append((height, got))
        height = got
    cell = dict((o.path, (depth[o.path], row[o.path])) for o in wired)
    # What is left unwired by now is a material that reads nothing, or an OP nothing refers to. The material
    # goes right under the OP it is assigned to; the rest go to the right in columns, past an empty one, so
    # the network grows sideways and not downward.
    loose.sort(key=lambda o: (o.family, o.name))
    named, kids = {}, {}
    by_name = dict((o.name, o) for o in loose)
    # Wired OPs are asked first: an OP named from the wiring belongs there before anywhere else.
    for o in wired + loose:
        for n in reads.get(o.path, ()):
            if n.name in by_name and n.name not in named:
                named[n.name] = o
                kids.setdefault(o.path, []).append(n)

    hung = {}

    def under(o, top=None):
        top = top or o.path
        c = cell[o.path][0]
        for k in kids.get(o.path, ()):
            if k.path in cell:
                continue
            # Right under it, past what already hangs from the same OP. Where another OP has that cell, a row
            # is opened for it: further down the column it would sit under an OP it has nothing to do with,
            # and read as that one's own.
            r = cell[o.path][1] + 1
            there = dict((v, p) for p, v in cell.items())
            while hung.get(there.get((c, r))) == top:
                r += 1
            if (c, r) in there:
                for p, (pc, pr) in list(cell.items()):
                    if pr >= r:
                        cell[p] = (pc, pr + 1)
                        if p in row:
                            row[p] = pr + 1
                moved = dict((n + 1 if n >= r else n, cols) for n, cols in cells.items())
                cells.clear()
                cells.update(moved)
            cells.setdefault(r, set()).add(c)
            cell[k.path], hung[k.path] = (c, r), top
            under(k, top)

    def family(o, seen=None):
        """What o names among the unwired OPs not set down yet, and what those name, in that order."""
        seen = seen if seen is not None else set([o.path])
        out = []
        for k in kids.get(o.path, ()):
            if k.path not in seen and k.path not in cell:
                seen.add(k.path)
                out.append(k)
                out.extend(family(k, seen))
        return out

    for o in wired:
        under(o)
    wide = (_max([depth[o.path] for o in wired] + [0]) + 2) if wired else 0
    tall = _max(_max(cells) + 1 if cells else 0, 3)
    c, r = wide, 0
    # First the ones nothing names, each followed by what it names; then whatever only names itself in a ring.
    for o in [o for o in loose if o.name not in named] + loose:
        if o.path in cell:
            continue
        group = [o] + family(o)
        # A group stays in one column where it can: an OP and what it names are not split over two.
        if r and r + len(group) > tall:
            c, r = c + 1, 0
        for k in group:
            if r >= tall and len(group) > tall:
                c, r = c + 1, 0
            cell[k.path] = (c, r)
            r += 1
    # A column is as wide, and a row as tall, as its largest node with whatever is docked under it needs.
    cw, ch = {}, {}
    for o in ops:
        c, r = cell[o.path]
        docks = len(_shown_docks(o))
        cw[c] = _max(cw.get(c, 130 + _GAP), int(getattr(o, 'nodeWidth', 130)) + _GAP, docks * 150 - 20 + _GAP)
        ch[r] = _max(ch.get(r, 90 + _GAP), int(getattr(o, 'nodeHeight', 90)) + _GAP + (110 if docks else 0))
    for r in range(_max(ch) + 1):
        if r not in ch:
            ch[r] = 60       # a row left empty between two lines of work
    xs, ys = {0: 0}, {0: 0}
    for r in range(_max(ch) + 1):
        ys[r + 1] = ys[r] + ch.get(r, 90 + _GAP)
    # A wire that climbs or drops a long way between two close columns runs nearly upright and is hard to
    # follow, so the columns it joins are moved apart: the further it goes up or down, the more room it has
    # to run sideways, up to a limit.
    rise = {}
    for o in ops:
        cb, rb = cell[o.path]
        for i in rin[o.path]:
            ca, ra = cell[i.path]
            if ca < cb and ra != rb:
                rise.setdefault(cb, []).append((i, ca, abs(ys[ra] - ys[rb])))
    for c in range(_max(cw) + 1):
        xs[c + 1] = xs[c] + cw.get(c, 130 + _GAP)
        for i, ca, dy in rise.get(c + 1, ()):
            room = xs[c + 1] - (xs[ca] + int(getattr(i, 'nodeWidth', 130)))
            xs[c + 1] += _max(0, int(min(_GAP + dy * _RUN, _RUN_MAX)) - room)
    for o in ops:
        c, r = cell[o.path]
        # A taller node is centred on its row, so that the wires along the row stay level.
        o.nodeX, o.nodeY = x0 + xs[c], y0 - ys[r] - (int(getattr(o, 'nodeHeight', 90)) - 90) // 2
        # Shown ones side by side under the OP; folded ones stay tucked under it for when they are opened.
        for k, dk in enumerate(_shown_docks(o) + [d for d in (getattr(o, 'docked', []) or []) if _folded(d)]):
            dk.nodeX, dk.nodeY = o.nodeX + k * 150, o.nodeY - 110
    return (xs[_max(cw) + 1], ys[_max(ch) + 1]) if ops else (0, 0)


def _pars_said(o):
    try:
        return ' '.join('%s %s' % (p.expr or '', p.val if isinstance(p.val, str) else '')
                        for p in o.pars() if not p.isDefault)
    except Exception:
        return ''


_INCLUDE = re.compile(r'#include\s*<([\w.]+)>|\bop\(\s*[\'"]([\w.]+)[\'"]\s*\)')


def _said(o):
    """Where an OP names other OPs: the expressions and text values of its parameters that are not at their
    default, what the OPs inside a COMP name one level up (../name), and in the text of a DAT, the OPs it
    includes in a shader (#include <name>) or looks up by a plain name in Python (op('name')). TouchDesigner
    draws a link for each of these, so they are arranged as references too."""
    out = [_pars_said(o)]
    try:
        for k in (o.children if getattr(o, 'isCOMP', False) else []):
            out.append(re.sub(r'\.\./(\w+)', r' \1', _pars_said(k)))
    except Exception:
        pass
    try:
        if getattr(o, 'isDAT', False) and isinstance(o.text, str):
            out.extend(a or b for a, b in _INCLUDE.findall(o.text[:200000]))
    except Exception:
        pass
    return ' '.join(out)


# Where this bridge last put each OP it made or arranged, by OP id. An OP that is not in here, or is no longer
# where it was put, was placed by someone else: by hand, or by a script. Kept across a reload of the bridge.
if not hasattr(_state, 'placed'):
    _state.placed = {}


def _claim(ops):
    for o in _extent(ops)[0] if ops else []:
        _state.placed[o.id] = (o.nodeX, o.nodeY)


def _foreign(ops):
    return [o for o in ops if _state.placed.get(o.id) != (o.nodeX, o.nodeY)]


def _strange(ops):
    """OPs this bridge never placed: someone else made them, by hand or by a script."""
    return [o for o in ops if o.id not in _state.placed]


def _folded(o):
    """A docked OP that is folded away under its owner: TD draws it as a small icon, not as a node."""
    return getattr(o, 'dock', None) is not None and not getattr(o, 'showDocked', True)


def _shown_docks(o):
    return [d for d in (getattr(o, 'docked', []) or []) if not _folded(d)]


def _extent(ops):
    """The OPs with whatever is docked to them, and the rectangle they cover (left, bottom, right, top).
    Docked OPs that are folded away come along in the list and do not count for the rectangle."""
    ops = list(ops)
    for o in list(ops):
        ops.extend(getattr(o, 'docked', []) or [])
    seen = [o for o in ops if not _folded(o)]
    return ops, (min(o.nodeX for o in seen), min(o.nodeY for o in seen),
                 _max(o.nodeX + getattr(o, 'nodeWidth', 130) for o in seen),
                 _max(o.nodeY + getattr(o, 'nodeHeight', 90) for o in seen))


def _settle(p, ops, left, top):
    """Move OPs as one group, keeping their arrangement, so that the group's left edge is at `left` and its
    top edge at `top`, or at the nearest height where it covers no other OP of the COMP (lower is tried
    before higher). Returns False, moving nothing, when no such height is near."""
    mine, (x0, y0, x1, y1) = _extent(ops)
    paths = set(o.path for o in mine)
    others = [(c.nodeX - 20, c.nodeY - 20, c.nodeX + getattr(c, 'nodeWidth', 130) + 20,
               c.nodeY + getattr(c, 'nodeHeight', 90) + 20)
              for c in p.children if c.path not in paths and c.OPType != 'annotateCOMP' and not _folded(c)]
    # A wire that runs level between two of the others is taken ground too: an OP set down on it would hide it.
    for c in p.children:
        for i in ([] if c.path in paths else c.inputs):
            if i is None or i.path in paths:
                continue
            ya, yb = i.nodeY + getattr(i, 'nodeHeight', 90) // 2, c.nodeY + getattr(c, 'nodeHeight', 90) // 2
            if abs(ya - yb) <= 20 and i.nodeX + getattr(i, 'nodeWidth', 130) < c.nodeX:
                others.append((i.nodeX + getattr(i, 'nodeWidth', 130), min(ya, yb) - 10, c.nodeX, _max(ya, yb) + 10))
    dx, step = left - x0, 90 + _GAP      # one row at a time
    for k in range(60):
        for dy in ((top - y1 - k * step, top - y1 + k * step) if k else (top - y1,)):
            # Node by node, not the rectangle around the group: an L-shaped group fits around a corner.
            if not [1 for o in mine if not _folded(o) for bx0, by0, bx1, by1 in others
                    if o.nodeX + dx < bx1 and bx0 < o.nodeX + getattr(o, 'nodeWidth', 130) + dx
                    and o.nodeY + dy < by1 and by0 < o.nodeY + getattr(o, 'nodeHeight', 90) + dy]:
                # Positions are worked out first and docked OPs set after their owners, so the result is the
                # same whether or not moving an owner carries its docked OPs along.
                for o, x, y in [(o, o.nodeX + dx, o.nodeY + dy) for o in mine]:
                    o.nodeX, o.nodeY = x, y
                return True
    return False


def _backward(ops):
    """Said by build when what it added had to go where a wire to or from an OP that was already there runs
    right to left: there was no room between the two. Nothing is moved for it; the owner may want to."""
    ops = list(ops)
    mine = set(o.path for o in ops)
    out = []
    for o in ops:
        for a, b in [(i, o) for i in o.inputs if i is not None and i.path not in mine] + \
                    [(o, x) for x in o.outputs if x.path not in mine]:
            if a.nodeX + getattr(a, 'nodeWidth', 130) > b.nodeX:
                there = b if b.path not in mine else a
                out.append('note  %s -> %s runs right to left: there was no room beside %s. Nothing that was there '
                           'was moved; if its owner agrees, `move` it to make room' % (a.name, b.name, there.name))
    return ('\n' + '\n'.join(out[:3])) if out else ''


def _inline(p, ops, before, after):
    """Set OPs that were wired into an existing wire, before -> after, on the row of that wire. When they do
    not fit between the two, `after` and everything to its right is moved further right by what is missing:
    the arrangement keeps its shape and no wire has to turn back. Returns what to say about it, or None when
    the OPs do not form a line from one to the other."""
    ops = list(ops)
    first = [o for o in ops if before in o.inputs]
    last = [o for o in ops if after in o.outputs]
    if not first or not last or before.nodeX >= after.nodeX:
        return None
    main = [o for o in ops if [i for i in o.inputs if i is not None] or o.outputs]
    side = [o for o in ops if o not in main]
    _layout(main)
    a, z = first[0], last[0]
    if a.nodeY + getattr(a, 'nodeHeight', 90) // 2 != z.nodeY + getattr(z, 'nodeHeight', 90) // 2:
        return None
    grouped, (x0, y0, x1, y1) = _extent(ops)
    inside = set(o.path for o in grouped)
    left = before.nodeX + getattr(before, 'nodeWidth', 130) + _GAP - (a.nodeX - x0)
    top = before.nodeY + getattr(before, 'nodeHeight', 90) + (_extent(main)[1][3] - a.nodeY - getattr(a, 'nodeHeight', 90))
    push = left + (z.nodeX - x0) + getattr(z, 'nodeWidth', 130) + _GAP - after.nodeX
    said = ''
    if push > 0:
        cut, moves, count = after.nodeX, [], 0
        for c in p.children:
            if c.path in inside or getattr(c, 'dock', None) is not None:
                continue
            if c.OPType == 'annotateCOMP':
                if c.nodeX >= cut:
                    moves.append((c, 'nodeX', c.nodeX + push))
                elif c.nodeX + c.nodeWidth > cut:
                    moves.append((c, 'nodeWidth', c.nodeWidth + push))
            elif c.nodeX >= cut:
                count += 1
                moves.append((c, 'nodeX', c.nodeX + push))
                moves.extend((d, 'nodeX', d.nodeX + push) for d in getattr(c, 'docked', []) or [])
        # What this bridge had placed is still where it put it, after this move as before.
        own = [c for c, name, v in moves if name == 'nodeX' and not _foreign([c])]
        for c, name, v in moves:
            setattr(c, name, v)
        for c in own:
            _state.placed[c.id] = (c.nodeX, c.nodeY)
        said = '\nnote  made room on the wire %s -> %s: moved %s%s right by %d' % (
            before.name, after.name, after.name,
            ' and the %d OPs to its right, as one piece,' % (count - 1) if count > 1 else '', push)
    _settle(p, main, left, top)
    if side:
        _layout(side)
        _settle(p, side, _extent(main)[1][0], _extent(main)[1][1] - _GAP)
    return said


def _groups(ops):
    """OPs split into the sets that are wired to one another."""
    ops = list(ops)
    of = dict((o.path, n) for n, o in enumerate(ops))
    for o in ops:
        for i in o.inputs:
            if i is not None and i.path in of and of[i.path] != of[o.path]:
                a, b = of[i.path], of[o.path]
                for k in of:
                    if of[k] == b:
                        of[k] = a
    out = {}
    for o in ops:
        out.setdefault(of[o.path], []).append(o)
    return list(out.values())


def _place(p, ops, others):
    """Set one group beside the OP that feeds it, or the OP it feeds, or failing those to the right of all."""
    inside = set(o.path for o in _extent(ops)[0])
    _layout(ops)
    _, (x0, y0, x1, y1) = _extent(ops)
    feeds = [(i, o) for o in ops for i in o.inputs if i is not None and i.path not in inside]
    takes = [(t, o) for o in ops for t in o.outputs if t.path not in inside]
    gap = _GAP
    if feeds:
        # Beside the source furthest along the network, so the wire to it is the short one.
        there, o = sorted(feeds, key=lambda f: -f[0].nodeX)[0]
        left = there.nodeX + getattr(there, 'nodeWidth', 130) + gap - (o.nodeX - x0)
    elif takes:
        there, o = sorted(takes, key=lambda t: t[0].nodeX)[0]
        left = there.nodeX - gap - (o.nodeX + getattr(o, 'nodeWidth', 130) - x0)
    if feeds or takes:
        top = there.nodeY + getattr(there, 'nodeHeight', 90) + (y1 - o.nodeY - getattr(o, 'nodeHeight', 90))
        if _settle(p, ops, left, top):
            return
    _settle(p, ops, _max(c.nodeX + getattr(c, 'nodeWidth', 130) for c in others) + gap,
            _max(c.nodeY + getattr(c, 'nodeHeight', 90) for c in others))


def _beside(p, ops, into=()):
    """Place OPs just added to a COMP that already holds others. Each set of OPs wired to one another is
    arranged along its own wiring and set to the right of the existing OP that feeds it, in line with it;
    failing that, to the left of the existing OP it feeds; failing that, to the right of everything. Where
    the spot is taken it goes to the nearest free height. Nothing that was already there moves, except to
    make room for OPs wired into an existing wire (into: pairs of the OPs that wire ran between). Returns
    what to say about it."""
    ops = list(ops)
    inside = set(o.path for o in _extent(ops)[0])
    others = [c for c in p.children if c.path not in inside and c.OPType != 'annotateCOMP']
    if not others:
        return ''
    wired = [g for g in _groups(ops) if len(g) > 1 or [i for i in g[0].inputs if i is not None] or g[0].outputs]
    loose = [o for o in ops if not [g for g in wired if o in g]]
    said, last = '', None
    # Left to right, so that room made for one group is already there when the next is placed.
    for g in sorted(wired, key=lambda g: min([i.nodeX for o in g for i in o.inputs if i is not None and i.path not in inside] or [0])):
        pair = [(b, a) for b, a in into if [o for o in g if b in o.inputs] and [o for o in g if a in o.outputs]]
        done = _inline(p, g, *pair[0]) if pair else None
        if done is None:
            _place(p, g, others)
        said += done or ''
        last = g
    if loose and last is not None:
        _layout(loose)
        (x0, y0, x1, y1) = _extent(last)[1]
        _settle(p, loose, x0, y0 - _GAP)
    elif loose:
        # Unwired OPs that name one that was already there (a Geometry COMP made for a material that exists)
        # go under it. Failing that, to the right of everything.
        _layout(loose)
        said_by = ' '.join(_said(o) for o in loose)
        there = [c for c in others if re.search(r'(?<![\w/])%s(?!\w)' % re.escape(c.name), said_by)]
        if not (there and _settle(p, loose, there[0].nodeX, there[0].nodeY - _GAP)):
            _place(p, loose, others)
    return said


def c_show(path):
    """Show a COMP in the network editor, framed so that all of it is in view. Used by td.py shot."""
    c = _o(path)
    if not c.isCOMP:
        raise Refused('%s is not a COMP' % c.path)
    editors = [p for p in ui.panes if p.type == PaneType.NETWORKEDITOR]
    if not editors:
        raise Refused('no network editor is open in TD')
    editors[0].owner = c
    editors[0].home()
    return c.path


def _win_api():
    import ctypes
    from ctypes import wintypes
    V, I, U = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    u.GetWindowDC.restype, u.GetWindowDC.argtypes = V, [wintypes.HWND]
    u.ReleaseDC.argtypes = [wintypes.HWND, V]
    u.PrintWindow.argtypes = [wintypes.HWND, V, U]
    g.CreateCompatibleDC.restype, g.CreateCompatibleDC.argtypes = V, [V]
    g.CreateCompatibleBitmap.restype, g.CreateCompatibleBitmap.argtypes = V, [V, I, I]
    g.SelectObject.restype, g.SelectObject.argtypes = V, [V, V]
    g.GetDIBits.argtypes = [V, V, U, U, V, V, U]
    g.DeleteObject.argtypes = [V]
    g.DeleteDC.argtypes = [V]
    return ctypes, wintypes, u, g


def _win_windows():
    """The visible windows of this TD process, as (area, handle, width, height)."""
    ctypes, wintypes, u, g = _win_api()
    pid, found = os.getpid(), []

    def each(h, _):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h):
            r = wintypes.RECT()
            u.GetWindowRect(h, ctypes.byref(r))
            found.append(((r.right - r.left) * (r.bottom - r.top), h, r.right - r.left, r.bottom - r.top))
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(each), 0)
    return found


def _win_capture(h, w, hgt, file):
    """Save one window of this process as a PNG, as the compositor holds it."""
    import struct
    import zlib
    ctypes, wintypes, u, g = _win_api()
    head = struct.pack('<IiiHHIIiiII', 40, w, -hgt, 1, 32, 0, 0, 0, 0, 0, 0)     # top row first, 32 bits a pixel
    buf = ctypes.create_string_buffer(w * hgt * 4)
    dc = u.GetWindowDC(h)
    mem = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, w, hgt)
    try:
        g.SelectObject(mem, bmp)
        # 2 asks for the window as the compositor holds it, which is what includes a GPU-drawn surface.
        drawn = u.PrintWindow(h, mem, 2)
        got = g.GetDIBits(mem, bmp, 0, hgt, buf, ctypes.create_string_buffer(head + b'\0' * 12), 0)
    finally:
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(h, dc)
    if not drawn or got != hgt:
        raise Refused('Windows did not hand over the picture of the window (PrintWindow %s, rows %s of %s)' % (drawn, got, hgt))
    raw = buf.raw
    rgb = bytearray(w * hgt * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
    if not any(rgb[::997]):
        raise Refused('the picture of the window came back black: the window may be minimised or the display asleep')
    rows = b''.join(b'\0' + bytes(rgb[y * w * 3:(y + 1) * w * 3]) for y in range(hgt))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    os.makedirs(os.path.dirname(os.path.abspath(file)), exist_ok=True)
    with open(file, 'wb') as fp:
        fp.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, hgt, 8, 2, 0, 0, 0)) +
                 chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b''))
    return file


def c_window(file=None):
    """Save a picture of this TD's own main window as a PNG (Windows). Taken from inside TD, so it works
    when the command comes from a session that has no desktop of its own, such as SSH. Used by td.py shot."""
    if os.name != 'nt':
        raise Refused('on this system td.py takes the picture itself')
    found = _win_windows()
    if not found or _max(found)[0] <= 0:
        raise Refused('this TD has no visible window (minimised, or started without a desktop)')
    _, h, w, hgt = _max(found)
    return _win_capture(h, w, hgt, file or os.path.join(_img, 'window.png'))


def _panel_comp(path):
    o = _o(path)
    if not o.isCOMP or getattr(o, 'panel', None) is None:
        raise Refused('%s is a %s, not a panel COMP (Container, Button, Slider, Field, Parameter ...). For a TOP, '
                      'use top' % (o.path, o.OPType))
    return o


def _performing():
    """The Window COMP the Perform window shows when Perform mode is on, else None."""
    try:
        if not ui.performMode:
            return None
        w = project.performWindowPath
        return w if hasattr(w, 'path') else op(str(w or '')) or str(w)
    except Exception:
        return None


def c_viewer(path, close=False):
    """Open a floating viewer of a panel COMP, borderless and at its own size, or close it again. Used by
    td.py panel on macOS, which takes the picture of the window it opens. In Perform mode nothing opens:
    the answer is 'perform', and the picture is of the Perform window."""
    o = _panel_comp(path)
    if close:
        o.closeViewer()
        return 'closed'
    if _performing() is not None:
        return 'perform'
    o.openViewer(unique=True, borders=False)
    return 'opened %dx%d' % (o.width, o.height)


def c_panel(path, file=None, frames=6):
    """Save a picture of a panel COMP as TD draws it: a floating viewer is opened at the panel's own size,
    left to draw for a few frames, taken and closed. In Perform mode the Perform window is taken instead.
    Windows only: on macOS td.py takes the picture itself."""
    if os.name != 'nt':
        raise Refused('on this system td.py takes the picture itself')
    o = _panel_comp(path)
    file = file or os.path.join(_img, o.path.strip('/').replace('/', '_') + '_panel.png')
    if _performing() is not None:
        found = _win_windows()
        if not found or _max(found)[0] <= 0:
            raise Refused('Perform mode is on, but its window is not visible (minimised?)')
        _, h, w, hgt = _max(found)
        return 'Perform mode is on: the Perform window, showing %s: %s' % (
            getattr(_performing(), 'path', _performing()), _win_capture(h, w, hgt, file))
    before = set(f[1] for f in _win_windows())
    o.openViewer(unique=True, borders=False)
    try:
        new = []
        for _ in range(_max(int(frames), 2) * 10):
            yield
            new = [f for f in _win_windows() if f[1] not in before and f[0] > 0]
            if new:
                break
        for _ in range(_max(int(frames), 2)):
            yield       # the viewer draws its first frames after it appears
        if not new:
            raise Refused('the viewer of %s did not appear' % o.path)
        _, h, w, hgt = _max(new)
        return '%s %dx%d: %s' % (o.path, o.width, o.height, _win_capture(h, w, hgt, file))
    finally:
        o.closeViewer()


_PANEL_VALUES = ('state', 'select', 'lselect', 'rselect', 'mselect', 'inside', 'rollover', 'u', 'v', 'click',
                 'value0', 'field', 'focusselect')


def _panel_values(o):
    out = {}
    for n in _PANEL_VALUES:
        try:
            v = getattr(o.panel, n)
        except Exception:
            continue
        if v is None:
            continue
        try:
            out[n] = float(v)
        except Exception:
            out[n] = str(v)
    return out


def c_click(path, u=0.5, v=0.5, frames=1, right=False):
    """Click a panel COMP as a mouse would: button down at u, v (0 to 1 from the bottom left of the panel),
    held for frames frames, then up. Its callbacks (a Panel Execute DAT, a Button's own) run as they do for a
    person's click. A panel takes a click only where TD draws it; when it is drawn nowhere (no Perform window,
    no viewer), a floating viewer is opened for the click and closed after. Reports which panel took the
    click, the panel values while the button was down and after it came up, and errors raised."""
    o = _panel_comp(path)
    try:
        u, v = float(u), float(v)
    except (TypeError, ValueError):
        raise Refused('u and v are numbers from 0 to 1, from the bottom left of the panel: --u 0.5 --v 0.5')
    if not (0 <= u <= 1 and 0 <= v <= 1):
        # Outside, no panel takes it, which would read as a panel drawn nowhere.
        raise Refused('u and v are from 0 to 1, from the bottom left of the panel: %s %s is outside it' % (_num(u), _num(v)))
    try:
        frames = _max(int(frames), 1)
    except (TypeError, ValueError):
        raise Refused('frames is how many frames the button is held down, a whole number')
    side = 'right' if right else 'left'
    scope = _up(o) or o
    errs = (scope.scriptErrors(recurse=True) or '') if hasattr(scope, 'scriptErrors') else ''
    kids = [o] + [c for c in o.findChildren() if getattr(c, 'panel', None) is not None]
    before = dict((c.id, _panel_values(c)) for c in kids)
    during = {}
    took, opened = [], False

    def taken():
        try:
            return [i[1].path for i in o.interactStatus() if len(i) > 2 and i[2] == 'touch' and hasattr(i[1], 'path')]
        except Exception:
            return []

    if hasattr(o, 'interactMouse'):
        down = False
        try:
            o.interactMouse(u, v, **{side: True})
            down = True
            took = taken()
            # A panel drawn somewhere reports itself or a child under the point, even over an empty part of
            # it. Nothing at all means it is drawn nowhere: let go, draw it in a viewer and press again. Not in
            # Perform mode, where a viewer would cover the show.
            if not took and _performing() is None:
                o.interactMouse(u, v, **{side: False})
                down = False
                try:
                    o.interactClear()
                except Exception:
                    pass
                o.openViewer(unique=True, borders=False)
                opened = True
                for _ in range(3):
                    yield
                o.interactMouse(u, v, **{side: True})
                down = True
                took = taken()
            for _ in range(frames):
                yield
            during = dict((c.id, _panel_values(c)) for c in kids if getattr(c, 'valid', True))
            o.interactMouse(u, v, **{side: False})
            down = False
            yield
        finally:
            # Whatever happens (an error, the bridge stopped between frames), no button is left held down
            # and no viewer opened here is left open.
            if down:
                o.interactMouse(u, v, **{side: False})
            try:
                o.interactClear()
            except Exception:
                pass
            if opened:
                o.closeViewer()
    elif hasattr(o, 'click'):
        # Builds without interactMouse: click() does the press and the release at once, and says nothing of
        # which panel took it.
        if o.OPType == 'buttonCOMP':
            o.click(1, **{side: True})
        else:
            o.click(u, v, **{side: True})
        took = None
    else:
        raise Refused('this build cannot click %s' % o.path)
    yield
    out = ['clicked %s at u %s v %s with the %s button%s%s' % (
        o.path, _num(u), _num(v), side,
        '' if took is None else ': taken by ' + ' '.join(took) if took else
        ': no panel took the click (u, v outside, or nothing there that takes a click)',
        ' (in a viewer opened for the click: the panel is drawn nowhere else)' if opened else '')]
    for c in [c for c in kids if getattr(c, 'valid', True)]:
        after, was, held = _panel_values(c), before.get(c.id, {}), during.get(c.id, {})
        changed = []
        for n in after:
            if n in ('u', 'v', 'inside', 'rollover'):
                continue
            seq = [was.get(n)] + ([held[n]] if n in held else []) + [after[n]]
            if len(set(map(str, seq))) > 1:
                # Down then up: a momentary button goes 0 -> 1 -> 0 and ends where it began.
                changed.append('%s %s' % (n, ' -> '.join(_num(x) for x in seq)))
        if changed:
            out.append('  %s  %s' % (_rel(c, o) if c is not o else c.name, '  '.join(changed)))
    if len(out) == 1:
        out.append('  no panel value changed, while the button was down or after')
    elif during:
        out.append('  (values: before -> while held down -> after)')
    now = (scope.scriptErrors(recurse=True) or '') if hasattr(scope, 'scriptErrors') else ''
    new = [ln.strip() for ln in now.splitlines() if ln.strip() and ln not in errs]
    out.extend('E %s' % ln for ln in new[:10])
    return '\n'.join(out)


@_undoable
def c_note(path, text=''):
    """Set the comment shown on an OP in the network. Empty text clears it."""
    targets = _os(path)
    for o in targets:
        o.comment = str(text)
    return '%d op(s) noted' % len(targets)


@_undoable
def c_knob(comp, page='Controls', **knobs):
    """Add custom parameters to a COMP, so the values worth changing sit in one place.
    Name=0.5 makes a float. Name=0.5@child.par also drives that parameter from it. Names look like Speed or Haze2."""
    c = _o(comp)
    if not c.isCOMP:
        raise Refused('%s is not a COMP' % c.path)
    if not knobs:
        raise Refused('give at least one Name=value')
    pg = None
    for g in c.customPages:
        if g.name == page:
            pg = g
    out = []
    for name, spec in knobs.items():
        if not re.match(r'^[A-Z][a-z0-9]*$', name):
            raise Refused('bad name %s: one capital letter, then lower case letters or digits (Speed, Haze2)' % name)
        value, _, target = str(spec).partition('@')
        try:
            value = float(value)
        except ValueError:
            raise Refused('%s: the value must be a number, got %s' % (name, value))
        dst = None
        if target:
            tpath, _, tpar = target.rpartition('.')
            t = _o(tpath if tpath.startswith('/') else c.path.rstrip('/') + '/' + tpath)
            dst = _par(t, tpar)
        p = getattr(c.par, name, None)
        if p is None:
            pg = pg or c.appendCustomPage(page)
            p = pg.appendFloat(name, label=name)[0]
            p.normMin, p.normMax = min(0.0, value * 2), _max(1.0, value * 2)
        p.default = value
        p.val = value
        if dst is not None:
            inside = dst.owner.path.rsplit('/', 1)[0] == c.path.rstrip('/')
            dst.expr = ('parent().par.%s' if inside else "op('" + c.path + "').par.%s") % name
            dst.mode = ParMode.EXPRESSION
            out.append('%s=%s -> %s.%s' % (name, _num(value), dst.owner.name, dst.name))
        else:
            out.append('%s=%s' % (name, _num(value)))
    return '%s [%s] %s' % (c.path, page, ' '.join(out))


@_undoable
def _fit_box(box, ops):
    """Size an annotation box around some OPs and whatever is docked to them and shown."""
    ops = list(ops)
    for o in list(ops):
        ops.extend(_shown_docks(o))
    x0 = min(o.nodeX for o in ops) - 60
    y0 = min(o.nodeY for o in ops) - 60
    x1 = _max(o.nodeX + getattr(o, 'nodeWidth', 130) for o in ops) + 60
    y1 = _max(o.nodeY + getattr(o, 'nodeHeight', 90) for o in ops) + 110
    box.nodeX, box.nodeY, box.nodeWidth, box.nodeHeight = x0, y0, x1 - x0, y1 - y0


def _box_viewer(box):
    """An Annotate COMP shows its own inner panel. Its default path to that panel breaks when the box is
    created or renamed by script, which leaves a warning on it; point it at the panel again."""
    try:
        box.par.opviewer.val = './annotation'
        box.par.reinitextensions.pulse()
    except Exception:
        pass


def _kids(p):
    return [c for c in p.children if getattr(c, 'dock', None) is None and c.OPType != 'annotateCOMP']


def _tidy(p):
    kids = _kids(p)
    boxes = sorted([b for b in p.children if b.OPType == 'annotateCOMP'], key=lambda b: -(b.nodeY + b.nodeHeight))
    taken, groups = set(), []
    for b in boxes:
        mine = [o for o in kids if o.path not in taken
                and b.nodeX <= o.nodeX + getattr(o, 'nodeWidth', 130) / 2 <= b.nodeX + b.nodeWidth
                and b.nodeY <= o.nodeY + getattr(o, 'nodeHeight', 90) / 2 <= b.nodeY + b.nodeHeight]
        taken.update(o.path for o in mine)
        if mine:
            groups.append((b, mine))
    # Boxes keep the direction they were set out in: side by side when none shares a column with another,
    # otherwise stacked from the top, as `box` makes them. Beside a single box the rest goes to its right,
    # where the wires out of it lead.
    before = _extent(kids)[1] if kids else None
    spans = sorted((b.nodeX, b.nodeX + b.nodeWidth) for b, _ in groups)
    across = all(spans[n][1] <= spans[n + 1][0] for n in range(len(spans) - 1))
    x = y = 0
    for b, mine in sorted(groups, key=lambda g: g[0].nodeX if across else -(g[0].nodeY + g[0].nodeHeight)):
        _layout(mine, x, y)
        _fit_box(b, mine)
        _box_viewer(b)
        if across:
            x = b.nodeX + b.nodeWidth + 150
        else:
            y = b.nodeY - 260
    rest = [o for o in kids if o.path not in taken]
    if rest:
        _layout(rest, x, y)
    if kids:
        # Keep the top left corner where it was, so the network is still where its owner looks for it.
        all_, after = _extent(kids)
        dx, dy = before[0] - after[0], before[3] - after[3]
        for o, ox, oy in [(o, o.nodeX + dx, o.nodeY + dy) for o in all_ + [g[0] for g in groups]]:
            o.nodeX, o.nodeY = ox, oy
    _claim(kids)
    return len(kids)


@_undoable
def c_layout(path, deep=False, yes=False):
    """Arrange the OPs inside a COMP along the wiring, so that none overlap. OPs inside an annotation box
    stay in it: each box is arranged on its own and resized to fit, the boxes keep their order, and whatever
    is in no box goes after them. Chains keep their top-to-bottom order and the network keeps its top left
    corner. deep also arranges every COMP below this one.
    A COMP holding OPs that this bridge did not place is someone's arrangement: it is left alone unless yes
    is given. OPs it did place and someone moved since are arranged again, and named in the reply."""
    p = _o(path)
    if not p.isCOMP:
        raise Refused('%s is not a COMP' % p.path)
    todo = [p]
    if deep:
        todo += [c for c in p.findChildren() if c.isCOMP and c.OPType != 'annotateCOMP'
                 and not any(a.OPType == 'annotateCOMP' for a in _ancestors(c, p)) and c.children]
    if not yes:
        theirs = [(c, _strange(_kids(c)), len(_kids(c))) for c in todo]
        theirs = [t for t in theirs if t[1]]
        if theirs:
            raise Refused('\n'.join(
                ['%s: %d of %d OPs were not placed by td.py (%s%s)' % (
                    c.path, len(f), n, ' '.join(o.name for o in f[:5]), ' ...' if len(f) > 5 else '')
                 for c, f, n in theirs[:8]] +
                ['layout moves every OP in the COMP, so nothing was arranged. Add --yes if you were asked to '
                 'rearrange this network (one undo step). build and new already put what they add beside '
                 'what it is wired to']))
    moved = [o for c in todo for o in _foreign(_kids(c)) if o.id in _state.placed]
    n = sum(_tidy(c) for c in todo)
    return 'arranged %d OPs in %s%s' % (n, p.path, ' and %d COMPs below it' % (len(todo) - 1) if deep else '') + (
        '\nnote  %d had been moved by hand since td.py placed them and were arranged again: %s%s. undo puts them back' % (
            len(moved), ' '.join(o.name for o in moved[:8]), ' ...' if len(moved) > 8 else '') if moved and not yes else '')


def _overlaps(p):
    """Pairs of OPs inside p whose nodes cover each other in the network editor."""
    kids = [c for c in p.children if c.OPType != 'annotateCOMP' and not _folded(c)]
    boxes = [(c, c.nodeX, c.nodeY, c.nodeX + getattr(c, 'nodeWidth', 130), c.nodeY + getattr(c, 'nodeHeight', 90)) for c in kids]
    out = []
    for i, (a, ax0, ay0, ax1, ay1) in enumerate(boxes):
        for b, bx0, by0, bx1, by1 in boxes[i + 1:]:
            if ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1:
                out.append((a.name, b.name))
    return out


def c_overlaps(path='/', deep=True):
    """OPs that lie on top of each other in the network editor, and wires that run right to left, in this
    COMP and (deep) every COMP below."""
    p = _o(path)
    todo = [p] + ([c for c in p.findChildren() if c.isCOMP and c.OPType != 'annotateCOMP' and c.children] if deep else [])
    lines, total, back = [], 0, []
    for c in todo:
        hits = _overlaps(c)
        if hits:
            total += len(hits)
            lines.append('%s  %d: %s%s' % (c.path, len(hits), ', '.join('%s/%s' % h for h in hits[:6]), ' ...' if len(hits) > 6 else ''))
        # A wire out of a child COMP is measured from that COMP, not from the Out operator inside it.
        turned = ['%s -> %s' % (i.name, o.name) for o in c.children
                  for i in [i if i is None or _up(i) is c or _up(i) == c else _up(i) for i in o.inputs]
                  if i is not None and i.nodeX + getattr(i, 'nodeWidth', 130) > o.nodeX]
        if turned:
            back.append('%s  %d wires run right to left: %s%s' % (c.path, len(turned), ', '.join(turned[:6]), ' ...' if len(turned) > 6 else ''))
    head = ('%d overlapping pairs. `td.py layout COMP` arranges one COMP' % total) if lines else \
        'no overlapping OPs in %d COMPs' % len(todo)
    return '\n'.join([head] + lines + back)


def _up(o):
    p = getattr(o, 'parent', None)
    return p() if callable(p) else p


def _ancestors(o, stop):
    out = []
    o = _up(o)
    while o is not None and o.path != stop.path and o.path != '/':
        out.append(o)
        o = _up(o)
    return out


@_undoable
def c_rename(path, name):
    """Rename an OP. Shader parameters that pointed at a renamed DAT are pointed at the new name."""
    o = _o(path)
    users = _shader_users(o) if getattr(o, 'isDAT', False) else []
    old = o.name
    o.name = name
    for u in users:
        for pn in _SHADER_PARS:
            p = getattr(u.par, pn, None)
            if p is not None and str(p.val) in (old, './' + old):
                p.val = o.name
    return o.path


@_undoable
def c_copy(src, parent, name=None):
    """Copy an OP into another COMP."""
    p = _o(parent)
    o = p.copy(_o(src), name=name) if name else p.copy(_o(src))
    _beside(p, [o])
    _claim([o])
    return '%s %s' % (o.path, o.OPType)


def _no_input(o, index):
    n = len(o.inputConnectors)
    return '%s has %d input%s, so there is no [%s]%s' % (
        o.path, n, '' if n == 1 else 's', index,
        '. For more than three, use a GLSL Multi TOP (glslmultiTOP)' if o.OPType == 'glslTOP' else '')


@_undoable
def c_wire(src, dst, index=0, out=0):
    """Wire an output of src to an input of dst."""
    a, b = _o(src), _o(dst)
    if index >= len(b.inputConnectors):
        raise Refused(_no_input(b, index))
    b.inputConnectors[index].connect(a.outputConnectors[out])
    return '%s -> %s[%d]' % (a.path, b.path, index) + _trouble([b])


@_undoable
def c_unwire(dst, index=0):
    """Disconnect an input of dst."""
    b = _o(dst)
    b.inputConnectors[index].disconnect()
    return 'disconnected %s[%d]' % (b.path, index)


_SHADER_PARS = ('pixeldat', 'vertexdat', 'computedat', 'predat')


def _shader_users(dat):
    """OPs next to a DAT that compile it as a shader."""
    parent = _o(dat.path.rsplit('/', 1)[0] or '/')
    users = []
    for s in parent.children:
        for name in _SHADER_PARS:
            p = getattr(s.par, name, None)
            v = p.eval() if p is not None else None
            if v is not None and (v is dat or getattr(v, 'path', None) == dat.path or v == dat.name):
                users.append(s)
                break
    return users


def _compile_log(o):
    """Compile messages of a GLSL OP, read through a short-lived Info DAT."""
    try:
        parent = _o(o.path.rsplit('/', 1)[0] or '/')
        o.cook(force=True)
        info = parent.create(infoDAT)
        info.par.op.val = o.path
        info.cook(force=True)
        lines = [ln.strip() for ln in info.text.splitlines() if 'ERROR' in ln or 'WARNING' in ln]
        info.destroy()
        return lines
    except Exception:
        return []


@_undoable
def c_write(path, text):
    """Replace the contents of a DAT. A DAT used as a shader is marked as GLSL, docked to the OP that
    compiles it, and compiled at once: compile errors come back in the reply."""
    o = _need(_o(path), 'DAT')
    o.text = text
    out = ['%s %d lines' % (o.path, len(text.splitlines()))]
    users = _shader_users(o)
    if users:
        try:
            o.par.language.val = 'glsl'
            if getattr(o, 'dock', None) is None:
                o.dock = users[0]
        except Exception:
            pass
        for u in users:
            log = _compile_log(u)
            out.append('%s: %s' % (u.name, 'compiled' if not log else 'COMPILE FAILED'))
            out.extend(log[:12])
    return '\n'.join(out)


@_undoable
def c_box(comp, title, *names, **kw):
    """Put a titled box around some OPs of a COMP, after arranging them along their wiring.
    Boxes stack downward in the order they are made, one per stage of the network. body='text' adds a note.
    OPs that someone else placed are not moved: the box is drawn around them where they are."""
    c = _o(comp)
    if not c.isCOMP:
        raise Refused('%s is not a COMP' % c.path)
    if not names:
        raise Refused('name the OPs to put in the box')
    ops = []
    for n in names:
        ops.extend(_os(c.path.rstrip('/') + '/' + n))
    boxes = [b for b in c.children if b.OPType == 'annotateCOMP']
    if not _foreign(ops):
        top = min([b.nodeY for b in boxes] or [200]) - 200
        _layout(ops, 0, top - 60)
        # Below the boxes there may be OPs that are in no box: go to the nearest height that is clear of them.
        _settle(c, ops, 0, _extent(ops)[1][3])
        _claim(ops)
    box = c.create(annotateCOMP)
    _fit_box(box, ops)
    _box_viewer(box)
    box.par.Titletext.val = str(title)
    try:
        # A freshly made Annotate COMP can point its viewer at a path that does not exist; aim it at its own panel.
        box.par.opviewer.val = './annotation'
        box.par.reinitextensions.pulse()
    except Exception:
        pass
    if kw.get('body'):
        box.par.Bodytext.val = str(kw['body'])
    return 'boxed %d OPs as "%s"' % (len(names), title)


@_undoable
def c_move(path, x, y):
    """Move an OP in the network."""
    o = _o(path)
    o.nodeX, o.nodeY = int(x), int(y)
    _claim([o])
    return '%s at %d %d' % (o.path, o.nodeX, o.nodeY)


@_undoable
def c_rm(path, yes=False):
    """Delete OPs. The last name may use * ?. Without yes, only reports how many would be deleted."""
    found = [(o, o.path, o.OPType, len(o.findChildren()) if o.isCOMP else 0) for o in _os(path)]
    total = sum(n for _, _, _, n in found)
    if len(found) == 1:
        o, p, kind, n = found[0]
        if not yes:
            return 'would delete %s %s and %d children. add --yes' % (p, kind, n)
        o.destroy()
        return 'deleted %s (+%d children)' % (p, n)
    if not yes:
        return '\n'.join(['would delete %d OPs and %d children. add --yes' % (len(found), total)] +
                         ['%s %s%s' % (p, kind, ' +%d' % n if n else '') for _, p, kind, n in found])
    for o, _, _, _ in found:
        # Deleting an OP takes the OPs docked to it along, so a later match may already be gone.
        if getattr(o, 'valid', True):
            o.destroy()
    return 'deleted %d OPs (+%d children): %s' % (len(found), total, ' '.join(p.rsplit('/', 1)[1] for _, p, _, _ in found))


_LOADER = '/local/touchdesigner_bridge'


@_undoable
def c_install(text):
    """Put the loader Execute DAT in the project. Once saved, just opening the project connects."""
    o = op(_LOADER) or _create(_o('/local'), 'executeDAT', _LOADER.rsplit('/', 1)[1])
    o.text = text
    o.par.start = True
    o.par.active = True
    return 'installed %s. save the project to keep it' % o.path


@_undoable
def c_uninstall():
    """Remove the loader Execute DAT."""
    o = op(_LOADER)
    if o is None:
        return 'not installed'
    o.destroy()
    return 'removed %s. save the project to keep it' % _LOADER


def c_undo():
    """Undo the last change."""
    ui.undo.undo()
    return 'undone'


def c_stop():
    """Stop the bridge."""
    _state.gen += 1
    try:
        os.remove(os.path.join(_out, 'alive.json'))
    except OSError:
        pass
    return 'stopped'


_cmds = {k[2:]: v for k, v in list(globals().items()) if k.startswith('c_') and callable(v)}
_base = dict(globals())


# ---- Receiving and running requests ----

def _write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, ensure_ascii=False, default=repr)
    os.replace(tmp, path)


def _reply(rid, t0, buf, result=None, error=None):
    _write_json(os.path.join(_out, rid + '.json'), {
        'ok': error is None, 'result': result, 'error': error,
        'stdout': buf.getvalue(), 'ms': (time.perf_counter() - t0) * 1000.0,
    })


def _advance(job):
    """Advance a generator by one frame. True when it has finished."""
    rid, t0, buf, gen = job
    try:
        with contextlib.redirect_stdout(buf):
            next(gen)
        return False
    except StopIteration as e:
        _reply(rid, t0, buf, result=e.value)
    except Refused as e:
        _reply(rid, t0, buf, error=str(e))
    except Exception:
        _reply(rid, t0, buf, error=traceback.format_exc(limit=4))
    return True


def _start(name):
    path = os.path.join(_in, name)
    with open(path, 'r', encoding='utf-8') as fp:
        src = fp.read()
    os.remove(path)
    rid, ext = os.path.splitext(name)
    buf = io.StringIO()
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(buf):
            if ext == '.json':
                req = json.loads(src)
                fn = _cmds.get(req['cmd'])
                # --when and --wait belong to the bridge, not to the command. wait is taken only next to when,
                # so a parameter that happens to be called wait can still be set.
                kw = req.get('kw', {})
                when = kw.pop('when', None)
                wait = kw.pop('wait', 60) if when is not None else 60
                if req['cmd'] == 'py':
                    # py with options (td.py py --no-arrange) comes as JSON; plain py comes as a .py file.
                    if when is not None:
                        raise Refused('py does not take --when. Put td.py wait --when EXPR before it')
                    result = _run_script((req.get('args') or [''])[0], rid + '.py', dict(_base),
                                         arrange=kw.get('arrange', True) is not False)
                elif fn is None:
                    raise Refused('unknown command: %s. commands: %s' % (req['cmd'], ' '.join(sorted(_cmds))))
                else:
                    try:
                        inspect.signature(fn).bind(*req.get('args', []), **kw)
                    except TypeError as e:
                        raise Refused('%s: %s. usage: %s%s  %s' % (
                            req['cmd'], e, req['cmd'], inspect.signature(fn), (fn.__doc__ or '').strip()))
                    if when is None:
                        result = fn(*req.get('args', []), **kw)
                    else:
                        if isinstance(when, bool) or isinstance(wait, bool) or not isinstance(wait, (int, float)):
                            raise Refused('when takes a Python expression and wait a number of seconds: '
                                          '--when "absTime.seconds % 38 > 9" --wait 60')
                        result = _when(str(when), float(wait), fn, req.get('args', []), kw)
            else:
                ns = dict(_base)
                result = _run_script(src, name, ns)
        if inspect.isgenerator(result):
            _pending.append((rid, t0, buf, result))
        else:
            _reply(rid, t0, buf, result=result)
    except (Refused, ScriptFailed) as e:
        _reply(rid, t0, buf, error=str(e))
    except Exception:
        _reply(rid, t0, buf, error=traceback.format_exc(limit=4))


def _arrange_made(before):
    """After a py script: the OPs it made, which create() leaves on one spot, are arranged as build arranges
    what it makes. A COMP that holds only what the script made is laid out along its wiring; otherwise the new
    OPs go beside what they are wired to and nothing that was there moves. OPs the script made in a COMP where
    none of them covers another were placed by the script and stay where they are. Returns what to say."""
    made = [o for o in op('/').findChildren() if o.id not in before]
    by = {}
    for o in made:
        if getattr(o, 'dock', None) is None and o.OPType != 'annotateCOMP':
            p = _up(o)
            by.setdefault(p.path, (p, []))[1].append(o)
    out = []
    for p, ops in by.values():
        names = set(o.name for o in ops)
        if [h for h in _overlaps(p) if h[0] in names or h[1] in names]:
            was = dict((c.path, (c.nodeX, c.nodeY)) for c in p.children)
            if len(_kids(p)) == len(ops):
                _layout(ops)
                said = ''
            else:
                said = _beside(p, ops) + _backward(ops)
            moved = [(c, was[c.path]) for c in p.children if c.path in was and was[c.path] != (c.nodeX, c.nodeY)]
            out.append('note  %d OPs the script made in %s lay on top of one another or of others and were arranged '
                       'along the wiring%s. To keep the places a script gives, run it with py --no-arrange, or set '
                       'arrange = False in it' % (len(ops), p.path, said))
            out.extend('  moved %s  %d,%d -> %d,%d' % (c.name, x, y, c.nodeX, c.nodeY) for c, (x, y) in moved[:20])
            if len(moved) > 20:
                out.append('  ... and %d more' % (len(moved) - 20))
        _claim(ops)
    return '\n'.join(out)


class ScriptFailed(Exception):
    """A py script raised. Holds the traceback from the script's own first line on."""


def _script_trace(src, name):
    """The traceback of the exception being handled, without the bridge's own frames and with the text of the
    script's lines, which Python cannot show by itself because the script is not a file it can read."""
    kind, e, tb = sys.exc_info()
    if isinstance(e, SyntaxError):
        return ''.join(traceback.format_exception_only(kind, e))
    while tb is not None and tb.tb_frame.f_code.co_filename != name:
        tb = tb.tb_next
    lines = src.splitlines()
    linecache.cache[name] = (len(src), None, [ln + '\n' for ln in lines], name)
    try:
        text = ''.join(traceback.format_exception(kind, e, tb or sys.exc_info()[2], limit=8))
    finally:
        linecache.cache.pop(name, None)
    at = lines[tb.tb_lineno - 1] if tb is not None and 0 < tb.tb_lineno <= len(lines) else ''
    if isinstance(e, IndexError) and 'inputConnectors' in at:
        text += ('note  the OP has fewer inputs than that. A GLSL TOP has three; a GLSL Multi TOP (glslmultiTOP) '
                 'takes more\n')
    return text


def _run_script(src, name, ns, arrange=True):
    """Run a script as one undo step. If it raises part-way, what it had already changed is undone,
    so a failed script leaves the project as it was. Only steps this script added to the undo history are
    undone: some operations close the undo block early, and then a plain undo would take back earlier work.
    arrange=False, or arrange = False set by the script, leaves the OPs it made where it put them."""
    # The step gets a name of its own, to be found by. The length of the history does not tell: in a
    # long session it stopped growing (at 50 steps) while new steps still came in at the front.
    step = 'touchdesigner-bridge py %s' % os.path.splitext(name)[0]
    try:
        undo = ui.undo
        undo.undoStack
    except (NameError, AttributeError):
        undo = None
    if undo is not None:
        undo.startBlock(step)
    # Only a script that may make OPs pays for listing the project before and after.
    makes = re.search(r'\.(create|copy|copyOPs)\s*\(', src)
    ids = set(o.id for o in op('/').findChildren()) if makes else None
    try:
        exec(compile(src, name, 'exec'), ns)
        if makes and arrange and ns.get('arrange', True) is not False:
            try:
                said = _arrange_made(ids)
            except Exception:
                said = 'note  the OPs the script made could not be arranged: ' + traceback.format_exc(limit=1).strip().splitlines()[-1]
            if said:
                print(said)
    except Exception:
        if undo is not None:
            try:
                try:
                    undo.endBlock()
                except Exception:
                    pass
                stack = list(undo.undoStack)        # newest first
                added = stack.index(step) + 1 if step in stack else 0
                for _ in range(added):
                    undo.undo()
                print('script failed: its changes to OPs and parameters were undone. Files, Python state and what '
                      'callbacks did are not covered' if added else
                      'script failed: it had changed nothing that TD can undo. Files, Python state and what callbacks did '
                      'are not covered')
            except Exception:
                print('script failed, and its changes could NOT be undone: check the project')
        raise ScriptFailed(_script_trace(src, name))
    if undo is not None:
        try:
            undo.endBlock()
        except Exception:
            pass
    return ns.get('result')


def _tick():
    if _state.gen != _gen:
        return
    try:
        if _pending:
            _pending[:] = [j for j in _pending if not _advance(j)]
        names = sorted(n for n in os.listdir(_in) if n.endswith(('.json', '.py')))
        for name in names:
            _start(name)
        _ticks[0] += 1
        if _ticks[0] % _HEARTBEAT_FRAMES == 1:
            _write_json(os.path.join(_out, 'alive.json'), {
                'time': time.time(), 'frame': absTime.frame, 'toe': project.name, 'build': app.build,
                'pid': os.getpid(), 'bin': getattr(app, 'binFolder', ''), 'loaded': _loaded,
                'file': _file, 'sha1': _sha1,
                'folder': getattr(project, 'folder', ''),
            })
    except Exception:
        print('touchdesigner-bridge:', traceback.format_exc())
    if _state.gen == _gen:
        _again()


def _again():
    # The string form of run works on old builds too. Builds that do not know delayRef are called without it.
    try:
        run("args[0]()", _tick, delayFrames=1, delayRef=op.TDResources)
    except TypeError:
        run("args[0]()", _tick, delayFrames=1)


print('touchdesigner-bridge: watching', _in)
_tick()
