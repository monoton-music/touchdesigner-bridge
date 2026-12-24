import hashlib
import json
import os
import sys
import subprocess
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

os.environ['TOUCHDESIGNER_BRIDGE_UPDATE'] = '0'   # the tests must not pull this checkout
import fake_td  # noqa: E402
import td  # noqa: E402


def build_world():
    w = fake_td.World()
    p = fake_td.OP('project1', 'containerCOMP', 'COMP', w.root)
    noise = fake_td.OP('noise1', 'noiseTOP', 'TOP', p, cooks_every_frame=True, cpuCookTime=0.5, gpuCookTime=2.0)
    noise.addPar('resolutionw', 1920, default=256)
    noise.addPar('seed', 1, style='Int')
    noise.addPar('type', 'sparse', label='Type', style='Menu', menuNames=['sparse', 'hermite', 'random'], page='Noise')
    noise.addPar('reset', 0, label='Reset', style='Pulse')
    noise.gpuMemory = 8e6
    noise.pixel = (0.25, 0.5, 1.0, 1.0)
    noise.addPar('tx', 0.25, default=0, expr='absTime.seconds')
    slow = fake_td.OP('script1', 'scriptCHOP', 'CHOP', p, cooks_every_frame=True, cpuCookTime=8.0)
    slow._chans = [fake_td.Chan('a', [0.5]), fake_td.Chan('b', [2])]
    slow._warnings = 'script1: slow thing'
    idle = fake_td.OP('null1', 'nullTOP', 'TOP', p, cpuCookTime=99.0)
    idle.inputs = [noise]
    noise.outputs = [idle]
    code = fake_td.OP('text1', 'textDAT', 'DAT', p)
    code.text = 'import os\nprint("hello")\nvalue = 3\n'
    inner = fake_td.OP('fx', 'baseCOMP', 'COMP', p, allowCooking=False, cooks_every_frame=True, childrenCPUCookTime=3.0)
    bad = fake_td.OP('glsl1', 'glslTOP', 'TOP', inner, bypass=True)
    bad._errors = 'glsl1: compile failed'
    return w


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, 'q')
        os.environ['TOUCHDESIGNER_BRIDGE_DIR'] = self.dir
        self.w = build_world()
        self.load()
        self.stop = False
        self.thread = threading.Thread(target=self.pump, daemon=True)
        self.thread.start()

    def load(self):
        with open(os.path.join(ROOT, 'touchdesigner_bridge.py'), encoding='utf-8') as fp:
            self.ns = dict(self.w.globals)      # the bridge's own names, for tests that replace one of them
            exec(compile(fp.read(), 'touchdesigner_bridge.py', 'exec'), self.ns)

    def pump(self):
        while not self.stop:
            self.w.step()
            time.sleep(0.001)

    def tearDown(self):
        self.stop = True
        self.thread.join()
        self.tmp.cleanup()

    def qdir(self):
        d, why = td.pick(self.dir)
        self.assertIsNotNone(d, why)
        return d

    def cmd(self, name, *args, **kw):
        out = td.send(self.qdir(), '.json', json.dumps({'cmd': name, 'args': list(args), 'kw': kw}), 5)
        self.assertIsNotNone(out, 'timeout')
        return out

    def ok(self, name, *args, **kw):
        out = self.cmd(name, *args, **kw)
        self.assertTrue(out['ok'], out['error'])
        return out['result']

    def test_loop_survives_paused_timeline(self):
        # With the default delayRef (root), delays do not advance while the timeline is paused.
        self.assertTrue(self.w.run_calls)
        for c in self.w.run_calls:
            self.assertIs(c['delayRef'], self.w.tdresources)
            self.assertEqual(c['delayFrames'], 1)

    def test_ls(self):
        r = self.ok('ls', '/project1')
        self.assertIn('noise1 noiseTOP', r)
        self.assertIn('fx baseCOMP [1] X', r)
        self.assertNotIn('glsl1', r)
        self.assertIn('fx/glsl1 glslTOP B', self.ok('ls', '/project1', depth=2))
        self.assertEqual(self.ok('ls', '/project1', type='*CHOP'), 'script1 scriptCHOP')

    def test_ls_limit(self):
        r = self.ok('ls', '/project1', limit=2)
        self.assertEqual(len(r.splitlines()), 3)
        self.assertIn('+3 more', r)

    def test_par_shows_only_non_default(self):
        r = self.ok('par', '/project1/noise1')
        self.assertIn('resolutionw=1920', r)
        self.assertIn('tx=0.25  expr: absTime.seconds', r)
        self.assertNotIn('seed', r)
        self.assertIn('seed=1', self.ok('par', '/project1/noise1', all=True))

    def test_set(self):
        self.assertEqual(self.ok('set', '/project1/noise1', seed=7), 'seed=7')
        self.assertIn('seed=7', self.ok('par', '/project1/noise1'))
        self.ok('set', '/project1/noise1', seed='=me.digits')
        self.assertIn('expr: me.digits', self.ok('par', '/project1/noise1'))
        self.assertFalse(self.cmd('set', '/project1/noise1', nope=1)['ok'])

    def test_err(self):
        r = self.ok('err', '/')
        self.assertIn('E glsl1: compile failed', r)
        self.assertIn('W script1: slow thing', r)
        self.assertEqual(self.ok('err', '/project1/null1'), 'no errors, no warnings')

    def test_err_names_a_perform_window_that_is_not_there(self):
        proj = self.w.globals['project']
        proj.performWindowPath = '/perform'
        self.assertIn('Perform mode shows /perform, which does not exist', self.ok('err', '/project1'))
        # Deeper COMPs are not asked about it, and a project without the setting says nothing.
        self.assertNotIn('Perform', self.ok('err', '/project1/null1'))
        del proj.performWindowPath
        self.assertNotIn('Perform', self.ok('err', '/project1'))

    def test_err_names_a_glsl_top_with_more_than_three_inputs(self):
        p = self.w.globals['op']('/project1')
        g = fake_td.OP('look', 'glslTOP', 'TOP', p)
        g.inputConnectors = [fake_td.Connector(g) for _ in range(4)]
        srcs = [fake_td.OP('src%d' % i, 'noiseTOP', 'TOP', p) for i in range(4)]
        for i, s in enumerate(srcs):
            g.inputConnectors[i].connect(s.outputConnectors[0])
        self.assertIn('look has 4 inputs, but a GLSL TOP reads only three', self.ok('err', '/project1'))

    def test_err_names_channels_that_are_not_finite(self):
        s = self.w.globals['op']('/project1/script1')
        s._chans = [fake_td.Chan('ok', [1.0]), fake_td.Chan('hit', [0.0, float('inf')])]
        self.ok('info', frames=2)       # so that it has cooked just now
        self.assertIn('script1: channels are not finite (NaN or infinite): hit.', self.ok('err', '/project1'))

    def test_nan_finds_where_values_start(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        op = self.w.globals['op']
        noise, null = op('/project1/noise1'), op('/project1/null1')
        good = np.zeros((4, 4, 4), dtype='float32')
        broken = good.copy()
        broken[0, 0, 1] = np.nan
        for k, a in ((noise, good), (null, good)):
            k.pixelFormat = '32-bit float (RGBA)'
            k.numpyArray = lambda a=a: a
        self.ok('info', frames=2)
        out = self.ok('nan', '/project1')
        self.assertTrue(out.startswith('nothing found. read 1 float TOPs, 1 CHOPs'), out)
        self.assertIn('not cooking were left out', out)
        op('/project1/fx/glsl1').pixelFormat = '8-bit fixed (RGBA)'
        self.assertIn('read 2 float TOPs', self.ok('nan', '/project1', all=True))
        # null1 takes what noise1 makes
        noise.numpyArray = null.numpyArray = lambda: broken
        rows = self.ok('nan', '/project1/null1').splitlines()
        self.assertTrue(rows[2].startswith('/project1/noise1 noiseTOP  1 of 16 pixels'), rows)
        self.assertEqual(rows[3], 'and reach:')
        self.assertTrue(rows[4].startswith('/project1/null1'), rows)
        # a value read through an expression is followed to the channel it comes from; one bad expression
        # beside it does not end the search
        noise.numpyArray = null.numpyArray = lambda: good
        chop = op('/project1/script1')
        chop._chans = [fake_td.Chan('hit', [float('inf')])]
        null.addPar('ty', float('inf'), default=0, expr="op('/project1/script1')['hit']")
        rows = self.ok('nan', '/project1/null1').splitlines()
        self.assertTrue(rows[2].startswith('/project1/script1 '), rows)
        self.assertTrue(rows[4].startswith("/project1/null1 nullTOP  parameters are not finite: ty = op("), rows)
        del null._pars['ty']
        noise.numpyArray = lambda: None     # nothing came back: said, not taken for clean
        self.assertIn('could not read /project1/noise1', self.ok('nan', '/project1/null1'))
        noise.numpyArray = null.numpyArray = lambda: broken
        # an 8-bit format cannot hold such a value, so it is not read back
        noise.pixelFormat = null.pixelFormat = '8-bit fixed (RGBA)'
        self.assertIn('nothing found. read 0 float TOPs', self.ok('nan', '/project1/null1'))
        # fed by one another: no start, but a loop
        noise.pixelFormat = null.pixelFormat = '16-bit float (RGBA)'
        noise.inputs = [null]
        self.assertIn('a loop keeps the values', self.ok('nan', '/project1/null1'))
        noise.inputs = []

    def test_fps_is_three_lines(self):
        rows = self.ok('fps', '/', frames=5).splitlines()
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0].startswith('target 60 fps'))
        self.assertTrue(rows[1].startswith('gpu '), rows)
        if hasattr(self.w.globals['op']('/project1/noise1'), 'gpuCookTime'):
            self.assertEqual(rows[1], 'gpu 2.00 ms/frame: /project1/noise1 2.00')
        self.assertTrue(rows[2].startswith('cpu 8.50 ms/frame: /project1/script1 8.00'), rows)
        self.assertNotIn('null1', '\n'.join(rows))

    def test_a_cook_is_counted_once(self):
        o = types.SimpleNamespace(id=1, path='/x', cookAbsFrame=self.w.absTime.frame, cpuCookTime=5.0, gpuCookTime=0.0)
        self.ns['absTime'] = types.SimpleNamespace(frame=o.cookAbsFrame)
        gen = self.ns['_cook_times']([o], 4)
        acc = None
        try:
            while True:
                next(gen)
                self.ns['absTime'].frame += 1
        except StopIteration as e:
            acc = e.value
        self.assertEqual(acc['/x'][1:3], [1, 5.0])

    def test_err_groups_repeated_messages(self):
        p = self.w.globals['op']('/project1')
        for i in range(3):
            k = fake_td.OP('knob%d' % i, 'glslTOP', 'TOP', p)
            k._warnings = "/project1/knob%d:Warning: Uniform 'rot' is not assigned. (/project1/knob%d)" % (i, i)
        self.assertIn("W x3 Uniform 'rot' is not assigned.  @ /project1/knob0", self.ok('err', '/'))

    def test_mem(self):
        r = self.ok('mem', '/').splitlines()
        self.assertEqual(r[0], 'total gpu 8 MB cpu 0 MB in 1 ops')
        self.assertEqual(r[2], '8.0 0.0 /project1/noise1 noiseTOP')

    def test_parinfo(self):
        r = self.ok('parinfo', '/project1/noise1')
        self.assertIn('type "Type" Menu @Noise menu: sparse|hermite|random default=sparse', r)
        self.assertIn('seed "Seed" Int @Common 0..1 default=1', r)

    def test_types(self):
        self.assertEqual(self.ok('types', 'noise*'), 'noiseCHOP noiseTOP')

    def test_doc(self):
        folder = os.path.join(self.tmp.name, 'Learn', 'OfflineHelp', 'https.docs.derivative.ca')
        os.makedirs(folder)
        with open(os.path.join(folder, 'Noise_TOP.htm'), 'w', encoding='utf-8') as fp:
            fp.write('<html><div id="mw-content-text"><p>Makes noise.</p><p>Seed <b>seed</b> &amp; more</p></div>'
                     '<div class="printfooter">x</div></html>')
        self.w.globals['app'].samplesFolder = self.tmp.name
        self.load()
        self.assertEqual(self.ok('doc', 'noiseTOP', grep='seed'), '2: Seed seed & more')
        self.assertIn('near: Noise_TOP', self.ok('doc', 'noise'))

    def test_pix_and_geo(self):
        self.assertEqual(self.ok('pix', '/project1/noise1'), '1280x720 uv 0.5 0.5 rgba 0.25 0.5 1 1')
        self.assertEqual(self.cmd('geo', '/project1/noise1')['error'], '/project1/noise1 is a noiseTOP, not a SOP or POP')

    def test_new_wire_write_rm_are_undo_steps(self):
        self.assertEqual(self.ok('new', '/project1', 'levelTOP', 'lv', x=100, y=-50), '/project1/lv levelTOP')
        self.assertEqual(self.ok('new', '/project1', 'noiseTOP'), '/project1/noise2 noiseTOP')
        self.assertEqual(self.ok('wire', '/project1/noise1', '/project1/lv'), '/project1/noise1 -> /project1/lv[0]')
        self.assertEqual(self.ok('conn', '/project1/lv'), 'in: /project1/noise1\nout: -')
        self.ok('wire', '/project1/noise2', '/project1/lv')
        self.assertEqual(self.ok('conn', '/project1/lv'), 'in: /project1/noise2\nout: -')
        self.ok('unwire', '/project1/lv')
        self.assertEqual(self.ok('conn', '/project1/lv'), 'in: -\nout: -')
        self.assertEqual(self.ok('write', '/project1/text1', text='a\nb'), '/project1/text1 2 lines')
        self.assertEqual(self.cmd('write', '/project1/lv', text='x')['error'], '/project1/lv is a levelTOP, not a DAT')
        self.assertEqual(self.cmd('chop', '/project1/lv')['error'], '/project1/lv is a levelTOP, not a CHOP')
        self.assertEqual(self.ok('move', '/project1/lv', 10, 20), '/project1/lv at 10 20')
        self.assertEqual(self.ok('copy', '/project1/noise1', '/project1/fx', 'n'), '/project1/fx/n noiseTOP')
        self.assertIn('would delete /project1/fx baseCOMP and 2 children', self.ok('rm', '/project1/fx'))
        self.assertIn('fx baseCOMP', self.ok('ls', '/project1'))
        self.assertEqual(self.ok('rm', '/project1/fx', yes=True), 'deleted /project1/fx (+2 children)')
        self.assertNotIn('fx baseCOMP', self.ok('ls', '/project1'))
        # A pattern deletes every match, and a command that takes one OP refuses a pattern.
        self.ok('new', '/project1', 'nullTOP', 'tmp1')
        self.ok('new', '/project1', 'baseCOMP', 'tmp2')
        self.ok('copy', '/project1/noise1', '/project1/tmp2', 'n')
        said = self.ok('rm', '/project1/tmp*')
        self.assertTrue(said.startswith('would delete 2 OPs and '), said)
        self.assertIn('/project1/tmp1 nullTOP', said)
        self.assertIn('tmp1 nullTOP', self.ok('ls', '/project1'))
        self.assertTrue(self.ok('rm', '/project1/tmp*', yes=True).startswith('deleted 2 OPs (+'))
        self.assertNotIn('tmp', self.ok('ls', '/project1'))
        self.assertEqual(self.cmd('rm', '/project1/tmp*', yes=True)['error'], 'nothing matches /project1/tmp*')
        self.assertIn('is a pattern, and this command takes one OP', self.cmd('op', '/project1/noise*')['error'])
        blocks = [b for b in self.w.undo_blocks if b != 'end']
        self.assertEqual(blocks[0], 'touchdesigner-bridge new')
        self.assertEqual(self.w.undo_blocks.count('end'), len(blocks))
        self.assertFalse(self.cmd('new', '/project1', 'nopeTOP')['ok'])
        self.assertEqual(self.w.undo_blocks.count('end'), len(blocks) + 1)  # the block is closed even on failure

    def test_flag_pulse_undo(self):
        self.assertEqual(self.ok('flag', '/project1/noise1', bypass=1), '1 op(s): bypass=1')
        self.assertIn('noise1 noiseTOP B', self.ok('ls', '/project1'))
        self.assertFalse(self.cmd('flag', '/project1/noise1', nope=1)['ok'])
        self.assertEqual(self.ok('pulse', '/project1/noise1', 'reset'), 'pulsed reset')
        self.assertEqual(self.ok('undo'), 'undone')
        self.assertEqual(self.w.undone, 1)

    def test_find_text_chop_conn(self):
        self.assertEqual(self.ok('find', '/', type='glsl*'), '/project1/fx/glsl1 glslTOP')
        self.assertEqual(self.ok('find', '/', text='hello'), '/project1/text1 textDAT')
        self.assertEqual(self.ok('text', '/project1/text1', grep='value'), '3: value = 3')
        self.assertIn('a=0.5\nb=2', self.ok('chop', '/project1/script1'))
        self.assertEqual(self.ok('conn', '/project1/noise1'), 'in: -\nout: /project1/null1')

    def test_top_saves_image(self):
        r = self.ok('top', '/project1/noise1')
        self.assertTrue(r.startswith('1280x720 saved: '))
        self.assertTrue(r.endswith('project1_noise1.png'))

    def test_errors_say_how_to_fix_the_call(self):
        self.assertEqual(self.cmd('par', '/project1/noise')['error'],
                         'no such OP: /project1/noise. /project1 has: noise1')
        self.assertEqual(self.cmd('set', '/project1/noise1', sed=1)['error'],
                         'no such par: sed on /project1/noise1. near: seed reset (td.py parinfo /project1/noise1)')
        self.assertIn('unknown command: nope. commands: box build chop', self.cmd('nope')['error'])
        self.assertIn('usage: par(path', self.cmd('par')['error'])
        self.assertIn('near: noiseTOP noiseCHOP', self.cmd('new', '/project1', 'noisTOP')['error'])
        self.assertNotIn('Traceback', self.cmd('par', '/nope')['error'])

    def test_glob_paths(self):
        p = self.w.globals['op']('/project1')
        fake_td.OP('noise2', 'noiseTOP', 'TOP', p).addPar('seed', 1, style='Int')
        self.assertEqual(self.ok('set', '/project1/noise*', seed=9),
                         '/project1/noise1 seed=9\n/project1/noise2 seed=9')
        self.assertEqual(self.ok('par', '/project1/noise?', 'seed').count('seed=9'), 2)
        self.assertEqual(self.ok('flag', '/project1/noise*', bypass=1), '2 op(s): bypass=1')
        self.assertEqual(self.cmd('par', '/project1/zzz*')['error'], 'nothing matches /project1/zzz*')

    def test_op_summary_and_flow(self):
        r = self.ok('op', '/project1/noise1').splitlines()
        self.assertEqual(r[0], '/project1/noise1 noiseTOP at 0 0 1280x720')
        self.assertEqual(r[1:3], ['in: -', 'out: /project1/null1'])
        self.assertIn('resolutionw=1920', r)
        f = self.ok('flow', '/project1').splitlines()
        self.assertEqual(f[0], 'noise1 -> null1')
        self.assertEqual(f[-1], 'unwired: script1 text1 fx')

    def test_find_by_expression(self):
        self.assertEqual(self.ok('find', '/', expr='absTime'), '/project1/noise1 noiseTOP  tx')

    def test_build_makes_and_wires_in_one_step(self):
        spec = 'n noiseTOP seed=4\nlv levelTOP  # comment\nout nullTOP\nn -> lv\nlv -> out\nnoise1 -> out[1]\n'
        self.assertEqual(self.ok('build', '/project1', spec=spec), 'made 3: n lv out; wired 3')
        self.assertEqual(self.ok('conn', '/project1/out'), 'in: /project1/lv /project1/noise1\nout: -')
        self.assertIn('seed=4', self.ok('par', '/project1/n'))
        self.assertEqual([b for b in self.w.undo_blocks if b != 'end'], ['touchdesigner-bridge build'])
        self.assertIn('line 1: expected', self.cmd('build', '/project1', spec='oops')['error'])
        self.assertEqual(self.ok('rename', '/project1/out', 'final'), '/project1/final')

    def test_created_ops_show_their_viewer(self):
        self.ok('new', '/project1', 'nullTOP', 'v1')
        self.assertTrue(self.w.globals['op']('/project1/v1').viewer)

    def test_build_comment_note_and_knob(self):
        self.ok('new', '/', 'baseCOMP', 'k')
        self.ok('build', '/k', spec='n noiseTOP seed=2  # the source pattern\n')
        op = self.w.globals['op']
        self.assertEqual(op('/k/n').comment, 'the source pattern')
        self.ok('note', '/k/n', 'changed')
        self.assertEqual(op('/k/n').comment, 'changed')
        self.assertEqual(self.ok('knob', '/k', Seed='5@n.seed', Gain=0.25),
                         '/k [Controls] Seed=5 -> n.seed Gain=0.25')
        self.assertEqual(op('/k').par.Seed.val, 5.0)
        self.assertEqual(op('/k/n').par.seed.expr, 'parent().par.Seed')
        self.assertEqual([g.name for g in op('/k').customPages], ['Controls'])
        self.assertIn('bad name', self.cmd('knob', '/k', speed=1)['error'])
        self.assertIn('error', self.cmd('knob', '/k', Zed='1@n.nope'))

    def test_layout_follows_the_wiring(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        # A feedback loop (fb reads back from out) must not stop the layout.
        spec = 'a noiseTOP\nfb nullTOP\nmix levelTOP\nout nullTOP\nnote textDAT\na -> mix\nfb -> mix[1]\nmix -> out\nout -> fb\n'
        self.ok('build', '/c', spec=spec)
        at = dict((n, (self.w.globals['op']('/c/' + n).nodeX, self.w.globals['op']('/c/' + n).nodeY))
                  for n in ('a', 'fb', 'mix', 'out', 'note'))
        self.assertLess(at['a'][0], at['mix'][0])
        self.assertLess(at['mix'][0], at['out'][0])
        self.assertEqual(len(set(at.values())), 5)
        # the unwired DAT goes to the right of the wired part, not underneath it
        self.assertGreater(at['note'][0], max(at[n][0] for n in ('a', 'fb', 'mix', 'out')))
        self.assertEqual(self.ok('layout', '/c'), 'arranged 5 OPs in /c')

    def test_write_treats_a_shader_as_a_shader(self):
        self.ok('new', '/', 'glslTOP', 'look')
        self.ok('new', '/', 'textDAT', 'look_px')
        self.ok('new', '/', 'textDAT', 'notes')
        op = self.w.globals['op']
        self.ok('set', '/look', pixeldat='look_px')
        self.assertEqual(self.ok('write', '/look_px', 'void main(){}'), '/look_px 1 lines\nlook: compiled')
        self.assertEqual(op('/look_px').par.language.val, 'glsl')
        self.assertIs(op('/look_px').dock, op('/look'))
        op('/look').compile_log = "Pixel Shader Compile Results:\nERROR: /look_px:1: 'oops' : undeclared identifier\n"
        out = self.ok('write', '/look_px', 'void main(){ oops }')
        self.assertIn('look: COMPILE FAILED', out)
        self.assertIn("'oops' : undeclared identifier", out)
        # The temporary Info DAT is gone, and a plain DAT is left alone.
        self.assertEqual(sorted(c.name for c in self.w.root.children), ['look', 'look_px', 'notes', 'project1'])
        self.assertEqual(self.ok('write', '/notes', 'hello'), '/notes 1 lines')
        self.assertEqual(op('/notes').par.language.val, 'input')

    def test_rename_keeps_the_shader_reference(self):
        self.ok('new', '/', 'glslTOP', 'look')
        self.ok('new', '/', 'textDAT', 'old_px')
        self.ok('set', '/look', pixeldat='old_px')
        self.ok('rename', '/old_px', 'look_px')
        self.assertEqual(self.w.globals['op']('/look').par.pixeldat.val, 'look_px')

    def test_frame_boxes_a_stage(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\nd nullTOP\na -> b\nc -> d\n')
        op = self.w.globals['op']
        self.assertEqual(self.ok('box', '/c', 'Source', 'a', 'b', body='where it starts'), 'boxed 2 OPs as "Source"')
        self.ok('box', '/c', 'Output', 'c', 'd')
        boxes = [o for o in op('/c').children if o.OPType == 'annotateCOMP']
        self.assertEqual([b.par.Titletext.val for b in boxes], ['Source', 'Output'])
        self.assertEqual(boxes[0].par.Bodytext.val, 'where it starts')
        for box, names in zip(boxes, (('a', 'b'), ('c', 'd'))):
            for n in names:
                o = op('/c/' + n)
                self.assertTrue(box.nodeX < o.nodeX and o.nodeX + o.nodeWidth < box.nodeX + box.nodeWidth)
                self.assertTrue(box.nodeY < o.nodeY and o.nodeY + o.nodeHeight < box.nodeY + box.nodeHeight)
        # The second box sits below the first.
        self.assertLess(boxes[1].nodeY + boxes[1].nodeHeight, boxes[0].nodeY)
        self.assertIn('name the OPs', self.cmd('box', '/c', 'Empty')['error'])

    def at(self, comp, *names):
        op = self.w.globals['op']
        return [(op(comp + '/' + n).nodeX, op(comp + '/' + n).nodeY) for n in names]

    def test_layout_keeps_each_chain_on_its_own_row(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='p1 nullTOP\np2 nullTOP\nq1 nullTOP\nq2 nullTOP\nq3 nullTOP\n'
                                    'p1 -> p2\nq1 -> q2\nq2 -> q3\n')
        p1, p2, q1, q2, q3 = self.at('/c', 'p1', 'p2', 'q1', 'q2', 'q3')
        self.assertEqual(p1[1], p2[1])
        self.assertEqual(len(set([q1[1], q2[1], q3[1]])), 1)
        # q3 is alone in its column, and still stays with q1 and q2 instead of sitting beside p2
        self.assertNotEqual(q3[1], p2[1])
        # the longer line takes the top row
        self.assertGreater(q3[1], p2[1])
        self.assertIn('no overlapping', self.ok('overlaps', '/c'))

    def test_layout_brings_side_inputs_in_from_below(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a1 nullTOP\na2 nullTOP\na3 nullTOP\nb1 nullTOP\nmix levelTOP\nout nullTOP\n'
                                    'a1 -> a2\na2 -> a3\na3 -> mix\nb1 -> mix[1]\nmix -> out\n')
        a1, a2, a3, b1, mix, out = self.at('/c', 'a1', 'a2', 'a3', 'b1', 'mix', 'out')
        self.assertEqual(len(set(y for x, y in (a1, a2, a3, mix, out))), 1)      # the main line is straight
        self.assertLess(b1[1], mix[1])                                         # the second input sits below it,
        self.assertEqual(b1[0], a3[0])                                         # in the column just before the mix

    def test_layout_gives_a_wire_that_drops_more_room_sideways(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a nullTOP\nb nullTOP\nmix glslTOP\na -> mix\nb -> mix[1]\n')
        a, b, mix = self.at('/c', 'a', 'b', 'mix')
        self.assertEqual(a[0], b[0])
        self.assertLess(b[1], a[1])
        # the wire from b climbs a row, so mix stands further off than the usual gap
        run = mix[0] - (b[0] + 130)
        self.assertGreaterEqual(run, int(40 + (a[1] - b[1]) * 0.3))
        self.assertGreater(run, 40)
        self.assertIn('no overlapping', self.ok('overlaps', '/c'))

    def test_layout_counts_what_children_and_shader_text_name(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='shared_lib textDAT\nshader_a textDAT\nsrc_pts nullTOP\n'
                                    'geo_x geometryCOMP\nrender_main renderTOP geometry=geo_x\nnull_final nullTOP\n'
                                    'render_main -> null_final\n')
        self.ok('write', '/c/shader_a', text='#include <shared_lib>\nvoid main() {}\n')
        self.ok('new', '/c/geo_x', 'noiseTOP', 'pick', seed='=op("../src_pts").width')
        self.ok('layout', '/c', yes=True)
        lib, shader, src, geo = self.at('/c', 'shared_lib', 'shader_a', 'src_pts', 'geo_x')
        self.assertLess(lib[0], shader[0])      # a shader sits right of the DAT it includes
        self.assertLess(src[0], geo[0])         # and a COMP right of what the OPs inside it read one level up
        self.assertIn('no overlapping', self.ok('overlaps', '/c'))

    def test_layout_lines_up_a_fan_out_and_shows_a_wire_that_skips_ahead(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='src nullTOP\nl1 nullTOP\nl2 nullTOP\nr1 nullTOP\njoin levelTOP\n'
                                    'src -> l1\nl1 -> l2\nsrc -> r1\nl2 -> join\nr1 -> join[1]\n')
        src, l1, r1 = self.at('/c', 'src', 'l1', 'r1')
        self.assertEqual(l1[0], r1[0])
        self.assertGreater(l1[0], src[0])
        self.ok('new', '/', 'baseCOMP', 'bloom')
        self.ok('build', '/bloom', spec='src nullTOP\nblur nullTOP\nlift levelTOP\nadd levelTOP\n'
                                        'src -> blur\nblur -> lift\nlift -> add\nsrc -> add[1]\n')
        src, blur, lift, add = self.at('/bloom', 'src', 'blur', 'lift', 'add')
        self.assertEqual(len(set([blur[1], lift[1], add[1]])), 1)
        # src -> add would be hidden behind blur and lift on their row, so src sits a row lower
        self.assertLess(src[1], add[1])
        # with the direct wire on the first input, it is the straight line and the chain dips under it
        self.ok('new', '/', 'baseCOMP', 'glow')
        self.ok('build', '/glow', spec='src nullTOP\nblur nullTOP\nadd levelTOP\nsrc -> add\nsrc -> blur\nblur -> add[1]\n')
        src, blur, add = self.at('/glow', 'src', 'blur', 'add')
        self.assertEqual(src[1], add[1])
        self.assertLess(blur[1], add[1])
        self.assertTrue(src[0] < blur[0] < add[0])

    def test_build_into_a_network_sets_the_new_ops_beside_what_they_are_wired_to(self):
        op = self.w.globals['op']
        hand = {'noise1': (-400, 300), 'null1': (-150, 300), 'script1': (-400, 0), 'text1': (500, 500), 'fx': (90, 300)}
        for n, (x, y) in hand.items():
            op('/project1/' + n).nodeX, op('/project1/' + n).nodeY = x, y
        self.ok('build', '/project1', spec='soft levelTOP\nfinal nullTOP\nnoise1 -> soft\nsoft -> final\n')
        # nothing that was there has moved
        self.assertEqual(dict(zip(hand, self.at('/project1', *hand))), hand)
        soft, final = self.at('/project1', 'soft', 'final')
        # to the right of noise1, in wiring order, and moved off its row because null1 is already there
        self.assertEqual(soft[0], -400 + 130 + 40)
        self.assertGreater(final[0], soft[0])
        self.assertEqual(soft[1], final[1])
        self.assertNotEqual(soft[1], 300)
        self.assertLess(abs(soft[1] - 300), 300)
        self.assertIn('no overlapping', self.ok('overlaps', '/project1', deep=False))
        # put between two OPs that sit close together, it cannot fit: it goes below, and build says which wire
        # now runs backwards instead of moving what was there
        out = self.ok('build', '/project1', spec='mid levelTOP\nnoise1 -> mid\nmid -> null1\n')
        self.assertIn('note  mid -> null1 runs right to left: there was no room beside null1', out)
        self.assertEqual(dict(zip(hand, self.at('/project1', *hand))), hand)
        self.ok('rm', '/project1/mid', yes=True)
        self.assertNotIn('right to left', self.ok('build', '/project1', spec='tail nullTOP\nfinal -> tail\n'))
        # an OP that feeds an existing one goes to its left
        self.ok('build', '/project1', spec='pre nullTOP\npre -> noise1\n')
        self.assertEqual(self.at('/project1', 'pre')[0][0], -400 - 40 - 130)
        # one wired to nothing goes to the right of everything; so does a bare new
        self.ok('build', '/project1', spec='spare noiseTOP\n')
        self.ok('new', '/project1', 'nullTOP', 'extra')
        spare, extra = self.at('/project1', 'spare', 'extra')
        self.assertGreater(spare[0], 500 + 130)
        self.assertGreater(extra[0], spare[0])
        self.assertEqual(dict(zip(hand, self.at('/project1', *hand))), hand)
        self.assertIn('no overlapping', self.ok('overlaps', '/project1', deep=False))

    def test_layout_leaves_a_network_someone_arranged(self):
        op = self.w.globals['op']
        out = self.cmd('layout', '/project1')
        self.assertFalse(out['ok'])
        self.assertIn('5 of 5 OPs were not placed by td.py', out['error'])
        self.assertIn('--yes', out['error'])
        self.assertEqual(self.at('/project1', 'noise1', 'null1'), [(0, 0), (0, 0)])
        # what the bridge built by itself it may arrange again without being asked
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb nullTOP\na -> b\n')
        self.ok('layout', '/c')
        # an OP of its own that someone nudged by hand is arranged again, and the reply says which
        op('/c/b').nodeY -= 400
        out = self.ok('layout', '/c')
        self.assertIn('arranged 2 OPs in /c\nnote  1 had been moved by hand since td.py placed them', out)
        self.assertIn(': b. undo puts them back', out)
        self.assertEqual(op('/c/b').nodeY, op('/c/a').nodeY)
        # an OP someone else made is a different matter: nothing moves until asked
        fake_td.OP('theirs', 'nullTOP', 'TOP', op('/c'), nodeX=900, nodeY=900)
        out = self.cmd('layout', '/c')
        self.assertIn('/c: 1 of 3 OPs were not placed by td.py (theirs)', out['error'])
        self.assertEqual((op('/c/theirs').nodeX, op('/c/theirs').nodeY), (900, 900))
        # asked to, it arranges, and the network is then its own to keep tidy
        self.assertEqual(self.ok('layout', '/c', yes=True), 'arranged 3 OPs in /c')
        self.assertEqual(self.ok('layout', '/c'), 'arranged 3 OPs in /c')
        # a COMP below is checked too
        self.assertIn('/project1/fx: 1 of 1', self.cmd('layout', '/', deep=True)['error'])

    def test_layout_when_asked_keeps_the_order_someone_gave(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a1 nullTOP\na2 nullTOP\nb1 nullTOP\nb2 nullTOP\na1 -> a2\nb1 -> b2\n')
        # someone puts the b chain above the a chain, roughly
        for n, (x, y) in {'b1': (13, 900), 'b2': (480, 870), 'a1': (-60, 410), 'a2': (300, 455)}.items():
            op('/c/' + n).nodeX, op('/c/' + n).nodeY = x, y
        self.ok('layout', '/c', yes=True)
        a1, a2, b1, b2 = self.at('/c', 'a1', 'a2', 'b1', 'b2')
        self.assertEqual((b1[1], a1[1]), (b2[1], a2[1]))
        self.assertGreater(b1[1], a1[1])
        # and the network stays where it was: its left edge and its top edge have not moved
        self.assertEqual((min(a1[0], b1[0]), b1[1]), (-60, 900))
        # boxes set side by side stay side by side, in their order; boxes that were stacked stay stacked
        self.ok('box', '/c', 'A', 'a1', 'a2')
        self.ok('box', '/c', 'B', 'b1', 'b2')
        boxes = dict((b.par.Titletext.val, b) for b in op('/c').children if b.OPType == 'annotateCOMP')
        self.ok('layout', '/c')
        self.assertLess(boxes['B'].nodeY + boxes['B'].nodeHeight, boxes['A'].nodeY)
        boxes['B'].nodeX, boxes['B'].nodeY = boxes['A'].nodeX + boxes['A'].nodeWidth + 400, boxes['A'].nodeY
        op('/c/b1').nodeX, op('/c/b1').nodeY = boxes['B'].nodeX + 60, boxes['B'].nodeY + 60
        op('/c/b2').nodeX, op('/c/b2').nodeY = boxes['B'].nodeX + 260, boxes['B'].nodeY + 60
        self.ok('layout', '/c', yes=True)
        self.assertGreater(boxes['B'].nodeX, boxes['A'].nodeX + boxes['A'].nodeWidth)
        self.assertEqual(boxes['B'].nodeY, boxes['A'].nodeY)
        self.assertIn('no overlapping', self.ok('overlaps', '/c'))

    def test_layout_sets_the_rest_to_the_right_of_a_single_box(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\nd nullTOP\na -> b\nb -> c\nc -> d\n')
        self.ok('box', '/c', 'Source', 'a', 'b')
        self.ok('layout', '/c')
        box = [o for o in op('/c').children if o.OPType == 'annotateCOMP'][0]
        a, b, c, d = self.at('/c', 'a', 'b', 'c', 'd')
        self.assertTrue(a[0] < b[0] < box.nodeX + box.nodeWidth < c[0] < d[0])     # every wire still runs rightward
        self.assertIn('no overlapping', self.ok('overlaps', '/c'))

    def test_build_into_a_wire_makes_room_instead_of_turning_a_wire_back(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\nlow nullTOP\na -> b\nb -> c\n')
        hand = {'a': (0, 0), 'b': (170, 0), 'c': (340, 0), 'low': (10, -300)}
        for n, (x, y) in hand.items():
            op('/c/' + n).nodeX, op('/c/' + n).nodeY = x, y
        out = self.ok('build', '/c', spec='soft levelTOP\nmask noiseTOP\nb -> soft\nmask -> soft[1]\nsoft -> c\n')
        a, b, c, low, soft, mask = self.at('/c', 'a', 'b', 'c', 'low', 'soft', 'mask')
        # what is left of the wire stays; c moves right by exactly the room soft needs, on the same row
        self.assertEqual((a, b, low), ((0, 0), (170, 0), (10, -300)))
        self.assertEqual(soft, (340, 0))
        self.assertEqual(c, (510, 0))
        self.assertLess(mask[1], soft[1])
        self.assertIn('note  made room on the wire b -> c: moved c right by 170', out)
        self.assertNotIn('right to left', out)
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')
        # with room already there, nothing moves and nothing is said
        op('/c/c').nodeX = 900
        out = self.ok('build', '/c', spec='last nullTOP\nsoft -> last\nlast -> c\n')
        self.assertEqual(self.at('/c', 'c', 'last'), [(900, 0), (510, 0)])
        self.assertNotIn('note', out)

    def test_room_made_by_the_bridge_does_not_count_as_moved_by_hand(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\na -> b\nb -> c\n')
        self.assertIn('made room', self.ok('build', '/c', spec='mid levelTOP\nb -> mid\nmid -> c\n'))
        self.assertEqual(self.ok('layout', '/c'), 'arranged 4 OPs in /c')

    def test_err_includes_what_expressions_and_callbacks_raised(self):
        op = self.w.globals['op']
        op('/project1/noise1').scriptErrors = lambda recurse=False: "noise1: Error: name 'lfo9' is not defined (/project1/noise1)"
        out = self.ok('err', '/project1/noise1')
        self.assertTrue(out.startswith('E '), out)
        self.assertIn("name 'lfo9' is not defined  @ /project1/noise1", out)

    def test_build_sets_parameters_after_every_op_exists(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        # seed names an OP that the spec makes two lines further down
        self.ok('build', '/c', spec='n noiseTOP seed==len(op("later").name)\nmid nullTOP\nlater nullTOP\n')
        self.assertEqual(self.w.globals['op']('/c/n').par.seed.expr, 'len(op("later").name)')

    def test_what_is_added_is_not_set_down_on_a_wire(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb nullTOP\nc nullTOP\na -> b\na -> c\n')
        for n, (x, y) in {'a': (0, 0), 'b': (900, 0), 'c': (170, -400)}.items():
            op('/c/' + n).nodeX, op('/c/' + n).nodeY = x, y
        # beside a, on its row, there is room for a node: but the wire a -> b runs there
        self.ok('build', '/c', spec='t nullTOP\na -> t\n')
        t = self.at('/c', 't')[0]
        self.assertEqual(t[0], 170)
        self.assertNotEqual(t[1], 0)

    def test_a_change_reports_what_is_wrong_with_the_op_it_touched(self):
        op = self.w.globals['op']
        op('/project1/noise1')._errors = '  Error: Not enough sources specified (/project1/noise1)'
        op('/project1/noise1')._warnings = '  Warning: Resolution is limited (/project1/noise1)'
        out = self.ok('set', '/project1/noise1', seed=4)
        self.assertEqual(out.splitlines()[1:], ['E noise1: Not enough sources specified', 'W noise1: Resolution is limited'])
        # an OP with nothing wrong adds nothing to the reply
        self.assertEqual(self.ok('set', '/project1/noise1', seed=5).splitlines()[0], 'seed=5')
        op('/project1/noise1')._errors = op('/project1/noise1')._warnings = ''
        self.assertEqual(self.ok('set', '/project1/noise1', seed=6), 'seed=6')

    def test_a_folded_docked_dat_takes_no_room(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb nullTOP\nc nullTOP\nd nullTOP\na -> b\nc -> d\n')
        keys = fake_td.OP('a_keys', 'textDAT', 'DAT', op('/c'), dock=op('/c/a'), showDocked=False)
        self.ok('layout', '/c', yes=True)
        self.assertEqual(op('/c/a').nodeY - op('/c/c').nodeY, 130 + 60)     # one node apart, and the narrow row between two unwired chains
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')
        keys.showDocked = True                                               # opened: now it needs its room
        self.ok('layout', '/c')
        self.assertEqual(op('/c/a').nodeY - op('/c/c').nodeY, 240 + 60)

    def test_a_build_that_fails_leaves_nothing_behind(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\na -> b\nb -> c\n')
        before = sorted(k.name for k in op('/c').children)
        # the third line names a type that does not exist, after two OPs were made and a wire was to be cut
        out = self.cmd('build', '/c', spec='mid levelTOP\nb -> mid\nmid -> c\nextra noSuchTOP\n')
        self.assertFalse(out['ok'])
        self.assertIn('Nothing was made', out['error'])
        self.assertEqual(sorted(k.name for k in op('/c').children), before)
        # a parameter that does not exist, found after the wires were changed: the wire b -> c is back
        out = self.cmd('build', '/c', spec='mid levelTOP nosuchpar=1\nb -> mid\nmid -> c\n')
        self.assertIn('Nothing was made', out['error'])
        self.assertEqual(sorted(k.name for k in op('/c').children), before)
        self.assertEqual([i.name for i in op('/c/c').inputs], ['b'])

    def test_one_build_can_go_into_two_wires(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb levelTOP\nc nullTOP\nd nullTOP\na -> b\nb -> c\nc -> d\n')
        out = self.ok('build', '/c', spec='p levelTOP\nq levelTOP\na -> p\np -> b\nc -> q\nq -> d\n')
        a, p, b, c, q, d = self.at('/c', 'a', 'p', 'b', 'c', 'q', 'd')
        self.assertEqual(len(set(y for x, y in (a, p, b, c, q, d))), 1)            # all on the one row
        self.assertTrue(a[0] < p[0] < b[0] < c[0] < q[0] < d[0])                    # in the order of the wires
        self.assertEqual(out.count('made room'), 2)
        self.assertNotIn('right to left', out)
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')

    def test_build_refuses_two_wires_into_one_input(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        out = self.cmd('build', '/c', spec='a noiseTOP\nb noiseTOP\nmix levelTOP\na -> mix\nb -> mix\n')
        self.assertIn('line 5: mix[0] is already wired on line 4', out['error'])
        self.assertIn('mix[1]', out['error'])
        self.assertEqual(self.w.globals['op']('/c').children, [])

    def test_layout_sets_a_late_side_input_near_and_an_unwired_op_under_what_names_it(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='s1 nullTOP\ns2 levelTOP\ns3 nullTOP\ns4 nullTOP\ns5 levelTOP\nend nullTOP\n'
                                    'early nullTOP\ne2 nullTOP\nlate nullTOP\nspare textDAT\nlfo noiseCHOP\n'
                                    'drive noiseTOP seed==op("lfo")["chan1"]\n'
                                    's1 -> s2\ns2 -> s3\ns3 -> s4\ns4 -> s5\ns5 -> end\n'
                                    'early -> e2\ne2 -> s2[1]\nlate -> s5[1]\ndrive -> s1\n')
        s5, end, late, e2, lfo, drive, spare = self.at('/c', 's5', 'end', 'late', 'e2', 'lfo', 'drive', 'spare')
        # late joins far along the row: it sits one row down in the column before s5, not under the rows that
        # early and e2 needed at the other end
        self.assertEqual(late[1], e2[1])
        self.assertLess(late[0], s5[0])
        self.assertGreater(late[0], e2[0] + 130 + 40 + 130)
        # lfo is wired to nothing, but drive reads it in an expression: it sits just left of drive, on its
        # row, as if wired into it
        self.assertEqual(lfo, (drive[0] - 130 - 40, drive[1]))
        # spare belongs to nothing: to the right, past an empty column
        self.assertGreater(spare[0], end[0] + 130 + 40 + 130)
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')

    def test_layout_keeps_an_op_next_to_the_unwired_op_that_names_it(self):
        self.ok('new', '/', 'baseCOMP', 'c')
        # Nothing here is wired to the Render TOP: it names the camera and the geometry, and the geometry
        # names its material.
        self.ok('build', '/c', spec='mat_gold phongMAT\nzz_spare textDAT\ncam_main cameraCOMP\n'
                                    'geo_ball geometryCOMP material=mat_gold\n'
                                    'render_main renderTOP camera=cam_main geometry=geo_ball\nnull_final nullTOP\n'
                                    'render_main -> null_final\n')
        render, cam, geo, mat, spare, final = self.at('/c', 'render_main', 'cam_main', 'geo_ball', 'mat_gold',
                                                      'zz_spare', 'null_final')
        # what the Render TOP names leads into it from the left, like inputs, and the material is the very
        # next node under its geometry
        self.assertLess(cam[0], render[0])
        self.assertLess(geo[0], render[0])
        self.assertLess(render[0] - geo[0], 2 * (130 + 40) + 1)
        self.assertEqual((geo[0], geo[1] - mat[1]), (mat[0], 90 + 40))
        self.assertNotEqual(cam[1], geo[1])
        self.assertGreater(spare[0], final[0] + 130 + 40 + 130)
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')
        # A CHOP that two OPs along the wiring read sits before both, and the light that looks at the
        # geometry comes after the geometry
        self.ok('new', '/', 'baseCOMP', 'e')
        self.ok('build', '/e', spec='ctl_speed noiseCHOP\ngeo_ball geometryCOMP\nlight_key lightCOMP lookat=geo_ball\n'
                                    'render_main renderTOP geometry=geo_ball\n'
                                    'noise_a noiseTOP seed==op("ctl_speed")["chan1"]\n'
                                    'noise_b noiseTOP seed==op("ctl_speed")["chan1"]\nnull_final nullTOP\n'
                                    'noise_a -> noise_b\nnoise_b -> render_main\nrender_main -> null_final\n')
        render, geo, ctl, a, b, light = self.at('/e', 'render_main', 'geo_ball', 'ctl_speed', 'noise_a', 'noise_b',
                                                'light_key')
        self.assertLess(ctl[0], a[0])
        self.assertLess(geo[0], render[0])
        self.assertLess(geo[0], light[0])
        self.assertEqual(self.ok('overlaps', '/e'), 'no overlapping OPs in 1 COMPs')
        # Unwired CHOPs that hand a value on through expressions are a flow: it runs left to right, on one
        # row, into the OP that reads its end
        self.ok('new', '/', 'baseCOMP', 'f')
        self.ok('build', '/f', spec='table_song textDAT\nstate_song noiseCHOP seed==len(op("table_song").text)\n'
                                    'values_now noiseCHOP seed==op("state_song")["chan1"]\n'
                                    'noise_wipe noiseTOP seed==op("values_now")["chan1"]\nnull_final nullTOP\n'
                                    'noise_wipe -> null_final\n')
        table, state, values, wipe = self.at('/f', 'table_song', 'state_song', 'values_now', 'noise_wipe')
        self.assertTrue(table[0] < state[0] < values[0] < wipe[0])
        self.assertEqual(len(set([table[1], state[1], values[1], wipe[1]])), 1)
        self.assertEqual(self.ok('overlaps', '/f'), 'no overlapping OPs in 1 COMPs')
        # Two OPs that read each other, and a wire with a reference back along it, do not turn a wire round
        self.ok('new', '/', 'baseCOMP', 'g')
        self.ok('build', '/g', spec='noise_a noiseTOP seed==op("null_out").width\nnull_out nullTOP\n'
                                    'noise_x noiseCHOP seed==op("noise_y")["chan1"]\n'
                                    'noise_y noiseCHOP seed==op("noise_x")["chan1"]\nnoise_a -> null_out\n')
        a, out = self.at('/g', 'noise_a', 'null_out')
        self.assertLess(a[0], out[0])
        self.assertEqual(self.ok('overlaps', '/g'), 'no overlapping OPs in 1 COMPs')
        # A wire out of a child COMP counts as a wire from that COMP
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'h')
        self.ok('build', '/h', spec='base_src baseCOMP\nnull_a nullTOP\nnull_b nullTOP\nnull_a -> null_b\n')
        inner = fake_td.OP('out1', 'nullTOP', 'TOP', op('/h/base_src'))
        op('/h/null_a').inputs.append(inner)
        self.ok('layout', '/h', yes=True)
        src, na = self.at('/h', 'base_src', 'null_a')
        self.assertEqual(src, (na[0] - 130 - 40, na[1]))
        self.assertEqual(self.ok('overlaps', '/h'), 'no overlapping OPs in 2 COMPs')
        # With no wiring at all the two still sit together, whatever else is unwired
        self.ok('new', '/', 'baseCOMP', 'd')
        self.ok('build', '/d', spec='a1 nullCHOP\na2 nullCHOP\ngeo_ball geometryCOMP material=mat_gold\n'
                                    'light_key lightCOMP\nmat_blue phongMAT\nmat_gold phongMAT\nt1 nullTOP\n')
        geo, mat = self.at('/d', 'geo_ball', 'mat_gold')
        self.assertEqual(geo[0], mat[0])
        self.assertEqual(geo[1] - mat[1], 90 + 40)
        self.assertEqual(self.ok('overlaps', '/d'), 'no overlapping OPs in 1 COMPs')
        # A geometry made later for a material that is already there goes under that material
        self.ok('build', '/d', spec='geo_cube geometryCOMP material=mat_blue\n')
        cube, blue = self.at('/d', 'geo_cube', 'mat_blue')
        self.assertLess(abs(cube[0] - blue[0]) + abs(cube[1] - blue[1]), 2 * (130 + 40 + 90 + 40))
        self.assertEqual(self.ok('overlaps', '/d'), 'no overlapping OPs in 1 COMPs')

    def test_overlaps_names_wires_that_turn_back_and_ls_gives_positions(self):
        op = self.w.globals['op']
        self.ok('new', '/', 'baseCOMP', 'c')
        self.ok('build', '/c', spec='a noiseTOP\nb nullTOP\na -> b\n')
        op('/c/b').nodeX = -400
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs\n/c  1 wires run right to left: a -> b')
        self.assertIn('b nullTOP  at -400 0', self.ok('ls', '/c', pos=True))
        self.assertNotIn(' at ', self.ok('ls', '/c'))

    def test_box_does_not_move_what_someone_placed(self):
        op = self.w.globals['op']
        op('/project1/noise1').nodeX, op('/project1/noise1').nodeY = 700, 650
        op('/project1/null1').nodeX, op('/project1/null1').nodeY = 950, 600
        self.ok('box', '/project1', 'Source', 'noise1', 'null1')
        self.assertEqual(self.at('/project1', 'noise1', 'null1'), [(700, 650), (950, 600)])
        box = [b for b in op('/project1').children if b.OPType == 'annotateCOMP'][0]
        self.assertTrue(box.nodeX < 700 and 950 + 130 < box.nodeX + box.nodeWidth)
        self.assertTrue(box.nodeY < 600 and 650 + 90 < box.nodeY + box.nodeHeight)

    def test_look_describes_the_picture(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.ok('new', '/', 'noiseTOP', 'pic')
        img = np.zeros((90, 160, 4), dtype='float32')
        img[:, :80, 2] = 1.0                       # left half pure blue, right half black
        img[0, 0, 0] = float('nan')
        self.w.globals['op']('/pic').image = img
        out = self.ok('look', '/pic')
        self.assertIn('INVALID VALUES: 1', out)
        self.assertIn('black(<0.02) 50%', out)
        self.assertIn('blue 100%', out)

    def test_motion_measures_change(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.ok('new', '/', 'noiseTOP', 'pic')
        self.w.globals['op']('/pic').image = np.full((90, 160, 4), 0.5, dtype='float32')
        out = self.ok('motion', '/pic', frames=3, every=1)
        self.assertIn('/pic 3 frames, 1 apart', out)
        self.assertIn('change per step  mean 0 ', out)

    def picture(self, name, w=1920, h=1080):
        """A TOP whose red channel holds the column and whose green channel holds the row, counted from the
        top left, both divided by 1000. Returns what the bridge hands to the PNG writer."""
        import numpy as np
        self.ok('new', '/', 'noiseTOP', name)
        img = np.zeros((h, w, 4), dtype='float32')
        img[:, :, 0] = np.arange(w)[None, :] / 1000.0
        img[:, :, 1] = np.arange(h)[::-1, None] / 1000.0      # numpyArray has the bottom row first
        img[:, :, 3] = 1.0
        o = self.w.globals['op']('/' + name)
        o.image, o.width, o.height = img, w, h
        saved = []
        self.ns['_save_png'] = lambda a, file: saved.append(a) or True
        return saved

    def test_top_shrinks_by_a_whole_factor(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        saved = self.picture('pic')
        # 1920 / 768 = 2.5 is rounded up to 3, so every saved pixel is the mean of a 3x3 block.
        r = self.ok('top', '/pic')
        self.assertTrue(r.startswith('1920x1080 saved at 640x360 (1 pixel = 3x3 of the TOP): '), r)
        self.assertEqual(saved[-1].shape[:2], (360, 640))
        self.assertAlmostEqual(float(saved[-1][0, 0, 0]), 0.001, places=6)       # mean of columns 0, 1, 2
        self.assertAlmostEqual(float(saved[-1][0, 0, 1]), 0.001, places=6)       # mean of rows 0, 1, 2
        self.assertAlmostEqual(float(saved[-1][10, 100, 0]), 0.301, places=6)
        self.assertTrue(self.ok('top', '/pic', max=1920).startswith('1920x1080 saved: '))
        self.assertTrue(self.ok('top', '/pic', max=0).startswith('1920x1080 saved: '))
        self.assertTrue(self.ok('top', '/pic', max=960).startswith('1920x1080 saved at 960x540 (1 pixel = 2x2'))
        self.assertIn('max is the longest side', self.cmd('top', '/pic', max='big')['error'])
        # A width that the factor does not divide loses the last columns instead of being stretched.
        saved = self.picture('odd', 1000, 10)
        self.assertIn('saved at 333x3 (1 pixel = 3x3', self.ok('top', '/odd', max=400))

    def test_top_crop_keeps_every_pixel(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        saved = self.picture('pic')
        r = self.ok('top', '/pic', max=0, crop='800,400,320,180')
        self.assertTrue(r.startswith('1920x1080 crop 800,400,320,180 saved at 320x180 (every pixel): '), r)
        a = saved[-1]
        self.assertEqual(a.shape[:2], (180, 320))
        self.assertAlmostEqual(float(a[0, 0, 0]), 0.8, places=6)        # column 800
        self.assertAlmostEqual(float(a[0, 0, 1]), 0.4, places=6)        # row 400 from the top
        self.assertAlmostEqual(float(a[179, 319, 0]), 1.119, places=6)
        self.assertAlmostEqual(float(a[179, 319, 1]), 0.579, places=6)
        # The default max leaves a small region alone and shrinks a large one by a whole factor.
        self.assertIn('saved at 320x180 (every pixel)', self.ok('top', '/pic', crop='800,400,320,180'))
        self.assertIn('saved at 768x384 (1 pixel = 2x2', self.ok('top', '/pic', crop='0,0,1536,768'))
        # What lies outside the picture is black.
        self.ok('top', '/pic', max=0, crop='-10,-10,20,20')
        a = saved[-1]
        self.assertEqual(float(np.abs(a[:10]).sum() + np.abs(a[:, :10]).sum()), 0.0)
        self.assertAlmostEqual(float(a[10, 10, 0]), 0.0, places=6)
        self.assertAlmostEqual(float(a[19, 19, 0]), 0.009, places=6)
        self.assertEqual(self.ok('top', '/pic', max=0, crop=[800, 400, 32, 18]).count('saved at 32x18'), 1)
        for bad in ('800,400', 'a,b,c,d', '0,0,0,10', True):
            self.assertIn('crop', self.cmd('top', '/pic', crop=bad)['error'])
            self.assertNotIn('Traceback', self.cmd('top', '/pic', crop=bad)['error'])

    def test_top_without_cv2(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy is not installed')
        self.picture('pic')
        self.ns['_save_png'] = lambda a, file: False
        o = self.w.globals['op']('/pic')
        self.assertTrue(self.ok('top', '/pic').startswith('1920x1080 saved: '))      # TD saves it at full size
        self.assertIsNotNone(o.saved)
        o.saved = None
        self.assertEqual(self.cmd('top', '/pic', crop='0,0,10,10')['error'], 'crop needs numpy and cv2 in this TouchDesigner')
        self.assertIsNone(o.saved)

    def moving_picture(self):
        """A 400x300 TOP with a white 20x20 square that moves 5 pixels to the right every frame."""
        import numpy as np
        self.ok('new', '/', 'noiseTOP', 'mv')
        o = self.w.globals['op']('/mv')
        o.width, o.height = 400, 300

        def image():
            img = np.zeros((300, 400, 4), dtype='float32')
            x = 100 + self.w.absTime.frame * 5 % 200
            img[300 - 110:300 - 90, x - 10:x + 10, :3] = 1.0       # rows 90 to 110 from the top
            return img
        o.numpyArray = image

    def test_motion_crop_and_follow(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy is not installed')
        self.moving_picture()
        whole = self.ok('motion', '/mv', frames=4, every=1)
        self.assertNotIn('change per step  mean 0 ', whole)
        # A region the square never enters stays still; the region it crosses does not.
        still = self.ok('motion', '/mv', frames=4, every=1, crop='0,200,400,100')
        self.assertIn('(crop 0,200,400,100)', still.splitlines()[0])
        self.assertIn('change per step  mean 0 ', still)
        self.assertNotIn('change per step  mean 0 ', self.ok('motion', '/mv', frames=4, every=1, crop='0,60,400,80'))
        # Centred on the square, every shot is the same picture.
        expr = '(100 + absTime.frame * 5 % 200, 100)'
        held = self.ok('motion', '/mv', frames=4, every=1, follow=expr, size=64)
        self.assertIn('(following %s: flow is measured relative to it)' % expr, held.splitlines()[0])
        self.assertIn('change per step  mean 0 ', held)
        self.assertRegex(held, r'(?m)^centre \d+,100 -> \d+,100 of 400x300$')
        self.assertIn('OUTSIDE THE PICTURE in 3 of 3 shots', self.ok('motion', '/mv', frames=3, every=1, follow='(-50, 500)'))
        # Following near the edge is allowed: the part outside the picture is black.
        # (A 64-pixel square at the corner: the default 240 reaches x 120, which the moving square passes through.)
        self.assertIn('change per step  mean 0 ', self.ok('motion', '/mv', frames=3, every=1, follow='(0, 0)', size=64))
        for bad in ('nope', '1 +', '5', '("a", 2)'):
            err = self.cmd('motion', '/mv', frames=3, every=1, follow=bad)['error']
            self.assertTrue(err.startswith('follow: '), err)
            self.assertNotIn('Traceback', err)
        self.assertIn('size is the side', self.cmd('motion', '/mv', follow='(0, 0)', size=0)['error'])
        self.assertIn('crop is', self.cmd('motion', '/mv', frames=3, crop='1,2')['error'])

    def test_wait_reports_the_time(self):
        r = self.ok('wait')
        self.assertRegex(r, r'^frame \d+  absTime [\d.e-]+ s$')

    def test_when_runs_in_the_first_true_frame(self):
        target = self.w.absTime.frame + 40
        self.assertTrue(self.ok('wait', when='absTime.frame >= %d' % target).startswith('frame %d ' % target))
        # An expression that is already true does not hold the command back.
        self.assertTrue(self.ok('wait', when='True').startswith('frame '))
        self.assertEqual(self.ok('conn', '/project1/noise1', when='absTime.seconds > 0'), 'in: -\nout: /project1/null1')
        r = self.ok('top', '/project1/noise1', when='absTime.frame >= %d' % (self.w.absTime.frame + 10))
        self.assertTrue(r.startswith('1280x720 saved: '))

    def test_when_holds_commands_that_span_frames(self):
        target = self.w.absTime.frame + 30
        r = self.ok('info', frames=10, when='absTime.frame >= %d' % target)
        self.assertIn('skipped 0/10', r)
        self.assertGreaterEqual(int(r.split('frame ')[-1].split()[0]), target + 10)
        self.ok('new', '/', 'noiseTOP', 'n')
        self.assertIn('/n 10 frames', self.ok('trace', '/n', 'seed', frames=10, when='absTime.frame >= %d' % (self.w.absTime.frame + 5)))
        self.assertIn('cooks/5', self.ok('cook', '/', frames=5, when='True'))

    def test_when_gives_up_and_explains(self):
        t0 = time.time()
        err = self.cmd('wait', when='absTime.frame < 0', wait=0.2)['error']
        self.assertEqual(err, 'when: still false after 0.2 s (last value False). Raise --wait, or check the expression')
        self.assertLess(time.time() - t0, 3)
        for bad, kind in (('nope > 1', 'NameError'), ('1 +', 'SyntaxError'), ('1 / 0', 'ZeroDivisionError')):
            err = self.cmd('wait', when=bad)['error']
            self.assertTrue(err.startswith('when: %s: ' % kind), err)
            self.assertNotIn('Traceback', err)
        self.assertIn('when takes a Python expression', self.cmd('wait', when=True)['error'])
        self.assertIn('when takes a Python expression', self.cmd('wait', when='True', wait='long')['error'])
        # A wrong call is refused at once, not after the wait.
        self.assertIn('usage: par(path', self.cmd('par', when='absTime.frame < 0')['error'])
        self.assertIn('unknown command: nope', self.cmd('nope', when='absTime.frame < 0')['error'])
        # The command's own refusal comes back when its moment arrives.
        self.assertEqual(self.cmd('par', '/project1/noise', when='True')['error'],
                         'no such OP: /project1/noise. /project1 has: noise1')

    def test_when_with_a_changing_command(self):
        target = self.w.absTime.frame + 20
        self.assertEqual(self.ok('set', '/project1/noise1', seed=7, when='absTime.frame >= %d' % target), 'seed=7')
        self.assertEqual(self.w.globals['op']('/project1/noise1').par.seed.val, 7)
        self.assertEqual(self.w.undo_blocks, ['touchdesigner-bridge set', 'end'])
        # Timed out, the command never ran, so nothing was changed and no undo step was opened.
        self.assertIn('still false', self.cmd('set', '/project1/noise1', seed=9, when='False', wait=0.05)['error'])
        self.assertEqual(self.w.globals['op']('/project1/noise1').par.seed.val, 7)
        self.assertEqual(self.w.undo_blocks, ['touchdesigner-bridge set', 'end'])
        # when and wait are not passed on as parameters; without when, wait is an ordinary parameter name.
        self.assertIn('no such par: wait', self.cmd('set', '/project1/noise1', wait=3)['error'])

    def test_info_spans_frames(self):
        f0 = self.w.absTime.frame
        r = self.ok('info', frames=10)
        self.assertGreaterEqual(self.w.absTime.frame - f0, 10)
        self.assertIn('toe fake.toe', r)
        self.assertIn('ops 7', r)
        self.assertIn('skipped 0/10', r)

    def test_info_counts_skipped_frames(self):
        self.w.frame_step = 2
        self.assertIn('skipped 10/10', self.ok('info', frames=10))

    def test_cook_ranks_only_cooking_ops(self):
        r = self.ok('cook', '/', frames=10)
        rows = r.splitlines()
        head = rows.index('cpu ms/frame | gpu ms/frame | cooks/10 | path type')
        self.assertTrue(rows[head + 1].startswith('8.000 0.000 10 /project1/script1 scriptCHOP'))
        self.assertTrue(rows[head + 2].startswith('0.500 2.000 10 /project1/noise1 noiseTOP'))
        self.assertNotIn('null1', r)  # an OP that is not cooking is not counted, even if its last cook was heavy
        self.assertIn('cooking 3 of 7 ops under /', r)
        self.assertIn('CHOP 8.00 TOP 0.50', r)
        comps = rows[rows.index('by COMP, everything inside: cpu ms/frame | gpu ms/frame | cooking ops | path') + 1:]
        self.assertEqual(comps[0], '8.500 2.000 3 /project1')  # fx itself counts as an OP; it has no contents, so it gets no COMP line
        gpu = self.ok('cook', '/', frames=5, sort='gpu').splitlines()
        self.assertIn('/project1/noise1', gpu[gpu.index('cpu ms/frame | gpu ms/frame | cooks/5 | path type') + 1])

    def test_commands_say_what_is_worth_knowing_at_that_moment(self):
        out = self.ok('new', '/', 'geometryCOMP', 'geo')
        self.assertIn('note  geometryCOMP: it contains torus1', out)
        self.assertNotIn('note', self.ok('new', '/', 'noiseTOP', 'plain'))
        out = self.ok('build', '/', 'r1 renderTOP\nr2 renderTOP\nn noiseTOP')
        self.assertEqual(out.count('note  renderTOP'), 1)
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        o = self.w.globals['op']('/plain')
        self.ns['_save_png'] = lambda a, file: True
        o.width, o.height = 1920, 1080
        o.image = np.zeros((1080, 1920, 4), dtype='float32')
        self.assertIn('note  the picture is black', self.ok('top', '/plain'))
        o.image = np.ones((1080, 1920, 4), dtype='float32')
        self.assertIn('note  the picture is white all over', self.ok('top', '/plain'))
        o.image = np.full((1080, 1920, 4), 0.3, dtype='float32'); o.image[5, 5, 0] = np.nan
        self.assertIn('note  1 values are not numbers', self.ok('top', '/plain'))
        o.image = np.full((1080, 1920, 4), 0.3, dtype='float32')
        self.assertNotIn('note', self.ok('top', '/plain'))

    def test_ab_compares_the_same_frame_and_puts_the_change_back(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.ok('new', '/', 'noiseTOP', 'pic')
        o = self.w.globals['op']('/pic')
        base = np.zeros((90, 160, 4), dtype='float32')
        base[10:30, 40:80, :3] = 0.5
        o.numpyArray = lambda: base * (2.0 if o.par.seed.val == 7 else 1.0)
        saved = []
        self.ns['_save_png'] = lambda a, file: saved.append(a) or True
        out = self.ok('compare', '/pic', '/pic', seed=7)
        self.assertIn('B = with seed=7', out)
        self.assertIn('differs in 5.56% of the picture', out)
        self.assertIn('where: x 40..79  y 60..79 from the top left', out)
        self.assertEqual(o.par.seed.val, 1)
        self.assertEqual(saved[0].shape[:2], (90, 480))
        out = self.ok('compare', '/pic', '/pic', seed=3)
        self.assertIn('NO VISIBLE DIFFERENCE', out)

    def test_ab_swaps_text_in_a_dat(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.ok('new', '/', 'noiseTOP', 'pic')
        o, d = self.w.globals['op']('/pic'), self.w.globals['op']('/project1/text1')
        o.numpyArray = lambda: np.full((9, 16, 4), 0.25 if 'value = 3' in d.text else 0.75, dtype='float32')
        self.ns['_save_png'] = lambda a, file: True
        before = d.text
        out = self.ok('compare', '/pic', '/project1/text1', swap='value = 3', **{'with': 'value = 4'})
        self.assertIn('A  mean 0.25', out)
        self.assertIn('B  mean 0.75', out)
        self.assertEqual(d.text, before)
        out = self.cmd('compare', '/pic', '/project1/text1', swap='not there')
        self.assertIn('does not contain', out['error'])
        out = self.cmd('compare', '/pic', '/pic')
        self.assertIn('name the change', out['error'])

    def test_compare_cooks_what_the_picture_is_made_from_first(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        op = self.w.globals['op']
        noise, null = op('/project1/noise1'), op('/project1/null1')
        cooked = []
        noise.cook = lambda force=False: cooked.append('noise1')
        null.cook = lambda force=False: cooked.append('null1')
        null.numpyArray = lambda: np.zeros((9, 16, 4), dtype='float32')
        self.ns['_save_png'] = lambda a, file: True
        out = self.ok('compare', '/project1/null1', '/project1/noise1', seed=5)
        self.assertEqual(cooked[:2], ['noise1', 'null1'])
        self.assertIn('NO VISIBLE DIFFERENCE', out)
        self.assertIn('the 2 TOPs it is made from cooked again and the change held for 3 frames', out)
        self.assertEqual(noise.par.seed.val, 1)

    def test_compare_waits_for_a_change_that_arrives_a_frame_late(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.ok('new', '/', 'noiseTOP', 'pic')
        o = self.w.globals['op']('/pic')
        seen = {}

        def picture():
            if o.par.seed.val != 7:
                seen.clear()
                return np.zeros((9, 16, 4), dtype='float32')
            seen.setdefault('at', self.w.absTime.frame)
            return np.full((9, 16, 4), 0.5 if self.w.absTime.frame > seen['at'] else 0.0, dtype='float32')
        o.numpyArray = picture
        self.ns['_save_png'] = lambda a, file: True
        out = self.ok('compare', '/pic', '/pic', seed=7)
        self.assertIn('differs in 100% of the picture', out)
        # The stand-in counts the delay from the first reading after the change, so the count is not fixed here.
        self.assertRegex(out, r'note  the difference showed only [12] frames? after the change')
        self.assertEqual(o.par.seed.val, 1)

    def test_compare_on_a_moving_picture_compares_within_one_frame(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        self.moving_picture()
        o = self.w.globals['op']('/mv')
        o.addPar('seed', 1, style='Int')
        self.ns['_save_png'] = lambda a, file: True
        # A change that does nothing, on a picture that moves every frame: no difference in the same frame, and
        # nothing held, since the motion would read as a difference.
        out = self.ok('compare', '/mv', '/mv', seed=9)
        self.assertIn('NO VISIBLE DIFFERENCE in the same frame', out)
        self.assertIn('changes from frame to frame by itself', out)
        self.assertEqual(o.par.seed.val, 1)

    def test_compare_follows_selects_and_leaves_feedback_alone(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        p = self.w.globals['op']('/project1')
        fb = fake_td.OP('fb', 'feedbackTOP', 'TOP', p)
        src = fake_td.OP('src', 'renderTOP', 'TOP', p)
        sel = fake_td.OP('sel', 'selectTOP', 'TOP', p)
        sel.addPar('top', src, style='TOP')
        sel.inputs = [fb]
        cooked = []
        for x in (fb, src, sel):
            x.cook = (lambda name: lambda force=False: cooked.append(name))(x.name)
        sel.numpyArray = lambda: np.zeros((4, 4, 4), dtype='float32')
        self.ns['_save_png'] = lambda a, file: True
        out = self.ok('compare', '/project1/sel', '/project1/noise1', seed=3)
        self.assertEqual(cooked[:2], ['src', 'sel'])
        self.assertNotIn('fb', cooked)
        self.assertIn('note  fb keeps state from frame to frame', out)

    def test_measure(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        o = self.w.globals['op']('/project1/null1')
        a = np.zeros((10, 20, 4), dtype='float32')
        a[:5, :, 0] = 1.0           # the bottom half red (the array's first row is the bottom)
        a[0, 0, 1] = 0.7
        o.numpyArray = lambda: a
        out = self.ok('measure', '/project1/null1', above='0.5,0.99')
        self.assertIn('200 pixels', out)
        self.assertIn('r  mean 0.5  min 0  max 1', out)
        self.assertIn('g  mean 0.0035  min 0  max 0.7', out)
        self.assertIn('over 0.5  100 pixels (50%)', out)
        self.assertIn('over 0.99  100 pixels (50%)', out)
        out = self.ok('measure', '/project1/null1', crop='0,0,20,5')     # the top half
        self.assertIn('r  mean 0  min 0  max 0', out)
        self.assertIn('above takes', self.cmd('measure', '/project1/null1', above='x')['error'])
        # Values that are not numbers are counted, and left out of the figures.
        a[0, 1, 0] = np.inf
        a[0, 2, 0] = np.nan
        out = self.ok('measure', '/project1/null1')
        self.assertIn('INVALID VALUES: 2', out)
        self.assertIn('r  mean 0.49', out)
        self.assertIn('max 1', out)

    def test_sheet_takes_one_shot_per_moment(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy is not installed')
        o = self.w.globals['op']('/project1/null1')
        o.numpyArray = lambda: np.full((90, 160, 4), (self.w.absTime.frame % 7) / 7.0, dtype='float32')
        saved = []
        self.ns['_save_png'] = lambda a, file: saved.append(a) or True
        out = self.ok('sheet', '/project1/null1', 'True', 'absTime.frame % 2 == 0', 'True', cols=2, max=80)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith('1  frame '))
        self.assertTrue(lines[1].endswith('absTime.frame % 2 == 0'))
        self.assertEqual(int(lines[1].split()[2]) % 2, 0)
        self.assertLess(int(lines[0].split()[2]), int(lines[1].split()[2]))
        self.assertIn('(3 shots, numbered', out)
        self.assertEqual(saved[0].shape[:2], (90, 160))        # two rows of two 45x80 tiles, one blank
        out = self.ok('sheet', '/project1/null1', every=0.05, count=3)
        self.assertIn('(3 shots, numbered', out)
        self.assertIn('name the moments', self.cmd('sheet', '/project1/null1')['error'])
        for every, count in ((2, 0), (-1, 3), ('x', 3)):
            self.assertIn('every is seconds', self.cmd('sheet', '/project1/null1', every=every, count=count)['error'])
        self.assertIn('still false', self.cmd('sheet', '/project1/null1', 'False', wait=0.05)['error'])

    def test_click_presses_and_releases_a_panel(self):
        p = self.w.globals['op']('/project1')
        panel = fake_td.OP('ui', 'containerCOMP', 'COMP', p)
        btn = fake_td.OP('btn', 'buttonCOMP', 'COMP', panel)
        btn.panel = types.SimpleNamespace(state=0.0, u=0.0, v=0.0)
        panel.panel = types.SimpleNamespace(state=0.0, u=0.0, v=0.0)
        calls = []

        def interact(u, v, left=False, right=False, **kw):
            calls.append((u, v, left))
            if left:
                btn.panel.state = 1.0 - btn.panel.state
        panel.interactMouse = interact
        panel.interactStatus = lambda: [['__MOUSE__', btn, 'touch', True]] if calls and calls[-1][2] else []
        panel.interactClear = lambda: calls.append('clear')
        panel.scriptErrors = lambda recurse=False: ''
        out = self.ok('click', '/project1/ui', u=0.25, v=0.75)
        self.assertEqual(calls, [(0.25, 0.75, True), (0.25, 0.75, False), 'clear'])
        self.assertIn('taken by /project1/ui/btn', out)
        self.assertIn('btn  state 0 -> 1', out)
        self.assertIn('not a panel COMP', self.cmd('click', '/project1/noise1')['error'])
        # A bad hold is refused before the button goes down.
        calls[:] = []
        self.assertIn('frames is', self.cmd('click', '/project1/ui', frames='abc')['error'])
        self.assertEqual(calls, [])

    def test_click_draws_a_panel_drawn_nowhere_in_a_viewer(self):
        p = self.w.globals['op']('/project1')
        panel = fake_td.OP('ui', 'containerCOMP', 'COMP', p)
        btn = fake_td.OP('go', 'buttonCOMP', 'COMP', panel)
        btn.panel = types.SimpleNamespace(state=0.0, u=0.0, v=0.0)
        panel.panel = types.SimpleNamespace(state=0.0, u=0.0, v=0.0)
        calls, shown = [], []

        def interact(u, v, left=False, right=False, **kw):
            calls.append(left)
            if shown:
                btn.panel.state = 1.0 if left else 0.0            # a momentary button, drawn
        panel.interactMouse = interact
        panel.interactStatus = lambda: [['__MOUSE__', btn, 'touch', True]] if shown and calls[-1] else []
        panel.interactClear = lambda: calls.append('clear')
        panel.openViewer = lambda **kw: shown.append(kw)
        panel.closeViewer = lambda: calls.append('closed')
        panel.scriptErrors = lambda recurse=False: ''
        out = self.ok('click', '/project1/ui')
        self.assertEqual(shown, [{'unique': True, 'borders': False}])
        self.assertEqual(calls, [True, False, 'clear', True, False, 'clear', 'closed'])
        self.assertIn('taken by /project1/ui/go (in a viewer opened for the click', out)
        self.assertIn('go  state 0 -> 1 -> 0', out)
        self.assertIn('(values: before -> while held down -> after)', out)
        # Nothing changes and nothing takes it: said as such, and the viewer is still closed.
        shown[:], calls[:] = [], []
        panel.interactStatus = lambda: []
        btn.panel.state = 0.0
        panel.interactMouse = lambda u, v, left=False, **kw: calls.append(left)
        out = self.ok('click', '/project1/ui')
        self.assertIn('no panel took the click', out)
        self.assertIn('no panel value changed, while the button was down or after', out)
        self.assertEqual(calls[-1], 'closed')

    def test_click_leaves_no_viewer_and_no_button_down(self):
        p = self.w.globals['op']('/project1')
        panel = fake_td.OP('ui', 'containerCOMP', 'COMP', p)
        panel.panel = types.SimpleNamespace(state=0.0, u=0.0, v=0.0)
        calls = []
        panel.interactMouse = lambda u, v, left=False, **kw: calls.append(left)
        panel.interactStatus = lambda: []
        panel.interactClear = lambda: calls.append('clear')
        panel.openViewer = lambda **kw: calls.append('opened')
        panel.closeViewer = lambda: calls.append('closed')
        panel.scriptErrors = lambda recurse=False: ''
        # Outside the panel: refused, nothing pressed and no viewer.
        self.assertIn('outside it', self.cmd('click', '/project1/ui', u=1.5)['error'])
        self.assertEqual(calls, [])
        # Perform mode: no viewer over the show.
        proj = self.ns['project']
        self.ns['ui'].performMode = True
        proj.performWindowPath = '/perform'
        try:
            out = self.ok('click', '/project1/ui')
        finally:
            self.ns['ui'].performMode = False
            del proj.performWindowPath
        self.assertIn('no panel took the click', out)
        self.assertNotIn('opened', calls)
        # A value that cannot be read while held: the button comes up and the viewer is closed.
        calls[:] = []
        real = self.ns['_panel_values']
        n = [0]

        def values(c):
            n[0] += 1
            if n[0] > 1:
                raise RuntimeError('gone')
            return real(c)
        self.ns['_panel_values'] = values
        try:
            self.assertIn('gone', self.cmd('click', '/project1/ui')['error'])
        finally:
            self.ns['_panel_values'] = real
        self.assertEqual(calls, [True, False, 'clear', 'opened', True, False, 'clear', 'closed'])

    def test_record_falls_back_to_a_codec_the_build_has(self):
        self.ok('new', '/', 'noiseTOP', 'pic')
        real_errors = fake_td.OP.errors

        def errors(o, recurse=False):
            if o.OPType == 'moviefileoutTOP' and o.par.videocodec.val == 'h264':
                return 'Error: H.264 needs a Commercial license (/bridge_record)'
            return real_errors(o, recurse)
        fake_td.OP.errors = errors
        self.addCleanup(setattr, fake_td.OP, 'errors', real_errors)
        codecs = fake_td.MOVIE_CODECS
        fake_td.MOVIE_CODECS = ['mpeg4', 'h264']
        self.addCleanup(setattr, fake_td, 'MOVIE_CODECS', codecs)
        with tempfile.TemporaryDirectory() as tmp:
            out = self.ok('record', '/pic', seconds=0.05, file=os.path.join(tmp, 'y.mov'))
            self.assertIn('recorded as MPEG-4', out)
            self.assertTrue(os.path.exists(os.path.join(tmp, 'y.mov')))

    def test_record_keeps_an_mp4_when_h264_fails(self):
        self.ok('new', '/', 'noiseTOP', 'pic')
        real = fake_td.OP.errors

        def errors(o, recurse=False):
            if o.OPType == 'moviefileoutTOP' and o.par.videocodec.val == 'h264':
                return 'Error: H.264 needs a Commercial license (/bridge_record)'
            return real(o, recurse)
        fake_td.OP.errors = errors
        self.addCleanup(setattr, fake_td.OP, 'errors', real)
        with tempfile.TemporaryDirectory() as tmp:
            out = self.ok('record', '/pic', seconds=0.05, file=os.path.join(tmp, 'x.mp4'))
            self.assertIn('mpeg4', out)
            self.assertIn('note  recorded as MPEG-4, because H.264 failed: H.264 needs a Commercial license', out)
            self.assertTrue(os.path.exists(os.path.join(tmp, 'x.mp4')))
            out = self.ok('record', '/pic', seconds=0.05, file=os.path.join(tmp, 'y.mov'))
            self.assertIn('recorded as Motion JPEG', out)
            self.assertTrue(os.path.exists(os.path.join(tmp, 'y.mov')))

    def test_err_says_what_a_license_shrank(self):
        o = self.w.globals['op']('/project1/null1')
        o._warnings = 'Warning: Resolution limited to max 1280x1280 with Non-Commercial key. (/project1/null1)'
        o.addPar('outputresolution', 'custom', style='Menu')
        o.addPar('resolutionw', 1920, style='Int')
        o.addPar('resolutionh', 1080, style='Int')
        o.width, o.height = 1280, 720
        out = self.ok('err', '/project1')
        self.assertIn('Resolution limited', out)
        self.assertIn('    /project1/null1 asks 1920x1080, made at 1280x720', out)

    def test_info_names_the_license(self):
        self.assertIn('license unknown', self.ok('info', frames=2))
        self.ns['licenses'] = types.SimpleNamespace(type='TouchDesigner Non-Commercial', isNonCommercial=True)
        out = self.ok('info', frames=2)
        self.assertIn('license TouchDesigner Non-Commercial: every TOP is held to 1280x1280', out)
        self.assertIn('H.264/H.265 recording needs a Commercial license', out)
        self.ns['licenses'] = types.SimpleNamespace(type='TouchDesigner Commercial', isNonCommercial=False)
        self.assertIn('license TouchDesigner Commercial\n', self.ok('info', frames=2))

    def test_record_writes_a_movie_and_removes_its_operator(self):
        self.ok('new', '/', 'noiseTOP', 'pic')
        with tempfile.TemporaryDirectory() as tmp:
            file = os.path.join(tmp, 'clip.mp4')
            out = self.ok('record', '/pic', seconds=0.05, file=file)
            self.assertIn('h264', out)
            self.assertIn(file, out)
            self.assertTrue(os.path.exists(file))
        self.assertIsNone(self.w.globals['op']('/bridge_record'))
        out = self.cmd('record', '/pic', seconds=0)
        self.assertIn('seconds is how long to record', out['error'])
        out = self.cmd('record', '/pic', seconds=0.05, codec='nope')
        self.assertIn('no such codec', out['error'])
        self.assertIsNone(self.w.globals['op']('/bridge_record'))

    def score_world(self):
        """/show with two parameters and a DAT whose functions the score calls."""
        self.ok('new', '/', 'baseCOMP', 'show')
        show = self.w.globals['op']('/show')
        show.addPar('Gain', 0.25, default=0)
        show.addPar('Speed', 3.0, default=0, expr='1+2')
        show.addPar('Go', 0, style='Pulse')
        show.addPar('Other', 5.0, default=0)
        show.customPars = list(show._pars.values())
        keys = fake_td.OP('keys', 'textDAT', 'DAT', show)
        log = []

        def press(n, down=True):
            log.append((n, down, show.par.Gain.val))
            show.par.Other.val = n

        def bad():
            raise ValueError('boom')
        keys.module = types.SimpleNamespace(press=press, bad=bad, notes='text')
        return show, log

    def test_perform_plays_a_score_and_puts_the_values_back(self):
        show, log = self.score_world()
        out = self.ok('perform', text='bpm 600\nkeep /show\n# a comment\n-1 set /show Gain=0   # before\n0 set /show Speed=1\n'
                      '0-2 ramp /show Gain 0 2\n2 call /show/keys press 43 true\n2.5 pulse /show Go\n'
                      '3-4 ramp /show Gain 1\n5 call "/show/keys" press 44 #FF0000\n6 end\n6 call /show/keys press 99 false\n')
        self.assertIn('played, not recorded', out)
        self.assertIn('8 of 8 lines over 0.6 s, 3 parameters put back', out)
        self.assertEqual(log, [(43, True, 2.0), (44, '#FF0000', 1.0), (99, False, 1.0)])
        self.assertEqual(show.par.Go.pulsed, 1)
        self.assertEqual((show.par.Gain.val, show.par.Other.val), (0.25, 5.0))
        self.assertEqual((show.par.Speed.mode, show.par.Speed.expr), (fake_td.ParMode.EXPRESSION, '1+2'))

    def test_perform_records_and_cleans_up(self):
        show, log = self.score_world()
        self.ok('new', '/show', 'noiseTOP', 'pic')
        with tempfile.TemporaryDirectory() as tmp:
            file = os.path.join(tmp, 'clip.mp4')
            out = self.ok('perform', '/show/pic', text='0-0.1 ramp /show Gain 0 1\n0.2 end', file=file)
            self.assertIn(file, out)
            self.assertTrue(os.path.exists(file))
            # A line that fails stops the score: the lines after the end still run, and nothing is left behind.
            out = self.cmd('perform', '/show/pic', file=file,
                           text='0 set /show Gain=1\n0.05 call /show/keys bad\n0.1 call /show/keys press 1\n1 end\n1 call /show/keys press 9')
        self.assertIn('line 2: ValueError: boom', out['error'])
        self.assertEqual([k[0] for k in log], [9])
        self.assertEqual(show.par.Gain.val, 0.25)
        self.assertIsNone(self.w.globals['op']('/show/bridge_record'))

    def test_perform_order_at_one_moment(self):
        show, log = self.score_world()
        self.ok('perform', text="0-0.1 ramp /show Gain 0 1   # don't mind the quote\n0.1 call /show/keys press 1\n0.1 set /show Gain=7\n"
                '0.15 call /show/keys press 2\n0.2 end')
        self.assertEqual([k[2] for k in log], [1.0, 7])         # the ramp is finished first and does not undo the set
        # What a line at 0 sets is there when the recording starts.
        self.ok('new', '/show', 'noiseTOP', 'pic')
        seen, real = [], self.ns['_record']

        def watch(o, file, codec, audio, finished, prepare):
            yield from prepare
            finished(0.0)
            seen.append(show.par.Gain.val)
            return 'seen'
        self.ns['_record'] = watch
        try:
            self.ok('perform', '/show/pic', text='-0.01 set /show Speed=2\n0 set /show Gain=9\n1 end')
        finally:
            self.ns['_record'] = real
        self.assertEqual(seen, [9])

    def test_perform_says_when_the_lines_after_the_end_fail(self):
        show, log = self.score_world()
        out = self.cmd('perform', text='0 set /show Gain=1\n0.1 end\n0.1 call /show/keys bad\n0.1 call /show/keys press 3')
        self.assertFalse(out['ok'])
        self.assertIn('line 3: ValueError: boom', out['error'])
        self.assertEqual([k[0] for k in log], [3])
        self.assertEqual(show.par.Gain.val, 0.25)

    def test_perform_finds_mistakes_before_it_starts(self):
        show, log = self.score_world()
        for line, said in (('1 set /show Gian=1', 'line 2: no such par: Gian'), ('0-1 set /show Gain=1', 'only ramp takes a span'),
                           ('5 ramp /show Gain 1', 'ramp takes a span'), ('5-4 ramp /show Gain 1', 'ends before it starts'),
                           ('1 call /show/keys notes', 'has no function notes'), ('1 set /nope Gain=1', 'no such OP'),
                           ('1-2 ramp /show Gain x', 'x is not a number'), ('hello', 'a line is "TIME set'),
                           ('bpm 0', 'bpm comes before'), ('1 pulse /show "Go', 'line 2'),
                           ('1-9 ramp /show Gain 1\n3 end', 'line 2: the ramp goes past the end')):
            self.assertIn(said, self.cmd('perform', text='0 call /show/keys press 1\n' + line)['error'])
        self.assertIn('nothing to perform', self.cmd('perform', text='\n# only a comment\n')['error'])
        self.assertIn('name the TOP', self.cmd('perform', text='0 set /show Gain=1', file='x.mp4')['error'])
        self.assertEqual(log, [])

    def test_perform_checks_the_sound_before_it_starts(self):
        show, log = self.score_world()
        self.ok('new', '/show', 'noiseTOP', 'pic')
        for audio, said in (('/missing', 'no such OP'), ('/show/pic', 'not a CHOP')):
            out = self.cmd('perform', '/show/pic', audio=audio,
                           text='-1 call /show/keys press 1\n1 end\n1 call /show/keys press 2')
            self.assertIn(said, out['error'])
        out = self.cmd('perform', '/show/pic', codec='nope', text='-1 call /show/keys press 1\n1 end\n1 call /show/keys press 2')
        self.assertIn('no such codec', out['error'])
        self.assertEqual(log, [])

    def test_perform_puts_back_what_was_not_in_use(self):
        show, log = self.score_world()
        self.ok('perform', text='0 set /show Gain==2+2 Speed=9\n0.1 end')
        self.assertEqual((show.par.Gain.mode, show.par.Gain.val, show.par.Gain.expr), (fake_td.ParMode.CONSTANT, 0.25, ''))
        self.assertEqual((show.par.Speed.mode, show.par.Speed.val, show.par.Speed.expr), (fake_td.ParMode.EXPRESSION, 3.0, '1+2'))

    def test_perform_reads_arguments_as_written(self):
        show, log = self.score_world()
        got = []
        self.w.globals['op']('/show/keys').module.take = lambda *a: got.append(a)
        self.ok('perform', text='0 call /show/keys take "hello # world" # note\n0 call /show/keys take "a\u2028b"\n0 call /show/keys take {"k": 1} "true" true [1, "a b"]\n'
                "0 call /show/keys take 'two words' '{\"k\": 2}' plain #FF0000 \"\" [x\n0 set /show Gain='=1 + 1'\n0.1 end")
        self.assertEqual(got, [('hello # world',), ('a\u2028b',), ({'k': 1}, 'true', True, [1, 'a b']),
                               ('two words', {'k': 2}, 'plain', '#FF0000', '', '[x')])

    def test_perform_prepares_a_frame_ahead(self):
        show, log = self.score_world()
        frames, clock = [], self.ns['absTime']
        self.w.globals['op']('/show/keys').module.when = lambda n: frames.append((n, clock.frame))
        for t in ('-0.01', '-0.001', '-0.3'):
            del frames[:]
            self.ok('perform', text='%s call /show/keys when 1\n0 call /show/keys when 2\n0.1 end' % t)
            self.assertEqual([n for n, _ in frames], [1, 2])
            self.assertGreater(frames[1][1], frames[0][1], t)
        self.ok('perform', text='-0.01--0.005 ramp /show Gain 0 1\n0 call /show/keys press 1\n0.1 end')
        self.assertEqual(log[-1][2], 1.0)

    def test_record_takes_the_sound_of_a_chop(self):
        self.ok('new', '/', 'noiseTOP', 'pic')
        with tempfile.TemporaryDirectory() as tmp:
            out = self.ok('record', '/pic', seconds=0.05, file=os.path.join(tmp, 'a.mp4'), audio='/project1/script1')
            self.assertIn('with the sound of /project1/script1 (aac)', out)
            out = self.ok('record', '/pic', seconds=0.05, file=os.path.join(tmp, 'a.mov'), codec='mjpa', audio='/project1/script1')
            self.assertIn('(pcm16)', out)
        self.assertIn('not a CHOP', self.cmd('record', '/pic', seconds=0.05, audio='/project1/noise1')['error'])

    def test_record_tries_the_encoder_before_it_starts(self):
        show, log = self.score_world()
        self.ok('new', '/show', 'noiseTOP', 'pic')
        op, clock, at = self.w.globals['op'], self.ns['absTime'], []

        def note(n):
            movie = op('/show/bridge_record')
            at.append((clock.frame, bool(movie.par.record.val), os.path.basename(movie.par.file.val)))
        op('/show/keys').module.note = note
        with tempfile.TemporaryDirectory() as tmp:
            self.ok('perform', '/show/pic', file=os.path.join(tmp, 'a.mov'), codec='mjpa', audio='/project1/script1',
                    text='-0.05 call /show/keys note 0\n0 call /show/keys note 1\n0.05 call /show/keys note 2\n0.1 end')
            self.assertEqual(os.listdir(tmp), ['a.mov'])            # the trial is gone
            with open(os.path.join(tmp, 'a.mov'), 'w') as fp:
                fp.write('last take')
            out = self.cmd('perform', '/show/pic', file=os.path.join(tmp, 'a.mov'), codec='mjpa',
                           text='-0.05 call /show/keys bad\n0.1 end')
            self.assertIn('boom', out['error'])
            with open(os.path.join(tmp, 'a.mov')) as fp:            # what fails before the recording leaves the last one
                self.assertEqual(fp.read(), 'last take')
            mine = os.path.join(tmp, 'b.trial.mov')                 # a file that was there is not the trial
            with open(mine, 'w') as fp:
                fp.write('mine')
            self.ok('record', '/show/pic', seconds=0.05, codec='mjpa', file=os.path.join(tmp, 'b.mov'))
            with open(mine) as fp:
                self.assertEqual(fp.read(), 'mine')
            self.assertEqual(sorted(os.listdir(tmp)), ['a.mov', 'b.mov', 'b.trial.mov'])
        self.assertEqual([k[1:] for k in at], [(False, 'a.trial.mov')] * 2 + [(True, 'a.mov')])
        self.assertEqual([at[1][0] - at[0][0], at[2][0] - at[1][0]], [3, 3])                   # nothing between the line at 0 and the recording

    def test_nan_reads_points(self):
        p = self.w.globals['op']('/project1')
        nan = float('nan')
        pop = fake_td.OP('pts', 'gridPOP', 'POP', p)
        data = {'P': [(0.0, 1.0, 2.0)] * 70000, 'Heat': [0.5] * 70000}
        data['Heat'][65000] = nan
        pop.pointAttributes = [types.SimpleNamespace(name=k) for k in data]
        pop.numPoints = lambda: 70000
        asked = []
        pop.points = lambda name, startIndex=0, count=-1: (asked.append(count), data[name][startIndex:startIndex + count])[1]
        self.assertIn('/project1/pts gridPOP  points are not finite (NaN or infinite): Heat (1 values)', self.ok('nan', '/project1/pts'))
        self.assertLessEqual(max(asked), 30000)
        sop = fake_td.OP('shape', 'scriptSOP', 'SOP', p)
        sop.pointAttribs = [types.SimpleNamespace(name='N', size=3)]
        sop.points = [types.SimpleNamespace(x=0.0, y=0.0, z=0.0, N=(0.0, 1.0, 0.0)) for _ in range(6000)]
        sop.numPoints = 6000
        self.assertIn('the points of 1 SOPs and POPs', self.ok('nan', '/project1/shape'))
        sop.points[5500].N = (0.0, nan, nan)
        self.assertIn('N (2 values)', self.ok('nan', '/project1/shape'))

        class Points(list):
            def __iter__(self):
                raise AssertionError('walked from the first point')
        sop.points = Points(sop.points)
        self.assertIn('N (2 values)', self.ok('nan', '/project1/shape'))

    def test_sweep_removes_what_gone_processes_left(self):
        with tempfile.TemporaryDirectory() as base:
            for name in ('111', '222', '333', 'img'):
                os.makedirs(os.path.join(base, name, 'out'))
                with open(os.path.join(base, name, 'out', 'alive.json'), 'w') as fp:
                    fp.write('{}')
            now = time.time()
            self.assertEqual(self.ns['_sweep'](base, '333', now=now + 30), 0)
            os.utime(os.path.join(base, '222', 'out', 'alive.json'), (now + 3600, now + 3600))
            self.assertEqual(self.ns['_sweep'](base, '333', now=now + 3600), 1)
            self.assertEqual(sorted(os.listdir(base)), ['222', '333', 'img'])

    def test_trace_follows_a_parameter(self):
        self.ok('new', '/', 'noiseTOP', 'n')
        out = self.ok('trace', '/n', 'seed', frames=10)
        self.assertIn('/n 10 frames', out)
        self.assertIn('seed   1 .. 1  speed max 0/s', out)
        self.assertIn('name the parameters', self.cmd('trace', '/n')['error'])

    def test_overlaps_are_found_and_layout_clears_them(self):
        self.ok('new', '/', 'noiseTOP', 'a')
        self.ok('new', '/', 'noiseTOP', 'b')
        td.send(self.qdir(), '.py', 'for n in ("a", "b"):\n    op("/" + n).nodeX = 0; op("/" + n).nodeY = 0', 5)
        self.assertIn('a/b', self.ok('overlaps', '/', deep=False))
        self.ok('layout', '/', yes=True)
        self.assertIn('no overlapping', self.ok('overlaps', '/', deep=False))

    def test_layout_deep_and_boxes(self):
        self.ok('new', '/project1', 'baseCOMP', 'inner')
        self.ok('new', '/project1/inner', 'noiseTOP', 'p')
        self.ok('new', '/project1/inner', 'noiseTOP', 'q')
        self.ok('box', '/project1', 'Group', 'noise1', 'null1')
        out = self.ok('layout', '/project1', deep=True, yes=True)
        self.assertIn('COMPs below it', out)
        self.assertIn('no overlapping', self.ok('overlaps', '/project1'))

    def test_mem_of_one_op_and_types_by_plain_word(self):
        self.assertIn('total gpu', self.ok('mem', '/project1/noise1'))
        self.assertIn('noiseTOP', self.ok('types', 'noiset'))

    def test_failed_script_with_nothing_recorded_undoes_nothing(self):
        self.w.undo_stack.insert(0, 'earlier work')
        real = self.w.globals['ui'].undo.startBlock
        self.w.globals['ui'].undo.startBlock = lambda name: None       # as when TD records nothing for the script
        try:
            before = self.w.undone
            out = td.send(self.qdir(), '.py', 'result = 1/0', 5)
            self.assertFalse(out['ok'])
            self.assertEqual(self.w.undone, before)
            self.assertEqual(self.w.undo_stack[0], 'earlier work')
        finally:
            self.w.globals['ui'].undo.startBlock = real

    def test_failed_script_is_undone_when_the_history_is_full(self):
        # In a long session the history stops growing: its length is the same before and after the script.
        stack = self.w.undo_stack
        stack[:] = ['earlier %d' % i for i in range(50)]
        undo = self.w.globals['ui'].undo
        real = undo.startBlock
        undo.startBlock = lambda name: (stack.insert(0, name), stack.pop())
        try:
            before = self.w.undone
            out = td.send(self.qdir(), '.py', 'result = 1/0', 5)
            self.assertIn('its changes to OPs and parameters were undone', out['stdout'])
            self.assertEqual(self.w.undone, before + 1)
            self.assertEqual(stack[0], 'earlier 0')
            # A step TD recorded after the script's own block closed early is taken back with it.
            undo.startBlock = lambda name: (stack.insert(0, name), stack.insert(0, 'Create annotate'))
            td.send(self.qdir(), '.py', 'result = 1/0', 5)
            self.assertEqual(self.w.undone, before + 3)
            self.assertEqual(stack[0], 'earlier 0')
        finally:
            undo.startBlock = real

    def test_failed_script_shows_its_own_lines(self):
        out = td.send(self.qdir(), '.py', 'def f(d):\n    return d["a"]\n\nf({})', 5)
        self.assertIn('return d["a"]', out['error'])
        self.assertIn('line 4', out['error'])
        self.assertIn("KeyError: 'a'", out['error'])
        self.assertNotIn('touchdesigner_bridge.py', out['error'])
        self.assertIn('SyntaxError', td.send(self.qdir(), '.py', 'a = = 1', 5)['error'])
        out = td.send(self.qdir(), '.py', 'op("/project1/noise1").inputConnectors[7]', 5)
        self.assertIn('glslmultiTOP', out['error'])

    def test_wire_past_the_last_input_says_what_to_use(self):
        p = self.w.globals['op']('/project1')
        g = fake_td.OP('look', 'glslTOP', 'TOP', p)
        g.inputConnectors = [fake_td.Connector(g) for _ in range(3)]
        said = self.cmd('wire', '/project1/noise1', '/project1/look', index=3)['error']
        self.assertIn('has 3 inputs, so there is no [3]', said)
        self.assertIn('glslmultiTOP', said)
        self.assertNotIn('glslmultiTOP', self.cmd('wire', '/project1/noise1', '/project1/null1', index=9)['error'])
        self.assertIn('there is no [3]', self.cmd('build', '/project1', spec='noise1 -> look[3]')['error'])

    def test_failed_script_is_undone(self):
        before = self.w.undone
        out = td.send(self.qdir(), '.py', 'x = 1\nresult = 1/0', 5)
        self.assertFalse(out['ok'])
        self.assertEqual(self.w.undone, before + 1)
        self.assertIn('its changes to OPs and parameters were undone', out.get('stdout', '') + out.get('error', ''))
        out = td.send(self.qdir(), '.py', 'result = 2', 5)
        self.assertEqual(self.w.undone, before + 1)

    def test_py(self):
        out = td.send(self.qdir(), '.py', 'print("hi")\nresult = [c.name for c in root.children]', 5)
        self.assertEqual(out['stdout'], 'hi\n')
        self.assertEqual(out['result'], ['project1'])
        out = td.send(self.qdir(), '.py', 'result = 1/0', 5)
        self.assertFalse(out['ok'])
        self.assertIn('ZeroDivisionError', out['error'])

    def test_py_arranges_the_ops_a_script_left_on_one_spot(self):
        # A complex request is often built by a script, and create() puts every OP at the same spot.
        script = ("p = op('/').create(baseCOMP, 'c')\n"
                  "a = p.create(noiseTOP, 'a'); b = p.create(levelTOP, 'b'); c = p.create(nullTOP, 'c_out')\n"
                  "for x, y in ((a, b), (b, c)):\n"
                  "    y.inputConnectors[0].connect(x.outputConnectors[0])\n"
                  "result = 1\n")
        out = td.send(self.qdir(), '.py', script, 5)
        self.assertTrue(out['ok'], out.get('error'))
        self.assertIn('3 OPs the script made in /c', out['stdout'])
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')
        op = self.w.globals['op']
        self.assertLess(op('/c/a').nodeX, op('/c/b').nodeX)
        self.assertLess(op('/c/b').nodeX, op('/c/c_out').nodeX)
        # What the script made counts as placed by td.py, so layout takes it without --yes.
        self.assertEqual(self.ok('layout', '/c'), 'arranged 3 OPs in /c')
        # Added to it later by another script, the new OP goes beside what feeds it and nothing else moves.
        at = dict((n, (op('/c/' + n).nodeX, op('/c/' + n).nodeY)) for n in ('a', 'b', 'c_out'))
        out = td.send(self.qdir(), '.py', "p = op('/c'); g = p.create(levelTOP, 'g')\n"
                                         "g.inputConnectors[0].connect(op('/c/c_out').outputConnectors[0])\n", 5)
        self.assertIn('1 OPs the script made in /c', out['stdout'])
        self.assertEqual(at, dict((n, (op('/c/' + n).nodeX, op('/c/' + n).nodeY)) for n in ('a', 'b', 'c_out')))
        self.assertLess(op('/c/c_out').nodeX, op('/c/g').nodeX)
        self.assertEqual(self.ok('overlaps', '/c'), 'no overlapping OPs in 1 COMPs')

    def test_py_leaves_ops_the_script_placed_itself(self):
        script = ("p = op('/').create(baseCOMP, 'c')\n"
                  "a = p.create(noiseTOP, 'a'); a.nodeX, a.nodeY = 0, 0\n"
                  "b = p.create(nullTOP, 'b'); b.nodeX, b.nodeY = 500, -300\n")
        out = td.send(self.qdir(), '.py', script, 5)
        self.assertNotIn('/c lay', out['stdout'])
        op = self.w.globals['op']
        self.assertEqual((op('/c/b').nodeX, op('/c/b').nodeY), (500, -300))
        # A script that makes nothing moves nothing, even where others overlap.
        before = [(c.name, c.nodeX, c.nodeY) for c in op('/project1').children]
        out = td.send(self.qdir(), '.py', 'result = len(root.children)', 5)
        self.assertEqual(out['stdout'], '')
        self.assertEqual(before, [(c.name, c.nodeX, c.nodeY) for c in op('/project1').children])

    def test_py_says_what_it_moved_and_can_leave_the_places(self):
        script = ("p = op('/').create(baseCOMP, 'c')\n"
                  "a = p.create(noiseTOP, 'a'); b = p.create(levelTOP, 'b')\n"
                  "b.inputConnectors[0].connect(a.outputConnectors[0])\n")
        out = td.send(self.qdir(), '.py', script, 5)
        self.assertIn('py --no-arrange', out['stdout'])
        self.assertRegex(out['stdout'], r'  moved [ab]  0,0 -> -?\d+,-?\d+')
        op = self.w.globals['op']
        op('/c').destroy()
        out = td.send(self.qdir(), '.json', json.dumps({'cmd': 'py', 'args': [script], 'kw': {'arrange': False}}), 5)
        self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual(out['stdout'], '')
        self.assertEqual((op('/c/a').nodeX, op('/c/b').nodeX), (0, 0))
        op('/c').destroy()
        out = td.send(self.qdir(), '.py', script + 'arrange = False\n', 5)
        self.assertEqual(out['stdout'], '')
        self.assertIn('does not take --when', self.cmd('py', 'result = 1', when='True')['error'])

    def test_reload_replaces_old_loop(self):
        self.load()
        time.sleep(0.05)
        self.assertEqual(len(self.w.queue) <= 1, True)
        self.assertIn('ops 7', self.ok('info', frames=2))

    def test_stop(self):
        self.assertEqual(self.ok('stop'), 'stopped')
        time.sleep(0.05)
        self.assertEqual(self.w.queue, [])
        self.assertEqual(td.instances(self.dir), [])
        self.assertIn('not responding', td.pick(self.dir)[1])


    def test_the_bridge_reports_the_file_it_was_loaded_from(self):
        path = os.path.join(ROOT, 'touchdesigner_bridge.py')
        with open(path, 'rb') as fp:
            mine = hashlib.sha1(fp.read()).hexdigest()
        with open(path, encoding='utf-8') as fp:
            ns = dict(self.w.globals)
            exec(compile(fp.read(), path, 'exec'), ns)
        self.assertEqual((ns['_file'], ns['_sha1']), (path, mine))
        with open(path, encoding='utf-8') as fp:
            ns = dict(self.w.globals)
            exec(fp.read(), ns)                                   # pasted as text: no file to name
        self.assertEqual((ns['_file'], ns['_sha1']), ('', None))
        alive = {}
        for _ in range(200):
            try:
                with open(os.path.join(self.dir, str(os.getpid()), 'out', 'alive.json'), encoding='utf-8') as fp:
                    alive = json.load(fp)
                if 'sha1' in alive:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        self.assertIn('sha1', alive)
        self.assertIn('file', alive)


class OldBuildTest(BridgeTest):
    """Works on builds that lack the newer attributes and arguments."""

    def load(self):
        self.w.knows_delay_ref = False
        for o in self.w.root.findChildren():
            # Leave only the old names, without cpuCookTime, gpuCookTime and childrenCPUCookTime.
            if 'cpuCookTime' in o.__dict__:
                o.cookTime = o.__dict__.pop('cpuCookTime')
                o.childrenCookTime = o.__dict__.pop('childrenCPUCookTime')
                del o.__dict__['gpuCookTime']
        super().load()

    def test_loop_survives_paused_timeline(self):
        self.assertTrue(all(c['delayRef'] is None for c in self.w.run_calls))

    def test_cook_ranks_only_cooking_ops(self):
        r = self.ok('cook', '/', frames=10)
        self.assertIn('8.000 0.000 10 /project1/script1 scriptCHOP', r)


class ClientTest(unittest.TestCase):
    def test_pick_between_several_instances(self):
        with tempfile.TemporaryDirectory() as base:
            for pid, toe in ((11, 'Show.toe'), (22, 'Scratch.toe')):
                os.makedirs(os.path.join(base, str(pid), 'out'))
                with open(os.path.join(base, str(pid), 'out', 'alive.json'), 'w') as fp:
                    json.dump({'time': time.time(), 'frame': 1, 'toe': toe, 'build': 'x', 'pid': pid}, fp)
            os.makedirs(os.path.join(base, '33', 'out'))
            with open(os.path.join(base, '33', 'out', 'alive.json'), 'w') as fp:
                json.dump({'time': time.time() - 60, 'frame': 1, 'toe': 'Dead.toe', 'build': 'x', 'pid': 33}, fp)
            d, why = td.pick(base)
            self.assertIsNone(d)
            self.assertIn('Show.toe (pid 11), Scratch.toe (pid 22)', why)
            self.assertNotIn('Dead', why)
            self.assertTrue(td.pick(base, 'scratch')[0].endswith('22'))
            self.assertTrue(td.pick(base, 11)[0].endswith('11'))

    def test_loader_text_file_matches_the_expanded_format(self):
        files = dict(td.loader_files())
        body = files['local/touchdesigner_bridge.text']
        text = td.loader_text().encode('utf-8')
        self.assertTrue(body.startswith(b'2\n*\x00\x00\x00'))
        self.assertEqual(body[-len(text) - 4:-len(text)], len(text).to_bytes(4, 'big'))
        self.assertTrue(body.endswith(text))
        compile(td.loader_text(), 'loader', 'exec')

    @unittest.skipUnless(os.name == 'posix', 'the stand-in tools are shell scripts')
    def test_toe_with_loader(self):
        # In place of toeexpand and toecollapse, put tools that only bundle with tar.
        with tempfile.TemporaryDirectory() as base:
            bin_dir = os.path.join(base, 'bin')
            os.makedirs(bin_dir)
            ext = '' if sys.platform == 'darwin' else '.exe'
            for name, body in (('toecollapse' + ext, 'tar cf "$1" "$1.dir" "$1.toc"'),
                               ('toeexpand' + ext, 'tar xf "$1"')):
                with open(os.path.join(bin_dir, name), 'w') as fp:
                    fp.write('#!/bin/sh\n' + body + '\n')
                os.chmod(os.path.join(bin_dir, name), 0o755)
            names = [n for n, _ in td.loader_files()]

            def toc(file):
                out = subprocess.run(['tar', 'xOf', file, 'p.toe.toc'], capture_output=True, text=True).stdout
                return out.split('\n')

            new = os.path.join(base, 'new.toe')
            self.assertEqual(td.toe_with_loader(base, new, bin_dir)[0], 'created')
            self.assertEqual(toc(new)[:6], ['.start', 'project1.n', 'local.n'] + names)
            self.assertEqual(td.toe_with_loader(base, new, bin_dir)[0], 'already')
            self.assertFalse(os.path.exists(new + '.bak'))
            self.assertEqual(td.loader_state(base, new, bin_dir)[0], 'ok')

            # For an existing project, it is added at the end of the /local entries.
            work = os.path.join(base, 'w')
            os.makedirs(os.path.join(work, 'p.toe.dir', 'local'))
            lines = ['.start', 'project1.n', 'project1/a.n', 'local.n', 'local.parm', 'local/time.n', 'index.n', '']
            with open(os.path.join(work, 'p.toe.toc'), 'w') as fp:
                fp.write('\n'.join(lines))
            subprocess.run(['tar', 'cf', 'p.toe', 'p.toe.dir', 'p.toe.toc'], cwd=work, check=True)
            old = os.path.join(base, 'old.toe')
            os.rename(os.path.join(work, 'p.toe'), old)
            self.assertEqual(td.loader_state(base, old, bin_dir), ('none', []))
            self.assertEqual(td.toe_with_loader(base, old, bin_dir)[0], 'installed')
            self.assertEqual(toc(old), lines[:6] + names + lines[6:])
            self.assertEqual(toc(old + '.bak'), lines)
            self.assertEqual([n for n in os.listdir(base) if n.startswith('work-')], [])

            # A project saved on another computer: its loader DAT names a bridge that is not here. Opened as it
            # is, that is said before the wait; with --install, the DAT is pointed at this bridge.
            work = os.path.join(base, 'w2')
            os.makedirs(os.path.join(work, 'p.toe.dir', 'local'))
            elsewhere = "# touchdesigner-bridge. Loads the bridge\ndef onStart():\n\tpath = r'D:\\them\\touchdesigner_bridge.py'\n"
            with open(os.path.join(work, 'p.toe.dir', 'local', 'touchdesigner_bridge.text'), 'wb') as fp:
                fp.write(b'2\n*\x00\x00\x00' + elsewhere.encode('utf-8'))
            with open(os.path.join(work, 'p.toe.toc'), 'w') as fp:
                fp.write('\n'.join(['.start', 'local.n'] + names + ['']))
            subprocess.run(['tar', 'cf', 'p.toe', 'p.toe.dir', 'p.toe.toc'], cwd=work, check=True)
            moved = os.path.join(base, 'moved.toe')
            os.rename(os.path.join(work, 'p.toe'), moved)
            state, paths = td.loader_state(base, moved, bin_dir)
            self.assertEqual(state, 'stale')
            self.assertEqual(paths[0][0], 'D:\\them\\touchdesigner_bridge.py')
            state, was = td.toe_with_loader(base, moved, bin_dir)
            self.assertEqual(state, 'updated')
            self.assertEqual(was[0][0], 'D:\\them\\touchdesigner_bridge.py')
            self.assertTrue(os.path.exists(moved + '.bak'))
            self.assertEqual(toc(moved), ['.start', 'local.n'] + names + [''])
            self.assertEqual(td.loader_state(base, moved, bin_dir)[0], 'ok')
            self.assertEqual(td.toe_with_loader(base, moved, bin_dir)[0], 'already')
            # With --relative the DAT looks at the path from the project's folder first.
            self.assertEqual(td.toe_with_loader(base, moved, bin_dir, relative=True)[0], 'updated')
            work3 = os.path.join(base, 'w3')
            os.makedirs(work3)
            subprocess.run(['tar', 'xf', moved], cwd=work3, check=True)
            with open(os.path.join(work3, 'p.toe.dir', 'local', 'touchdesigner_bridge.text'), 'rb') as fp:
                self.assertIn(b'os.path.join(project.folder', fp.read())

    def test_loader_looks_from_the_project_folder_first(self):
        bridge = os.path.join(ROOT, 'touchdesigner_bridge.py')
        # In the same git checkout as the bridge, the path from the project's folder is used by itself.
        if os.path.exists(os.path.join(ROOT, '.git')):      # not in a copy without its history
            self.assertEqual(td.bridge_relative(os.path.join(ROOT, 'tests')), '../touchdesigner_bridge.py')
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(td.bridge_relative(tmp))
            rel = td.bridge_relative(tmp, force=True)
            self.assertEqual(os.path.normpath(os.path.join(os.path.realpath(tmp), rel)), os.path.realpath(bridge))
            text = td.loader_text(rel)
            compile(text, 'loader', 'exec')
            self.assertEqual([os.path.realpath(here) for _, here in td.loader_paths(text, os.path.realpath(tmp))],
                             [bridge, bridge])
            # Where neither path holds the bridge, the DAT says where it looked and how to point it at one.
            gone = text.replace(rel, 'nope/touchdesigner_bridge.py').replace(td.to_td(bridge), '/nowhere/touchdesigner_bridge.py')
            said = []
            ns = {'project': types.SimpleNamespace(folder=tmp), 'print': lambda *a: said.append(' '.join(map(str, a)))}
            exec(compile(gone, 'loader', 'exec'), ns)
            ns['onStart']()
            self.assertIn('/nowhere/touchdesigner_bridge.py', said[0])
            self.assertIn('td.py open THIS.toe --install', said[0])

    def test_loader_survives_a_quote_in_the_path(self):
        text = td.loader_text("it's/touchdesigner_bridge.py")
        compile(text, 'loader', 'exec')
        self.assertEqual(td.loader_paths(text, '/proj')[0], ("it's/touchdesigner_bridge.py", os.path.normpath("/proj/it's/touchdesigner_bridge.py")))

    def test_relative_path_is_not_written_across_drives_on_wsl(self):
        was = td.IS_WSL
        try:
            td.IS_WSL = True
            real = os.path.realpath
            td.os.path.realpath = lambda p: p
            here = td.HERE
            td.HERE = '/mnt/c/tools/touchdesigner-bridge'
            self.assertIsNone(td.bridge_relative('/mnt/d/show', force=True))
            self.assertIsNone(td.bridge_relative('/home/me/show', force=True))
            self.assertEqual(td.bridge_relative('/mnt/c/show', force=True), '../tools/touchdesigner-bridge/touchdesigner_bridge.py')
        finally:
            td.IS_WSL, td.HERE = was, here
            td.os.path.realpath = real

    def test_git_bash_root_is_found_from_an_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, 'Git')
            os.makedirs(os.path.join(root, 'usr', 'bin'))
            open(os.path.join(root, 'usr', 'bin', 'msys-2.0.dll'), 'w').close()
            name, env = td.os.name, dict(os.environ)
            try:
                td.os.name = 'nt'
                os.environ.pop('EXEPATH', None)
                os.environ.pop('MSYSTEM', None)
                # On this test machine a path has no drive letter; one is put in front as Windows would have it.
                drive = 'C:' + root.replace(os.sep, '/')
                self.assertIsNone(td.msys_root(['ls', '/project1']))
                found = td.msys_root(['ls', drive + '/project1'])
            finally:
                td.os.name = name
                os.environ.clear()
                os.environ.update(env)
            # The folder test runs on this machine's paths, so only the shape of the answer is checked here.
            self.assertTrue(found is None or found.endswith('/Git'))

    def test_git_bash_root_from_exepath_ending_in_bin(self):
        # Git for Windows sets EXEPATH to C:\\Program Files\\Git\\bin on some installs.
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.realpath(os.path.join(tmp, 'Git')).replace(os.sep, '/')
            os.makedirs(os.path.join(root, 'usr', 'bin'))
            os.makedirs(os.path.join(root, 'bin'))
            open(os.path.join(root, 'usr', 'bin', 'msys-2.0.dll'), 'w').close()
            self.assertEqual(td._msys_dir(root + '/bin'), root)
            self.assertEqual(td._msys_dir(root + '/bin/'), root)
            self.assertEqual(td._msys_dir(root), root)
            self.assertIsNone(td._msys_dir(tmp))
            name, env, run = td.os.name, dict(os.environ), td.subprocess.run
            try:
                td.os.name = 'nt'
                os.environ['EXEPATH'] = root.replace('/', '\\') + '\\bin'
                def no_cygpath(*a, **k): raise OSError('no cygpath')
                td.subprocess.run = no_cygpath
                self.assertEqual(td.msys_root(['ls', 'C:/Program Files/Git/project1']), root)
                # cygpath -m / answers first, whatever EXEPATH holds.
                os.environ['EXEPATH'] = 'C:\\elsewhere\\bin'
                td.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, root + '\n', '')
                self.assertEqual(td.msys_root(['ls', 'C:/Program Files/Git/project1']), root)
                # No argument with a drive: nothing to turn back, and cygpath is not run.
                td.subprocess.run = no_cygpath
                self.assertIsNone(td.msys_root(['ls', '/project1']))
            finally:
                td.os.name = name
                td.subprocess.run = run
                os.environ.clear()
                os.environ.update(env)

    def test_git_bash_paths_are_turned_back(self):
        root = 'C:/Program Files/Git'
        argv = ['ls', 'C:/Program Files/Git/project1', '--file', 'C:/Users/me/AppData/Local/Temp/a.png',
                'top=C:/Program Files/Git/project1/out_final', 'C:/Program Files/Git/', 'plain', '--to', 'show']
        self.assertEqual(td.undo_msys(argv, root),
                         ['ls', '/project1', '--file', 'C:/Users/me/AppData/Local/Temp/a.png',
                          'top=/project1/out_final', '/', 'plain', '--to', 'show'])
        self.assertEqual(td.undo_msys(['ls', 'c:\\program files\\git\\project1'], root), ['ls', '/project1'])
        # The file of open and install is a file, and stays as given.
        self.assertEqual(td.undo_msys(['open', 'C:/Program Files/Git/x.toe'], root), ['open', 'C:/Program Files/Git/x.toe'])
        self.assertEqual(td.undo_msys(argv, None), argv)

    def test_output_is_utf8_whatever_the_console(self):
        code = 'import td; td.utf8_stdio(); print("\u65e5\u672c\u8a9e")'
        out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True,
                             env=dict(os.environ, PYTHONIOENCODING='cp1252'))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.decode('utf-8').strip(), '\u65e5\u672c\u8a9e')

    @unittest.skipUnless(os.name == 'posix', 'the stand-in tool is a shell script')
    def test_a_project_opens_with_the_build_that_saved_it(self):
        # Three installs, each with a toeexpand that only prints the build the project was saved with.
        old_env = os.environ.pop('TOUCHDESIGNER_BIN', None)
        try:
            with tempfile.TemporaryDirectory() as base:
                ext = '' if sys.platform == 'darwin' else '.exe'
                saved = os.path.join(base, 'saved')

                def install(build):
                    d = os.path.join(base, 'TouchDesigner.' + build, 'bin')
                    os.makedirs(d)
                    with open(os.path.join(d, 'toeexpand' + ext), 'w') as fp:
                        fp.write('#!/bin/sh\necho "version 099"\necho "build $(cat "%s")"\nexit 1\n' % saved)
                    os.chmod(os.path.join(d, 'toeexpand' + ext), 0o755)
                    return d

                def was_saved_with(build):
                    with open(saved, 'w') as fp:
                        fp.write(build)

                b23, b25a, b25b = install('2023.12600'), install('2025.32280'), install('2025.32460')
                bins = [b23, b25a, b25b]
                toe = os.path.join(base, 'p.toe')
                open(toe, 'w').close()

                was_saved_with('2025.32460')
                self.assertEqual(td.toe_build(b23, toe), (2025, 32460))
                # The usual choice is an older build: the project goes to the one that saved it.
                got, said = td.bin_for(toe, b23, bins)
                self.assertEqual(got, b25b)
                self.assertIn('2025.32460', said)
                self.assertEqual(td.bin_for(toe, b25b, bins), (b25b, None))
                # Its own build is not installed: the nearest newer one, never an older one.
                was_saved_with('2025.32300')
                got, said = td.bin_for(toe, b23, bins)
                self.assertEqual(got, b25b)
                self.assertIn('not installed', said)
                # A newer usual choice is left alone.
                self.assertEqual(td.bin_for(toe, b25b, [b23, b25b]), (b25b, None))
                # Only older builds: refused, with the reason.
                was_saved_with('2026.10000')
                got, said = td.bin_for(toe, b23, bins)
                self.assertIsNone(got)
                self.assertIn('2026.10000', said)
                # A build named by hand is taken as said, and a file that does not exist yet has no build.
                os.environ['TOUCHDESIGNER_BIN'] = b23
                self.assertEqual(td.bin_for(toe, b23, bins), (b23, None))
                del os.environ['TOUCHDESIGNER_BIN']
                self.assertEqual(td.bin_for(os.path.join(base, 'new.toe'), b23, bins), (b23, None))
                # A tool that says nothing readable leaves the usual choice.
                was_saved_with('unknown')
                self.assertEqual(td.bin_for(toe, b23, bins), (b23, None))
        finally:
            if old_env is not None:
                os.environ['TOUCHDESIGNER_BIN'] = old_env

    def test_when_lengthens_the_client_wait(self):
        # The TD side holds the command for up to --wait seconds, so the client has to wait at least that long.
        seen = []
        old = (td.pick, td.send, sys.argv, td.queue_dir)
        td.pick = lambda base, to=None: ('dir', None)
        td.send = lambda d, ext, body, timeout: seen.append((json.loads(body), timeout)) or {'ok': True, 'result': None}
        td.queue_dir = lambda: 'base'
        try:
            for argv, want in ((['wait', '--when', 'absTime.frame > 9'], 90.0),
                               (['top', '/a', '--when', 'x', '--wait', '5', '--timeout', '2'], 7.0),
                               (['ls', '/a'], 30.0)):
                sys.argv = ['td.py'] + argv
                self.assertEqual(td.main(), 0)
                self.assertEqual(seen[-1][1], want)
            self.assertEqual(seen[0][0], {'cmd': 'wait', 'args': [], 'kw': {'when': 'absTime.frame > 9'}})
            self.assertEqual(seen[1][0]['kw'], {'when': 'x', 'wait': 5})
        finally:
            td.pick, td.send, sys.argv, td.queue_dir = old

    def test_building_before_reading_the_guide_is_pointed_out_once(self):
        import contextlib
        import io
        old = (td.pick, td.send, sys.argv, td.queue_dir)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.join(tmp.name, 'guide')
        td.pick = lambda base, to=None: ('dir', None)
        td.send = lambda d, ext, body, timeout: {'ok': True, 'result': 'done'}
        td.queue_dir = lambda: base

        def run(*argv):
            sys.argv = ['td.py'] + list(argv)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(td.main(), 0)
            return out.getvalue()
        try:
            self.assertNotIn('note', run('ls', '/a'))                     # looking needs no guide
            self.assertIn('note  read the guide before building', run('new', '/a', 'nullTOP'))
            self.assertEqual(run('new', '/a', 'nullTOP'), 'done\n')        # said once, not every time
            os.remove(os.path.join(base, 'guide_seen'))
            self.assertIn('## Workflow', run('guide'))
            self.assertEqual(run('build', '/a', '--f', os.devnull), 'done\n')   # read: nothing to say
            # a reading counts for a working session, not for ever
            long_ago = time.time() - td.GUIDE_FRESH - 60
            os.utime(os.path.join(base, 'guide_seen'), (long_ago, long_ago))
            self.assertIn('read the guide', run('layout', '/a'))
        finally:
            td.pick, td.send, sys.argv, td.queue_dir = old

    def fake_cache(self):
        store = {}

        def cache(update=None):
            store.update(update or {})
            return dict(store)
        old = td._cache
        td._cache = cache
        self.addCleanup(setattr, td, '_cache', old)
        return store

    def test_a_newer_version_is_announced_not_pulled(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(cwd, *a):
            subprocess.run(['git'] + list(a), cwd=cwd, env=env, check=True, capture_output=True)
        up, here = os.path.join(tmp.name, 'up'), os.path.join(tmp.name, 'here')
        git(tmp.name, 'init', '-q', '-b', 'main', up)

        def commit(text):
            with open(os.path.join(up, 'GUIDE.md'), 'w') as fp:
                fp.write(text)
            git(up, 'add', '.')
            git(up, 'commit', '-qm', text)
        commit('one')
        git(tmp.name, 'clone', '-q', up, here)
        store = self.fake_cache()
        saved = os.environ.pop('TOUCHDESIGNER_BRIDGE_UPDATE')
        self.addCleanup(os.environ.__setitem__, 'TOUCHDESIGNER_BRIDGE_UPDATE', saved)
        old_env = os.environ.copy()
        os.environ.update({k: v for k, v in env.items() if k.startswith('GIT_')})
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old_env)))

        self.assertIsNone(td.newer_version(here))                 # up to date
        commit('two')
        commit('three')
        self.assertIsNone(td.newer_version(here))                 # asked within the hour: not again
        store.clear()
        said = td.newer_version(here)
        self.assertIn('2 commits: three; two', said)
        self.assertIn('git -C "%s" pull' % here, said)
        with open(os.path.join(here, 'GUIDE.md')) as fp:
            self.assertEqual(fp.read(), 'one')                    # only said, not pulled
        store.clear()
        os.environ['TOUCHDESIGNER_BRIDGE_UPDATE'] = '0'
        self.assertIsNone(td.newer_version(here))                 # turned off
        del os.environ['TOUCHDESIGNER_BRIDGE_UPDATE']
        self.assertIsNone(td.newer_version(tmp.name))             # not a clone

    def test_a_bridge_other_than_its_file_is_reloaded_once(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake_cache()
        os.makedirs(os.path.join(tmp.name, 'out'))
        here = os.path.join(ROOT, 'touchdesigner_bridge.py')
        with open(here, 'rb') as fp:
            mine = hashlib.sha1(fp.read()).hexdigest()

        def alive(**a):
            with open(os.path.join(tmp.name, 'out', 'alive.json'), 'w') as fp:
                json.dump(dict({"pid": 1}, **a), fp)
        alive(file=here, sha1=mine, loaded=0)                    # same content: the load time does not matter
        self.assertEqual(td.bridge_is_stale(tmp.name), '')
        alive(loaded=time.time() + 3600)                          # from before the SHA-1 was written
        self.assertIn('older', td.bridge_is_stale(tmp.name))
        self.assertEqual(td.bridge_is_stale(tmp.name), '')        # once per pid and content
        alive(loaded=time.time() + 7200)                          # another load of an old copy into that TD
        self.assertIn('older', td.bridge_is_stale(tmp.name))
        # An old copy in another folder, loaded after this file was last changed.
        alive(pid=2, file='/elsewhere/touchdesigner_bridge.py', sha1='0' * 40, loaded=time.time() + 3600)
        why = td.bridge_is_stale(tmp.name)
        self.assertIn('loaded from /elsewhere/touchdesigner_bridge.py', why)
        alive(pid=3, file=here, sha1='0' * 40)                     # this file, changed since it was loaded
        self.assertIn('differed', td.bridge_is_stale(tmp.name))
        alive(pid=4, file='', sha1=None)                          # pasted as text: the file is not known
        self.assertIn('differed', td.bridge_is_stale(tmp.name))
        self.assertEqual(td.bridge_is_stale(os.path.join(tmp.name, 'none')), '')

    def test_a_path_from_td_is_compared_as_td_sees_it(self):
        old, to_td = td.IS_WSL, td.to_td
        td.IS_WSL = True
        td.to_td = lambda p: 'C:\\Users\\My Name\\touchdesigner-bridge\\touchdesigner_bridge.py'
        try:
            self.assertTrue(td._same_file('C:/Users/my name/proj/../touchdesigner-bridge/touchdesigner_bridge.py', 'x'))
            self.assertTrue(td._same_file('C:\\Users\\My Name\\touchdesigner-bridge\\touchdesigner_bridge.py', 'x'))
            self.assertFalse(td._same_file('D:\\them\\touchdesigner_bridge.py', 'x'))
        finally:
            td.IS_WSL, td.to_td = old, to_td

    def test_score_length_sets_the_client_wait(self):
        self.assertAlmostEqual(td.score_seconds('bpm 120\n-4 set /a b=1\n# 900 no\n8-16 ramp /a b 1\n'), 15.0)
        self.assertAlmostEqual(td.score_seconds('10 end'), 15.0)
        self.assertAlmostEqual(td.score_seconds('bpm 6e1\n1 end'), 6.0)
        self.assertAlmostEqual(td.score_seconds('bpm x\nnothing'), 5.0)

    def test_parse(self):
        self.assertEqual(td.parse(['/a', '--depth', '2', '--all', '--type', '*TOP']),
                         (['/a'], {'depth': 2, 'all': True, 'type': '*TOP'}))

    def test_setup_line_points_at_the_bridge(self):
        line = td.setup_line()
        self.assertTrue(line.startswith("exec(compile(open(r'"))
        self.assertEqual(line.count('touchdesigner_bridge.py'), 2)
        self.assertIn('touchdesigner_bridge.py', line)

    def test_windows_paths_become_wsl_paths(self):
        old = td.IS_WSL
        td.IS_WSL = True
        try:
            self.assertEqual(td.to_local(r'1x1 saved: C:\Users\a\Temp\x.png'), '1x1 saved: /mnt/c/Users/a/Temp/x.png')
            distro = os.environ.get('WSL_DISTRO_NAME')
            os.environ['WSL_DISTRO_NAME'] = 'Ubuntu-22.04'
            try:
                self.assertEqual(td.to_local(r'2 s, mjpa: \\wsl.localhost\Ubuntu-22.04\home\a\clip.mp4'), '2 s, mjpa: /home/a/clip.mp4')
                self.assertEqual(td.to_local(r'saved: \\wsl$\ubuntu-22.04\tmp\x.png  (every pixel)'), 'saved: /tmp/x.png  (every pixel)')
                self.assertEqual(td.to_local(r'\\wsl.localhost\Other\home\a'), r'\\wsl.localhost\Other\home\a')
            finally:
                if distro is None:
                    del os.environ['WSL_DISTRO_NAME']
                else:
                    os.environ['WSL_DISTRO_NAME'] = distro
        finally:
            td.IS_WSL = old


if __name__ == '__main__':
    unittest.main()
